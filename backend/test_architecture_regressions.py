"""
v4.0.0 后端模块化架构契约回归测试：
1. 验证 app.py 注册了全部 30 个预期 REST/页面端点与 HTTP 方法。
2. 验证 intraday_engine 外观模块完整导出拆分子包的所有类、函数与常量。
3. 验证 ThreadLocalHttpClient 强制 trust_env=False 且线程间 session 严格隔离。
4. 验证 RefreshScheduler 注册表支持扩展任务且单任务异常不阻断后续任务。
"""
from __future__ import annotations

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class ArchitectureContractTests(unittest.TestCase):
    def test_fastapi_routes_complete_and_unchanged(self):
        import app as main_app

        route_map = {}

        def _collect(routes):
            for r in routes:
                orig = getattr(r, "original_router", None)
                if orig is not None:
                    _collect(orig.routes)
                    continue
                path = getattr(r, "path", None)
                methods = getattr(r, "methods", None)
                if path and methods:
                    route_map.setdefault(path, set()).update(m.upper() for m in methods)

        _collect(main_app.app.routes)
        schema_paths = main_app.app.openapi().get("paths", {})
        for path, ops in schema_paths.items():
            for m in ops.keys():
                route_map.setdefault(path, set()).add(m.upper())

        expected = [
            ("/", "GET"),
            ("/api/index/analysis", "GET"),
            ("/api/index/ice", "GET"),
            ("/api/index/resonance", "GET"),
            ("/api/index/rebound-picks", "GET"),
            ("/api/index/volume-pulse", "GET"),
            ("/api/us/index/analysis", "GET"),
            ("/api/us/market/indices", "GET"),
            ("/api/market/indices", "GET"),
            ("/api/market/global-style", "GET"),
            ("/api/atlas/picks", "GET"),
            ("/api/atlas/backtest", "GET"),
            ("/api/stock/list", "GET"),
            ("/api/stock/analysis", "GET"),
            ("/api/screener/run", "POST"),
            ("/api/screener/status", "GET"),
            ("/api/screener/results", "GET"),
            ("/api/factor/latest", "GET"),
            ("/api/eval/latest", "GET"),
            ("/api/news/feed", "GET"),
            ("/api/news/digest", "GET"),
            ("/api/news/refresh", "POST"),
            ("/api/news/item/{news_id}", "GET"),
            ("/api/news/item/{news_id}/reinterpret", "POST"),
            ("/api/report/review", "GET"),
            ("/api/report/focus", "GET"),
            ("/api/report/dates", "GET"),
            ("/api/market/trading-dates", "GET"),
            ("/api/report/archive-snapshot", "POST"),
            ("/api/intraday/sentiment", "GET"),
            ("/api/intraday/archive", "POST"),
            ("/api/prediction/journal", "GET"),
            ("/api/prediction/generate", "POST"),
            ("/api/prediction/verify", "POST"),
            ("/api/watchlist", "GET"),
            ("/api/watchlist", "POST"),
            ("/api/watchlist/{code}", "PATCH"),
            ("/api/watchlist/{code}", "DELETE"),
        ]
        self.assertEqual(len(expected), 38)
        for path, method in expected:
            self.assertIn(path, route_map, f"Missing route: {path}")
            self.assertIn(method, route_map[path], f"Method {method} missing on {path}")

    def test_intraday_facade_exports_and_paths(self):
        import intraday_engine as ie

        required_symbols = [
            "IntradaySentimentEngine",
            "qq_multiday_to_trends",
            "compute_turnover_comparison",
            "parse_zdfenbu",
            "summarize_limit_pools",
            "compare_zt_themes",
            "_parse_sina_boards",
            "_parse_qq_boards",
            "analyze_board_history_and_excess",
            "build_board_leadership_roles",
            "identify_main_attack",
            "compute_sentiment_score",
            "evaluate_participation_decision",
            "_build_compare_rows",
            "INTRADAY_DIR",
            "REPORT_DIR",
        ]
        for sym in required_symbols:
            self.assertTrue(hasattr(ie, sym), f"Missing facade export: {sym}")

        # 缓存目录必须继续落于 backend/cache/ 之下，不能因包迁入 engines/intraday/ 而偏移
        self.assertEqual(
            os.path.normpath(ie.INTRADAY_DIR),
            os.path.normpath(os.path.join(BACKEND_DIR, "cache", "intraday")),
        )
        self.assertEqual(
            os.path.normpath(ie.REPORT_DIR),
            os.path.normpath(os.path.join(BACKEND_DIR, "cache", "reports")),
        )

    def test_thread_local_http_client_isolation_and_trust_env(self):
        from core.http_client import ThreadLocalHttpClient

        client = ThreadLocalHttpClient(pool_size=4)
        s_main = client.get_session()
        self.assertFalse(s_main.trust_env)

        worker_sessions = []

        def _worker():
            s = client.get_session()
            self.assertFalse(s.trust_env)
            worker_sessions.append(s)

        t = threading.Thread(target=_worker)
        t.start()
        t.join()
        self.assertEqual(len(worker_sessions), 1)
        self.assertIsNot(s_main, worker_sessions[0])

    def test_scheduler_job_registry_error_isolation(self):
        from scheduler import RefreshScheduler

        fetcher = MagicMock()
        scanner = MagicMock()
        index_eng = MagicMock()
        ice_eng = MagicMock()
        sched = RefreshScheduler(fetcher, scanner, index_eng, ice_eng)

        called = []

        def _bad_job():
            called.append("bad")
            raise RuntimeError("boom")

        def _good_job():
            called.append("good")

        sched.register_intraday_job("bad", _bad_job)
        sched.register_intraday_job("good", _good_job)
        sched.warm_intraday()
        self.assertEqual(called, ["bad", "good"])

    def test_point_in_time_replay_isolation_index_ice_scanner(self):
        import pandas as pd
        from index_engine import IndexEngine
        from ice_engine import IceEngine
        from scanner_engine import ScannerEngine

        # 1. IndexEngine 点时间截断且不调用实时行情、不污染实时缓存
        idx = IndexEngine()
        dates = [f"2026-11-{d:02d}" for d in range(1, 29)]
        sample_df = pd.DataFrame({
            "date": dates,
            "open": [3000 + i for i in range(len(dates))],
            "close": [3005 + i for i in range(len(dates))],
            "high": [3010 + i for i in range(len(dates))],
            "low": [2995 + i for i in range(len(dates))],
            "volume": [100000 + i * 100 for i in range(len(dates))],
            "amount": [1e9 for _ in dates],
            "change_pct": [0.5 for _ in dates],
        })
        idx.fetch_index_kline = lambda symbol, scale, count=150, include_realtime=True, asof_date=None: (
            sample_df[sample_df["date"] <= asof_date].reset_index(drop=True) if asof_date else sample_df.copy()
        )
        rt_called = []
        idx.fetch_index_realtime = lambda sym: rt_called.append(sym) or {"close": 9999.0, "change_pct": 9.9, "date": "2026-11-28"}
        replay_res = idx.analyze_index_macro("sh000001", "240", asof_date="2026-11-20")
        self.assertEqual(rt_called, [])
        self.assertTrue(replay_res["is_replay"])
        self.assertEqual(replay_res["asof_date"], "2026-11-20")
        self.assertEqual(replay_res["daily_kline_full"][-1]["date"], "2026-11-20")
        self.assertNotIn("sh000001:240", idx._macro_cache)

        # 2. IceEngine 点时间截断、禁止触发 calibrate、禁止调用 fetch_live_sentiment
        ice = IceEngine()
        ice._load_calibration = lambda sym: {
            "symbol": sym, "asof_date": "2026-11-28",
            "baseline_rebound_hit_10d_pct": 40.0,
            "vol_model": {"validation": {"status": "insufficient_oos", "n": 20}},
        }
        ice.build_frame = lambda sym, lookback=4000: pd.DataFrame({
            "date": ["2026-11-26", "2026-11-27", "2026-11-28"],
            "sigma10_pct": [3.5, 4.0, 9.5],
            "ret20": [-1.0, -2.0, 5.0],
            "dev_ma20": [-1.0, -1.5, 3.0],
            "ret60": [1.0, 0.5, 4.0],
            "consec_down": [1, 2, 0],
            "vol_ratio20": [0.9, 1.1, 1.8],
            "margin5d_pct": [0.2, 0.1, 1.0],
            "ice_p_ret20": [0.3, 0.4, 0.8],
            "ice_p_dev": [0.3, 0.4, 0.8],
            "ice_p_vol": [0.4, 0.5, 0.9],
            "ice_p_margin": [0.4, 0.5, 0.8],
            "ice_p_ret60": [0.5, 0.5, 0.7],
            "ice_p_consec": [0.6, 0.7, 0.2],
        })
        calib_calls = []
        live_calls = []
        ice.calibrate = lambda sym: calib_calls.append(sym) or {}
        ice.fetch_live_sentiment = lambda: live_calls.append(1) or {"up_count": 9999}
        ice_res = ice.predict("sh000001", asof_date="2026-11-27")
        self.assertEqual(ice_res["status"], "success")
        self.assertTrue(ice_res["is_replay"])
        self.assertEqual(ice_res["asof_date"], "2026-11-27")
        self.assertEqual(calib_calls, [])
        self.assertEqual(live_calls, [])
        self.assertNotIn("sh000001", ice._pred_cache)

        # 3. ScannerEngine 点时间截断、禁用 factor_model 防前视、禁用今日 stock_info 换手率
        fake_fetcher = MagicMock()
        all_days = [f"2026-08-{(i % 28) + 1:02d}" for i in range(65)]
        all_days = pd.date_range("2026-08-01", periods=90, freq="B").strftime("%Y-%m-%d").tolist()
        stock_df = pd.DataFrame({
            "date": all_days,
            "open": [100.0 + i * 0.2 for i in range(len(all_days))],
            "close": [100.5 + i * 0.2 for i in range(len(all_days))],
            "high": [101.0 + i * 0.2 for i in range(len(all_days))],
            "low": [99.5 + i * 0.2 for i in range(len(all_days))],
            "volume": [10000.0 + i * 50 for i in range(len(all_days))],
            "change_pct": [0.4 for _ in all_days],
        })
        stock_df.attrs["adjustment"] = "qfq"
        fake_fetcher.get_stock_list.return_value = [{"code": "600519", "name": "贵州茅台", "turnover": 9.99}]
        fake_fetcher.get_kline.return_value = stock_df
        fake_fetcher.get_stock_name.return_value = "贵州茅台"
        fake_fetcher.get_stock_industry.return_value = "白酒"
        fake_factor = MagicMock()
        scanner = ScannerEngine(fake_fetcher, factor_engine=fake_factor)
        cutoff = all_days[-5]
        st_res = scanner.analyze_single_stock("600519", period="daily", asof_date=cutoff)
        self.assertIsNotNone(st_res)
        self.assertTrue(st_res["is_replay"])
        self.assertEqual(st_res["asof_date"], cutoff)
        self.assertEqual(st_res["kline_chart_data"][-1]["date"], cutoff)
        self.assertEqual(st_res["turnover"], 0.0)
        self.assertFalse(st_res["factor_model"]["available"])
        fake_factor.score.assert_not_called()

    def test_global_style_engine_parsing_spread_and_stale_fallback(self):
        from global_style_engine import (
            GlobalStyleEngine,
            compute_style_spread,
            parse_qq_quotes,
            parse_sina_global,
        )

        qq_txt = (
            'v_sz399006="51~创业板指~399006~2469.09~2542.30~2500~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~-2.88";\n'
            'v_sh000688="1~科创50~000688~1371.68~1422.00~1400~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~-3.54";\n'
            'v_sh000922="1~中证红利~000922~5467.08~5494.00~5480~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~-0.49";\n'
            'v_sh512890="1~红利低波ETF~512890~1.242~1.246~1.244~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~-0.32";\n'
            'v_sz399986="51~中证银行~399986~8054.58~8063.45~8060~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~-0.11";\n'
            'v_sh000932="1~中证消费~000932~13168.54~13067.92~13100~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261202112000~0~0.77";\n'
            'v_us.IXIC="200~纳斯达克~.IXIC~24800.05~24479.21~24566~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~2026-12-02 05:15:00~320.84~1.31";\n'
        )
        qq_map = parse_qq_quotes(qq_txt)
        self.assertEqual(len(qq_map), 7)
        self.assertAlmostEqual(qq_map["sh512890"]["price"], 1.242)

        sina_txt = (
            'var hq_str_znb_KOSPI="首尔综合指数,5332.1800,47.60,0.90,2:27 AM,1759127220,2026-12-02,11:21:20,5383,5284";\n'
            'var hq_str_hf_NQ="27312.375,,27313.0,27314.5,27544.25,27297.75,11:21:36,27563.25,27481.0,0,1,1,2026-12-02";\n'
        )
        sina_map = parse_sina_global(sina_txt)
        self.assertIn("znb_KOSPI", sina_map)
        self.assertIn("hf_NQ", sina_map)
        self.assertAlmostEqual(sina_map["hf_NQ"]["change_pct"], -0.91, places=2)

        sp = compute_style_spread([-2.88, -3.54], -0.49)
        self.assertEqual(sp["label"], "防守避险")
        self.assertEqual(sp["tone"], "defense")
        self.assertAlmostEqual(sp["spread_pct"], -2.72, places=2)

        eng = GlobalStyleEngine()
        eng._fetch_qq_batch = lambda: qq_map
        eng._fetch_sina_global_batch = lambda: sina_map
        snap = eng.get_snapshot(force=True)
        self.assertFalse(snap["stale"])
        self.assertEqual([x["name"] for x in snap["global_indices"]], ["韩国KOSPI", "纳指期货", "纳斯达克"])
        self.assertEqual([x["name"] for x in snap["defense_indices"]], ["中证红利", "红利低波", "中证银行", "中证消费"])

        # 数据源异常断开时回退陈旧缓存
        eng._fetch_qq_batch = lambda: {}
        eng._fetch_sina_global_batch = lambda: {}
        stale_snap = eng.get_snapshot(force=True)
        self.assertTrue(stale_snap["stale"])
        self.assertEqual(len(stale_snap["defense_indices"]), 4)

    def test_host_rate_limiter_and_staggered_prewarm_and_scheduler_grace(self):
        from core.http_client import HostRateLimiter
        from core.runtime import start_prewarm_threads
        from scheduler import RefreshScheduler
        from datetime import datetime

        limiter = HostRateLimiter()
        b1, c1, g1 = limiter._bucket_and_rule("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get")
        b1_qt, c1_qt, _ = limiter._bucket_and_rule("https://qt.gtimg.cn/q=sh000001")
        b2, c2, g2 = limiter._bucket_and_rule("https://push2his.eastmoney.com/api/qt/stock/kline/get")
        self.assertEqual(b1, "web.ifzq.gtimg.cn")
        self.assertEqual(b1_qt, "qt.gtimg.cn")
        self.assertEqual(c1_qt, 6)
        self.assertEqual(c1, 4)
        self.assertGreater(g1, 0)
        self.assertEqual(b2, "eastmoney.com")
        self.assertEqual(c2, 3)
        with limiter.acquire("https://qt.gtimg.cn/q=sh000001"):
            pass

        called = []
        ev = threading.Event()

        def _rec(name):
            called.append(name)
            if len(called) >= 13:
                ev.set()

        fake_container = MagicMock()
        fake_container.factor_engine.panel_is_fresh.return_value = True
        fake_container.scanner_engine.ensure_demo_results.side_effect = lambda: _rec("demo")
        fake_container.index_engine.warm_all.side_effect = lambda: _rec("idx")
        fake_container.global_style_engine.get_snapshot.side_effect = lambda: _rec("style")
        fake_container.news_engine.refresh.side_effect = lambda force=True: _rec("news")
        fake_container.us_index_engine.warm_all.side_effect = lambda: _rec("us")
        fake_container.intraday_engine.build_intraday.side_effect = lambda: _rec("intra")
        fake_container.volume_pulse_engine.build.side_effect = lambda: _rec("pulse")
        fake_container.resonance_engine.build.side_effect = lambda: _rec("res")
        fake_container.ice_engine.warm_all.side_effect = lambda: _rec("ice")
        fake_container.market_report.build_review.side_effect = lambda: _rec("rev")
        fake_container.market_report.build_focus.side_effect = lambda: _rec("foc")
        fake_container.prediction_journal.sync_and_verify_all.side_effect = lambda: _rec("jrn")
        fake_container.rebound_picks_engine.build.side_effect = lambda: _rec("reb")
        fake_container.atlas_picker_engine.build.side_effect = lambda: _rec("atl")

        start_prewarm_threads(fake_container, stagger_delays=(0.0, 0.0, 0.0))
        self.assertTrue(ev.wait(timeout=3.0))

        sched = RefreshScheduler(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(),
            startup_grace_seconds=999.0,
        )
        sched._launch_auto_scan = MagicMock()
        sched._tick(now=None)
        sched._launch_auto_scan.assert_not_called()
        sched._tick(now=datetime(2026, 12, 2, 15, 10))
        sched._launch_auto_scan.assert_called_once()


if __name__ == "__main__":
    unittest.main()
