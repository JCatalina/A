"""
盘中极致性能与实时架构回归测试（完全离线、秒级完成）：
1. HostRateLimiter 前后台优先级 VIP 通道，验证后台批量任务绝不饿死前台交互请求；
2. RealtimeHub + DiskSWRCache + /api/stream/updates SSE 推送与活跃频道租约感知；
3. RefreshScheduler 盘中非阻塞错峰分车道、活跃按需降频、盘中零全量阻塞；
4. IndexEngine 去除全局 HTTP 串行锁，多周期并发拉取；
5. WatchlistEngine 非阻塞快路径与 IntradaySentimentEngine sample_intraday 25s 防双算。
"""
import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import pandas as pd

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class TestIntradayPerfRegressions(unittest.TestCase):
    def test_host_rate_limiter_reserves_vip_slot_for_interactive(self):
        from core.http_client import HostRateLimiter, request_priority

        # 10jqka.com.cn 的默认规则为 max_conc=2 -> background 最多占用 1 槽，另 1 槽永久保留给 interactive
        limiter = HostRateLimiter()
        test_url = "https://10jqka.com.cn/unit-vip-test"
        bg_holding = threading.Event()
        release_bg = threading.Event()
        bg2_acquired = threading.Event()
        interactive_ms = []

        def bg_worker_1():
            with request_priority("background"):
                with limiter.acquire(test_url):
                    bg_holding.set()
                    release_bg.wait(timeout=2.0)

        def bg_worker_2():
            with request_priority("background"):
                bg_holding.wait(timeout=1.0)
                with limiter.acquire(test_url):
                    bg2_acquired.set()

        t1 = threading.Thread(target=bg_worker_1)
        t2 = threading.Thread(target=bg_worker_2)
        t1.start()
        t2.start()
        self.assertTrue(bg_holding.wait(timeout=1.0))
        time.sleep(0.05)

        # max_conc=2 时，background 最多只能占用 max_conc - 1 = 1 个并发槽，第 2 个后台线程必须等待
        self.assertFalse(bg2_acquired.is_set(), "background 线程不应抢占预留给 interactive 的 VIP 槽位")

        # 前台 interactive 请求应能立刻通过 VIP 通道，绝不被后台长尾阻塞
        with request_priority("interactive"):
            t0 = time.perf_counter()
            with limiter.acquire(test_url):
                interactive_ms.append((time.perf_counter() - t0) * 1000.0)

        release_bg.set()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)

        self.assertTrue(bg2_acquired.is_set())
        self.assertLess(interactive_ms[0], 350.0, f"interactive 被后台阻塞了 {interactive_ms[0]:.1f}ms")

    def test_realtime_hub_and_swr_channel_publish(self):
        from core.realtime_hub import RealtimeHub, realtime_hub
        from core.swr_cache import DiskSWRCache

        hub = RealtimeHub()
        hub.touch_tab("intraday")
        self.assertTrue(hub.is_channel_active("intraday", window_sec=60.0))
        self.assertTrue(hub.is_channel_active("core_flow", window_sec=60.0))
        self.assertFalse(hub.is_channel_active("atlas", window_sec=60.0))

        # 异步订阅者能收到跨线程 publish 的事件
        received = []

        async def _check_async():
            sub_id, q = hub.subscribe()
            try:
                t = threading.Thread(target=lambda: hub.publish("intraday", updated_at="10:30:00"))
                t.start()
                t.join(timeout=1.0)
                ev = await asyncio.wait_for(q.get(), timeout=1.0)
                received.append(ev)
            finally:
                hub.unsubscribe(sub_id)

        asyncio.run(_check_async())
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["channel"], "intraday")
        self.assertGreaterEqual(received[0]["version"], 1)

        # DiskSWRCache 后台刷新完成后应向全局 realtime_hub 推送频道版本
        realtime_hub.reopen()
        before_ver = realtime_hub.snapshot_versions()["versions"].get("unit_swr_chan", 0)
        with tempfile.TemporaryDirectory() as tmpdir:
            snap_path = os.path.join(tmpdir, "swr.json")
            with open(snap_path, "w", encoding="utf-8") as fh:
                import json as _json
                _json.dump({"v": 1}, fh)
            updated = threading.Event()

            def _compute():
                return {"v": 2, "generated_at": "10:30:01"}

            cache = DiskSWRCache(
                name="unit_swr",
                snapshot_path=snap_path,
                ttl_fn=lambda: 0.01,
                compute_fn=_compute,
                channel="unit_swr_chan",
                on_update=lambda _: updated.set(),
            )
            data = cache.get(force=False)
            self.assertEqual(data["v"], 1)
            self.assertTrue(data.get("stale_refreshing"))
            self.assertTrue(updated.wait(timeout=2.0), "DiskSWRCache 后台刷新未完成")

            after_ver = realtime_hub.snapshot_versions()["versions"].get("unit_swr_chan", 0)
            self.assertGreater(after_ver, before_ver, "DiskSWRCache 后台刷新后未推送 SSE 版本更新")

    def test_stream_router_endpoints_and_once_sse(self):
        from fastapi.testclient import TestClient
        from fastapi import FastAPI
        from routers.stream_router import router as stream_router
        from core.realtime_hub import realtime_hub

        test_app = FastAPI()
        test_app.include_router(stream_router)
        client = TestClient(test_app)

        r_tab = client.post("/api/stream/active-tab?tab=volume_surge")
        self.assertEqual(r_tab.status_code, 200)
        self.assertEqual(r_tab.json().get("tab"), "volume_surge")
        self.assertTrue(realtime_hub.is_channel_active("volume_surge", window_sec=30.0))

        r_ver = client.get("/api/stream/versions")
        self.assertEqual(r_ver.status_code, 200)
        self.assertEqual(r_ver.json().get("status"), "success")

        r_sse = client.get("/api/stream/updates?tab=index&once=true")
        self.assertEqual(r_sse.status_code, 200)
        self.assertIn("text/event-stream", r_sse.headers.get("content-type", ""))
        self.assertIn("event: hello", r_sse.text)

    def test_scheduler_intraday_nonblocking_and_demand_throttle(self):
        from scheduler import RefreshScheduler
        from core.realtime_hub import realtime_hub

        calls = []

        class _DummyFetcher:
            def get_market_indices(self, **kw):
                calls.append(("indices", kw))
                time.sleep(0.05)
                return []

        class _DummyIndex:
            def analyze_index_macro(self, symbol, **kw):
                calls.append(("macro", symbol))
                time.sleep(0.05)
                return {}

        class _DummyIntraday:
            def sample_intraday(self):
                calls.append(("intraday_sample",))
                return {}

        class _DummySmartMoney:
            def get_market_core_flow(self, **kw):
                calls.append(("core_flow", kw))
                return {}

        class _DummyAtlas:
            def get_atlas_picks(self, **kw):
                calls.append(("atlas", kw))
                return {}

        class _DummyReport:
            def build_review_report(self, **kw):
                calls.append(("report_review", kw))
                return {}

            def build_focus_report(self, **kw):
                calls.append(("report_focus", kw))
                return {}

        sched = RefreshScheduler(
            data_fetcher=_DummyFetcher(),
            scanner_engine=None,
            index_engine=_DummyIndex(),
            ice_engine=None,
            factor_engine=None,
            news_engine=None,
            market_report=_DummyReport(),
            intraday_engine=_DummyIntraday(),
            smart_money_engine=_DummySmartMoney(),
            atlas_picker_engine=_DummyAtlas(),
        )
        # 激活 intraday，不激活 atlas
        realtime_hub.touch_tab("intraday")

        t0 = time.perf_counter()
        sched.warm_intraday()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # warm_intraday 必须非阻塞立即返回
        self.assertLess(elapsed_ms, 80.0, f"warm_intraday 阻塞了 {elapsed_ms:.1f}ms")

        time.sleep(0.25)
        sched.stop()

        # 盘中绝不能触发静态盘后报告构建
        report_calls = [c for c in calls if c[0].startswith("report_")]
        self.assertEqual(report_calls, [], "盘中 warm_intraday 不应触发盘后复盘/晨报构建")
        # 盘中 core_flow 严禁传 force=True 引发 240 股新浪风暴
        for c in calls:
            if c[0] == "core_flow":
                self.assertFalse(c[1].get("force", False), "盘中严禁 force=True 强刷 240 股资金流")

    def test_index_engine_concurrent_scales_without_global_http_lock(self):
        from index_engine import IndexEngine

        idx = IndexEngine()
        in_flight = 0
        max_conc = 0
        lock = threading.Lock()

        def fake_fetch(symbol, scale="240", count=250, **kwargs):
            nonlocal in_flight, max_conc
            with lock:
                in_flight += 1
                max_conc = max(max_conc, in_flight)
            time.sleep(0.06)
            with lock:
                in_flight -= 1
            return pd.DataFrame()

        with patch.object(idx, "fetch_index_kline", side_effect=fake_fetch), \
             patch.object(idx, "fetch_index_realtime", return_value=None):
            t0 = time.perf_counter()
            idx._analyze_sync("sh000001", "240")
            elapsed = time.perf_counter() - t0

        self.assertGreaterEqual(max_conc, 2, "IndexEngine 4 个周期 K 线应并发拉取而非串行")
        self.assertLess(elapsed, 0.22, f"并发拉取耗时偏高: {elapsed:.3f}s")

    def test_watchlist_non_blocking_badge_returns_immediately(self):
        from watchlist_engine import WatchlistEngine
        from smart_money_engine import SmartMoneyEngine

        sm = SmartMoneyEngine()
        # 即使没有缓存，non_blocking=True 也必须 0ms 返回 None，绝不发 HTTP 请求
        with patch.object(sm, "analyze_stock", side_effect=AssertionError("non_blocking 不应触发同步拉取")):
            res = sm.get_watchlist_badge("600519", non_blocking=True)
            self.assertIsNone(res)

        with tempfile.TemporaryDirectory() as tmpdir:
            wl = WatchlistEngine(store_path=os.path.join(tmpdir, "wl.json"), smart_money_engine=sm)
            wl.upsert_item({"code": "600519", "name": "贵州茅台", "group": "观察跟踪"})
            with patch.object(wl, "_fetch_quotes_batch", return_value={"600519": {"price": 1500.0, "pct": 1.2}}), \
                 patch.object(sm, "analyze_stock", side_effect=AssertionError("list_items 不应同步阻塞拉 smart_money")):
                data = wl.list_items(with_quotes=True)
                self.assertEqual(len(data["items"]), 1)
                self.assertEqual(data["items"][0]["price"], 1500.0)

    def test_intraday_sample_dedup_within_25s(self):
        from engines.intraday.engine import IntradaySentimentEngine

        eng = IntradaySentimentEngine()
        fake_snap = {
            "date": "2026-12-18",
            "phase": "trading_am",
            "sentiment": {"score": 55.0},
            "turnover": {"today_cum_yi": 5000.0, "same_time_diff_pct": 5.0},
            "limits": {"today": {"limit_up": 40, "limit_down": 2}},
            "breadth": {"up_ratio": 58.0},
            "capital_flow": {"main_yi": 20.0},
        }
        with eng._mem_lock:
            eng._mem["intraday:2026-12-18"] = (time.time(), fake_snap)

        with patch.object(eng, "build_intraday", side_effect=AssertionError("25s 内已有实时快照不应双算")):
            res = eng.sample_intraday()
            self.assertIsNotNone(res)
            self.assertEqual(res["sentiment"]["score"], 55.0)


if __name__ == "__main__":
    unittest.main()
