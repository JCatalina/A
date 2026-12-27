"""
启动性能优化与全站 Tab 切换秒开回归测试：
1. DiskSWRCache 单飞合并（Single-Flight）与磁盘快照冷启动 SWR 秒返；
2. IndexEngine.warm_all 优先预热默认首屏 sh000001 日K与实时快照；
3. IceEngine 校准日期滞后时异步刷新校准表，不阻塞首屏 HTTP 请求；
4. runtime.start_prewarm_threads 错峰优先级（demo-prewarm 降级至 Tier 3 + 新增 volume-surge-prewarm）；
5. Resonance / ReboundPicks / VolumePulse / BottomSignal / Intraday / MarketReport 磁盘 SWR 秒开验证。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from core.swr_cache import DiskSWRCache
from index_engine import IndexEngine
from ice_engine import IceEngine
from resonance_engine import ResonanceEngine
from rebound_picks_engine import ReboundPicksEngine
from volume_pulse_engine import VolumePulseEngine
from bottom_signal_engine import BottomSignalEngine
from engines.intraday.engine import IntradaySentimentEngine
from market_report import MarketReportEngine


class StartupPerfRegressionTests(unittest.TestCase):
    def test_disk_swr_singleflight_and_cold_hydration(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_path = os.path.join(tmp, "demo_live.json")
            calls = {"n": 0}
            gate = threading.Event()

            def compute():
                calls["n"] += 1
                gate.wait(timeout=2.0)
                return {"version": calls["n"], "items": [1, 2, 3]}

            swr1 = DiskSWRCache(
                name="unit_demo",
                snapshot_path=snap_path,
                ttl_fn=lambda: 60.0,
                compute_fn=compute,
            )

            results = []
            threads = [
                threading.Thread(target=lambda: results.append(swr1.get(force=False)))
                for _ in range(5)
            ]
            for t in threads:
                t.start()
            time.sleep(0.08)
            gate.set()
            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(calls["n"], 1, "并发冷启动应通过单飞合并为 1 次计算")
            self.assertEqual(len(results), 5)
            self.assertTrue(os.path.exists(snap_path))

            # 模拟进程重启：新建实例从磁盘水合，应毫秒级返回旧快照并后台刷新
            bg_done = threading.Event()

            def compute_v2():
                calls["n"] += 1
                time.sleep(0.05)
                bg_done.set()
                return {"version": calls["n"], "items": [4, 5, 6]}

            swr2 = DiskSWRCache(
                name="unit_demo",
                snapshot_path=snap_path,
                ttl_fn=lambda: 60.0,
                compute_fn=compute_v2,
            )
            t0 = time.monotonic()
            out = swr2.get(force=False)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.2)
            self.assertTrue(out.get("stale_refreshing"))
            self.assertEqual(out["version"], 1)

            self.assertTrue(bg_done.wait(timeout=2.0))
            time.sleep(0.05)
            fresh = swr2.get(force=False)
            self.assertEqual(fresh["version"], 2)
            self.assertFalse(fresh.get("stale_refreshing", False))

    def test_index_warm_all_prioritizes_default_symbol_and_daily(self):
        eng = IndexEngine()
        order = []

        def fake_rt(sym):
            order.append(("rt", sym))
            return {"close": 3000.0}

        def fake_kline(sym, scale="240", count=250):
            order.append(("kline", sym, str(scale)))
            return MagicMock()

        with patch.object(eng, "fetch_index_realtime", side_effect=fake_rt), \
                patch.object(eng, "fetch_index_kline", side_effect=fake_kline), \
                patch.object(eng, "analyze_index_macro", return_value={"ok": True}) as mock_ana:
            eng.warm_all()

        self.assertEqual(order[0], ("rt", "sh000001"))
        self.assertEqual(order[1], ("kline", "sh000001", "240"))
        mock_ana.assert_called_once_with("sh000001", scale="240")

    def test_ice_predict_triggers_async_calibration_instead_of_blocking(self):
        import pandas as pd

        eng = IceEngine()
        fake_calib = {
            "symbol": "sh000001",
            "asof_date": "2026-12-17",
            "vol_model": {"validation": {}},
        }
        fake_frame = pd.DataFrame([{
            "date": "2026-12-18",
            "close": 3400.0,
            "sigma10_pct": 4.5,
            "band_q16": -4.0,
            "band_q84": 4.2,
            "band_q05": -7.5,
            "band_q95": 7.8,
            "ret20": -2.0,
            "dev_ma20": -1.5,
            "ret60": 1.0,
            "consec_down": 2,
            "vol_ratio20": 0.85,
            "vol_ratio60": 0.90,
            "dd20": -2.5,
            "vol_shrink": 0.80,
            "margin_chg20": -1.0,
            "margin5d_pct": -0.5,
            "ret5": -1.0,
            "amp_pct": 1.2,
        }])

        with patch.object(eng, "_load_calibration", return_value=fake_calib), \
                patch.object(eng, "build_frame", return_value=fake_frame), \
                patch.object(eng, "fetch_live_sentiment", return_value={"status": "ok"}), \
                patch.object(eng, "_trigger_async_calibrate") as mock_async_cal, \
                patch.object(eng, "calibrate") as mock_sync_cal:
            res = eng.predict("sh000001")

        self.assertEqual(res.get("status"), "success")
        self.assertTrue(res.get("calibration_refreshing"))
        mock_async_cal.assert_called_once_with("sh000001")
        mock_sync_cal.assert_not_called()

    def test_runtime_prewarm_tiers_demote_demo_and_include_volume_surge(self):
        import core.runtime as rt

        launched = []
        fake_container = MagicMock()

        class FakeThread:
            def __init__(self, target=None, args=(), daemon=True, name=""):
                self._target = target
                self._args = args
                self.name = name

            def start(self):
                if self.name == "prewarm-orchestrator":
                    self._target(*self._args)
                else:
                    launched.append(self.name)

        with patch.object(rt.threading, "Thread", FakeThread):
            rt.start_prewarm_threads(container=fake_container, stagger_delays=(0.0, 0.0, 0.0))

        self.assertIn("index-prewarm", launched[:3])
        self.assertNotIn("demo-prewarm", launched[:3], "demo-prewarm 不应在 Tier 1 抢占首屏资源")
        self.assertIn("demo-prewarm", launched)
        self.assertIn("volume-surge-prewarm", launched)

    def test_heavy_engines_hydrate_disk_snapshot_for_instant_swr(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) ResonanceEngine
            Path(tmp, "resonance_live.json").write_text(
                json.dumps({"indices": [{"symbol": "sh000001"}], "summary": {}}), encoding="utf-8"
            )
            res_eng = ResonanceEngine(index_engine=MagicMock(), cache_dir=tmp)
            with patch.object(res_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = res_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 2) ReboundPicksEngine
            Path(tmp, "rebound_picks_live.json").write_text(
                json.dumps({"boards": [], "picks": []}), encoding="utf-8"
            )
            reb_eng = ReboundPicksEngine(intraday_engine=MagicMock(), cache_dir=tmp)
            with patch.object(reb_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = reb_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 3) VolumePulseEngine
            Path(tmp, "volume_pulse_live.json").write_text(
                json.dumps({"indices": {"sh000001": {"status": "ok"}}}), encoding="utf-8"
            )
            vp_eng = VolumePulseEngine(cache_dir=tmp)
            with patch.object(vp_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = vp_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 4) BottomSignalEngine
            Path(tmp, "bottom_signal_live.json").write_text(
                json.dumps({"available": True, "stage": "NORMAL"}), encoding="utf-8"
            )
            bs_eng = BottomSignalEngine(cache_dir=tmp, anchor_path=os.path.join(tmp, "anchors.json"))
            with patch.object(bs_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = bs_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 5) IntradaySentimentEngine
            Path(tmp, "live_latest.json").write_text(
                json.dumps({"type": "intraday", "date": "2026-12-18"}), encoding="utf-8"
            )
            intra_eng = IntradaySentimentEngine(cache_dir=tmp)
            with patch.object(intra_eng, "resolve_dates", return_value={"today": "2026-12-18", "prev": "2026-12-17", "phase": "closed"}), \
                    patch.object(intra_eng, "_trigger_live_swr_refresh") as mock_bg:
                out = intra_eng.build_intraday(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 6) MarketReportEngine (today review & focus SWR)
            Path(tmp, "review_2026-12-18.json").write_text(
                json.dumps({"date": "2026-12-18", "headline": {}}), encoding="utf-8"
            )
            Path(tmp, "focus_2026-12-18.json").write_text(
                json.dumps({"base_date": "2026-12-18", "focus_date": "2026-12-21"}), encoding="utf-8"
            )
            rep_eng = MarketReportEngine(report_dir=tmp)
            cal = {"base": "2026-12-18", "focus": "2026-12-21", "trading_dates": ["2026-12-17", "2026-12-18"]}
            with patch.object(rep_eng, "resolve_dates", return_value=cal), \
                    patch.object(rep_eng, "_trigger_report_swr") as mock_bg:
                rev = rep_eng.build_review()
                foc = rep_eng.build_focus()
                self.assertTrue(rev.get("stale_refreshing"))
                self.assertTrue(foc.get("stale_refreshing"))
                self.assertEqual(mock_bg.call_count, 2)


    def test_atlas_rejects_stale_panel_gap_and_old_live_snapshot(self):
        import numpy as np
        import pandas as pd
        import atlas_picker_engine as ape

        # 1) 面板止于 2026-12-03，目标交易日 2026-12-18（中间缺 10 个交易日）必须返回 None 回退实时日K
        dates = pd.bdate_range("2026-10-01", "2026-12-03").strftime("%Y-%m-%d").tolist()
        T, N = len(dates), 1
        bundle = {
            "dates": dates,
            "codes": ["600406"],
            "code_to_idx": {"600406": 0},
            "O": np.full((T, N), 40.0),
            "H": np.full((T, N), 41.0),
            "L": np.full((T, N), 39.0),
            "C": np.full((T, N), 40.0),
            "V": np.full((T, N), 1_000_000.0),
            "A": np.full((T, N), 40_000_000.0),
            "RC": np.full((T, N), 20.0),
        }
        qm = {
            "price": 20.5, "prev_close": 20.0, "open": 20.1, "high": 20.8, "low": 19.9,
            "volume": 1_200_000.0, "amount": 24_600_000.0,
        }
        self.assertIsNone(ape.AtlasPickerEngine._build_live_kline_from_panel(bundle, "600406", qm, "2026-12-18"))
        # 紧邻下一交易日 2026-12-04 仍允许快速拼接
        self.assertIsNotNone(ape.AtlasPickerEngine._build_live_kline_from_panel(bundle, "600406", qm, "2026-12-04"))

        # 2) 一周前 (2026-12-12) 的实时快照在 2026-12-19 不得被冷启动恢复
        with tempfile.TemporaryDirectory() as tmp:
            snap_path = os.path.join(tmp, "atlas_live_snapshot.json")
            Path(snap_path).write_text(json.dumps({
                "_schema": ape.HISTORY_SNAPSHOT_SCHEMA,
                "_saved_at": time.time(),
                "mode": "live",
                "target_date": "2026-12-12",
                "market_context": {"window_label": "old"},
                "pool": [{"code": "600406"}],
            }), encoding="utf-8")
            eng = ape.AtlasPickerEngine(live_snapshot_path=snap_path)
            self.assertIsNone(eng._live_cache, "跨交易日旧推荐快照不应在冷启动被直接展示")


    def test_http_client_subhost_isolation_single_flight_mirror_and_stale_fallback(self):
        import requests as _req
        from unittest.mock import MagicMock, patch
        from core.http_client import (
            HostCircuitBreaker,
            ThreadLocalHttpClient,
            get_http_health_tracker,
        )

        tracker = get_http_health_tracker()
        tracker.reset()
        try:
            # 1) 东财子域名熔断隔离：push2 熔断不得连坐 push2ex / datacenter-web
            cb = HostCircuitBreaker(failure_threshold=2, recovery_timeout=30.0)
            cb.record_failure("https://push2.eastmoney.com/api/qt/clist/get")
            cb.record_failure("https://push2.eastmoney.com/api/qt/clist/get")
            ok_push2, b_push2, _ = cb.allow_request("https://push2.eastmoney.com/api/qt/clist/get")
            ok_push2ex, b_push2ex, _ = cb.allow_request("https://push2ex.eastmoney.com/getTopicZTPool")
            ok_dc, b_dc, _ = cb.allow_request("https://datacenter-web.eastmoney.com/api/data/v1/get")
            self.assertFalse(ok_push2)
            self.assertEqual(b_push2, "eastmoney.com")
            self.assertTrue(ok_push2ex)
            self.assertEqual(b_push2ex, "push2ex.eastmoney.com")
            self.assertTrue(ok_dc)
            self.assertEqual(b_dc, "datacenter-web.eastmoney.com")

            # 2) URL 级并发 Single-Flight 合并
            client = ThreadLocalHttpClient(default_timeout=4.0, stale_ttl_sec=600.0)
            calls = []

            def slow_get(url, **kwargs):
                calls.append(url)
                time.sleep(0.06)
                m = MagicMock(status_code=200)
                m.json.return_value = {"ok": True, "n": len(calls)}
                return m

            fake_sess = MagicMock(get=MagicMock(side_effect=slow_get))
            with patch.object(client, "get_session", return_value=fake_sess):
                outs = []
                def worker():
                    outs.append(client.get_json("https://push2ex.eastmoney.com/getTopicZDFenBu", attempts=1))
                ts = [threading.Thread(target=worker) for _ in range(4)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join()
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(outs), 4)
            self.assertTrue(all(o == {"ok": True, "n": 1} for o in outs))

            # 3) 故障 Stale 兜底：后续上游断连时返回最近一次有效快照
            broken_sess = MagicMock(get=MagicMock(side_effect=_req.ConnectionError("RemoteDisconnected")))
            with patch.object(client, "get_session", return_value=broken_sess):
                fallback = client.get_json("https://push2ex.eastmoney.com/getTopicZDFenBu", attempts=1)
            self.assertEqual(fallback, {"ok": True, "n": 1})

            # 4) 东财 push2 失败后自动切换 82.push2 镜像节点
            seen_urls = []
            def mirror_get(url, **kwargs):
                seen_urls.append(url)
                if "82.push2.eastmoney.com" not in url:
                    raise _req.ConnectionError("primary reset")
                m = MagicMock(status_code=200)
                m.json.return_value = {"mirror": True}
                return m

            mirror_sess = MagicMock(get=MagicMock(side_effect=mirror_get))
            with patch.object(client, "get_session", return_value=mirror_sess):
                res = client.get_json("https://push2.eastmoney.com/api/qt/ulist.np/get", attempts=2)
            self.assertEqual(res, {"mirror": True})
            self.assertTrue(any("82.push2.eastmoney.com" in u for u in seen_urls))
        finally:
            tracker.reset()

    def test_data_fetcher_tencent_mirror_failover(self):
        import requests as _req
        from unittest.mock import MagicMock, patch
        from core.http_client import get_http_health_tracker
        from data_fetcher import DataFetcher

        tracker = get_http_health_tracker()
        tracker.reset()
        try:
            df_fetcher = DataFetcher()
            called = []

            def fake_get(url, **kwargs):
                called.append(url)
                if "web.ifzq.gtimg.cn" in url:
                    raise _req.ConnectionError("primary tencent timeout")
                m = MagicMock(status_code=200)
                m.json.return_value = {
                    "data": {
                        "sh600519": {
                            "qfqday": [["2026-12-18", "1500", "1510", "1520", "1490", "10000"]]
                        }
                    }
                }
                return m

            fake_sess = MagicMock(get=MagicMock(side_effect=fake_get))
            with patch.object(df_fetcher._http, "get_session", return_value=fake_sess):
                recs = df_fetcher._fetch_tencent_qfq_records("sh600519", "daily", 10)
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["_source"], "tencent")
            self.assertEqual(recs[0]["_adjustment"], "qfq")
            self.assertTrue(any("proxy.finance.qq.com" in u for u in called))
        finally:
            tracker.reset()


    def test_pit_local_kline_and_fast_panel_export(self):
        import pandas as pd
        from unittest.mock import patch
        from core.cn_calendar import latest_completed_cn_trade_date
        from core.pit_store import PITStore
        from data_fetcher import DataFetcher
        import factor_engine as fe

        with tempfile.TemporaryDirectory() as tmp:
            store = PITStore(root_dir=tmp)
            end_d = str(latest_completed_cn_trade_date())
            dates = pd.bdate_range(end=end_d, periods=130).strftime("%Y-%m-%d").tolist()
            # 构造 62 只股票满足 MIN_CROSS_SECTION=60
            codes = [f"600{i:03d}" for i in range(1, 63)]
            rows = []
            sec_rows = []
            for idx, c in enumerate(codes):
                sec_rows.append({"code": c, "name": f"测试{idx}", "list_date": dates[0], "delist_date": ""})
                base = 10.0 + idx * 0.5
                for j, d in enumerate(dates):
                    px = base + j * 0.05
                    # 模拟中途 2 倍复权因子跳变，检验 qfq 折算连续性
                    hfq = 1.0 if j < 60 else 2.0
                    rows.append({
                        "trade_date": d,
                        "code": c,
                        "open": px,
                        "high": px * 1.02,
                        "low": px * 0.98,
                        "close": px,
                        "preclose": px,
                        "volume": 100000.0,
                        "amount": px * 100000.0,
                        "turn": 1.2,
                        "pct_chg": 0.5,
                        "is_st": 0,
                        "tradestatus": 1,
                        "hfq_factor": hfq,
                    })
            store.upsert_securities(sec_rows)
            store.upsert_bars_df(pd.DataFrame(rows))
            store.recompute_daily_aggregates(dates[-5:], source="unit_test")

            # 1) DataFetcher 本地 PIT 日K / 周K 读取（零 HTTP 请求）
            fetcher = DataFetcher()
            with patch("core.pit_store.get_default_pit_store", return_value=store):
                daily_recs = fetcher._fetch_pit_local_records("600001", "daily", 60)
                weekly_recs = fetcher._fetch_pit_local_records("600001", "weekly", 20)
            self.assertEqual(len(daily_recs), 60)
            self.assertEqual(daily_recs[-1]["d"], dates[-1])
            self.assertEqual(daily_recs[-1]["_source"], "pit_store")
            self.assertEqual(daily_recs[-1]["_adjustment"], "qfq")
            self.assertGreaterEqual(len(weekly_recs), 15)

            # 2) FactorEngine 直接从 PITStore 秒级导出面板（零 HTTP 请求）
            panel = fe.build_panel_from_pit(store, codes=codes, bars=200, top_n=62)
            self.assertIsNotNone(panel)
            self.assertEqual(panel.meta.get("source"), "pit_store_local")
            self.assertEqual(len(panel.codes), 62)
            self.assertEqual(len(panel.dates), 130)
            self.assertEqual(str(panel.dates[-1]), dates[-1])

    def test_provider_registry_and_datasources_health(self):
        from unittest.mock import MagicMock, patch
        from core.providers import ProviderRegistry

        reg = ProviderRegistry()
        # Tushare Pro 在配置 Token 后按公式正确折算 qfq
        with patch.dict(os.environ, {"TUSHARE_TOKEN": "demo_tok", "QUANT_PRIMARY_PROVIDER": "tushare"}):
            self.assertTrue(reg.tushare.is_available())
            self.assertEqual(reg.ordered_providers("kline")[0].name, "tushare")
            fake_daily = [
                {"trade_date": "20261217", "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5, "vol": 100.0},
                {"trade_date": "20261218", "open": 10.5, "high": 11.2, "low": 10.2, "close": 11.0, "vol": 120.0},
            ]
            fake_adj = [
                {"trade_date": "20261217", "adj_factor": 1.0},
                {"trade_date": "20261218", "adj_factor": 2.0},
            ]
            with patch.object(reg.tushare, "_call", side_effect=[fake_daily, fake_adj]):
                recs = reg.fetch_kline_records("600519", "daily", 10)
            self.assertEqual(len(recs), 2)
            self.assertEqual(recs[0]["_source"], "tushare")
            self.assertEqual(recs[0]["_adjustment"], "qfq")
            self.assertAlmostEqual(recs[0]["c"], 5.25, places=2)
            self.assertAlmostEqual(recs[1]["c"], 11.0, places=2)

        # MiniQMT Bridge 实时快照路由
        with patch.dict(os.environ, {"QUANT_QMT_BRIDGE_URL": "http://127.0.0.1:18765", "QUANT_PRIMARY_PROVIDER": "auto"}):
            mock_r = MagicMock(status_code=200)
            mock_r.json.return_value = {"date": "2026-12-18", "open": 1500.0, "close": 1510.0, "high": 1520.0, "low": 1495.0, "volume": 10000.0}
            with patch("core.providers.requests.get", return_value=mock_r):
                q = reg.fetch_realtime_quote("600519")
            self.assertIsNotNone(q)
            self.assertEqual(q["source"], "qmt_bridge")
            self.assertEqual(q["close"], 1510.0)

        # /api/health/datasources 健康看板结构校验
        import app as app_mod
        payload = app_mod.health_datasources()
        self.assertIn("pit_store", payload)
        self.assertIn("factor_panel", payload)
        self.assertIn("providers", payload)
        self.assertIn("runtime_tuning", payload)
        self.assertIn("http_buckets", payload)


if __name__ == "__main__":
    unittest.main()
