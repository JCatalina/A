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

        expected = {
            "/": "GET",
            "/api/index/analysis": "GET",
            "/api/index/ice": "GET",
            "/api/index/resonance": "GET",
            "/api/index/rebound-picks": "GET",
            "/api/index/volume-pulse": "GET",
            "/api/us/index/analysis": "GET",
            "/api/us/market/indices": "GET",
            "/api/market/indices": "GET",
            "/api/stock/list": "GET",
            "/api/stock/analysis": "GET",
            "/api/screener/run": "POST",
            "/api/screener/status": "GET",
            "/api/screener/results": "GET",
            "/api/factor/latest": "GET",
            "/api/eval/latest": "GET",
            "/api/news/feed": "GET",
            "/api/news/digest": "GET",
            "/api/news/refresh": "POST",
            "/api/news/item/{news_id}": "GET",
            "/api/news/item/{news_id}/reinterpret": "POST",
            "/api/report/review": "GET",
            "/api/report/focus": "GET",
            "/api/report/dates": "GET",
            "/api/report/archive-snapshot": "POST",
            "/api/intraday/sentiment": "GET",
            "/api/intraday/archive": "POST",
            "/api/prediction/journal": "GET",
            "/api/prediction/generate": "POST",
            "/api/prediction/verify": "POST",
        }
        self.assertEqual(len(expected), 30)
        for path, method in expected.items():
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


if __name__ == "__main__":
    unittest.main()
