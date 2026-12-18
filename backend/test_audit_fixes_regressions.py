"""全面安全、高可用与量化口径审计修复防复发回归测试"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class TestAuditFixesRegressions(unittest.TestCase):
    def test_market_rules_four_board_limits(self):
        from core.market_rules import get_limit_pct, is_limit_down_pct, is_limit_up_pct

        self.assertEqual(get_limit_pct("920001", "北交新股"), 30.0)
        self.assertEqual(get_limit_pct("bj830001", "北交所"), 30.0)
        self.assertEqual(get_limit_pct("300750", "宁德时代"), 20.0)
        self.assertEqual(get_limit_pct("sh688981", "中芯国际"), 20.0)
        self.assertEqual(get_limit_pct("600001", "*ST测试"), 5.0)
        self.assertEqual(get_limit_pct("000001", "ST 平安"), 5.0)
        self.assertEqual(get_limit_pct("600519", "贵州茅台"), 10.0)

        self.assertFalse(is_limit_up_pct(12.0, "920001", "北交所"))
        self.assertTrue(is_limit_up_pct(29.5, "920001", "北交所"))
        self.assertTrue(is_limit_up_pct(4.85, "600001", "*ST测试"))
        self.assertTrue(is_limit_down_pct(-4.85, "600001", "*ST测试"))

        # 验证实时行情快照优先使用腾讯返回体 parts[1] 识别 ST/*ST 5% 涨停（即使不在 STOCK_META_MAP 中）
        from data_fetcher import DataFetcher
        parts = ["0"] * 45
        parts[1] = "*ST样例"
        parts[3] = "10.50"   # price (+5.0%)
        parts[4] = "10.00"   # prev_close
        parts[5] = "10.10"   # open
        parts[6] = "1000"    # vol (hands)
        parts[30] = "20261218150000"
        parts[32] = "5.00"   # change_pct
        parts[33] = "10.50"  # high
        parts[34] = "10.05"  # low
        parts[37] = "105"    # amount (wan)
        parts[38] = "1.20"   # turnover
        fake_resp = MagicMock(text="~".join(parts))
        fetcher = DataFetcher()
        with patch.object(fetcher, "_http_get", return_value=fake_resp):
            quote = fetcher.get_realtime_quote("600999")
        self.assertIsNotNone(quote)
        self.assertTrue(quote["is_limit_up"])
        self.assertFalse(quote["is_limit_down"])

    def test_atlas_scale_candidate_prices_scales_mini_kline_ohlc(self):
        from atlas_picker_engine import AtlasPickerEngine

        cand = {
            "price": 100.0,
            "dip_zone": [96.0, 98.0],
            "defense_price": 94.0,
            "mini_kline": [
                {"date": "2026-10-10", "open": 90.0, "high": 102.0, "low": 88.0, "close": 100.0, "bbi": 95.0}
            ],
        }
        AtlasPickerEngine._scale_candidate_prices(cand, 0.5)
        self.assertAlmostEqual(cand["price"], 50.0)
        self.assertEqual(cand["dip_zone"], [48.0, 49.0])
        self.assertAlmostEqual(cand["defense_price"], 47.0)
        mk = cand["mini_kline"][0]
        self.assertEqual((mk["open"], mk["high"], mk["low"], mk["close"], mk["bbi"]), (45.0, 51.0, 44.0, 50.0, 47.5))

    def test_intraday_t_live_mode_uses_st_date_for_ctx_asof_and_true_range(self):
        from intraday_t_engine import IntradayTEngine

        bars = [{"time": f"09:{30 + i:02d}", "price": 10.0, "vwap": 10.0, "pct": 0.0, "vol": 100.0, "amt": 100000.0} for i in range(15)]
        scanner = MagicMock()
        # 每日均存在大幅隔夜高开跳空(20%)但当日日内振幅仅 1% -> 仅 True Range 能识别高波动并将 bias_thr_pct 抬高至 > 1.5
        kline = []
        base = 10.0
        for i in range(16):
            base = base * 1.20 if i > 0 else base
            kline.append({"date": f"2026-11-{i + 1:02d}", "open": base, "high": base * 1.005, "low": base * 0.995, "close": base})
        scanner.analyze_single_stock.return_value = {"name": "平安银行", "clustered_levels": {}, "kline_chart_data": kline}

        eng = IntradayTEngine(data_fetcher=None, scanner_engine=scanner, atlas_picker_engine=None)
        eng._fetch_live_minute = MagicMock(side_effect=[
            (bars, 10.0, "2026-12-11", "1m"),
            (bars, 3000.0, "2026-12-11", "1m"),
        ])
        # 模拟周六盘前调用：墙钟为 2026-12-12（周六），分时实为周五 2026-12-11，ctx_asof 必须取周四 2026-12-10
        with patch("intraday_t_engine.now_cn", return_value=datetime(2026, 12, 12, 10, 0)):
            res = eng.analyze("000001", target_date=None, force=True)
        self.assertTrue(res["available"])
        scanner.analyze_single_stock.assert_called_once()
        _, kwargs = scanner.analyze_single_stock.call_args
        self.assertEqual(kwargs["asof_date"], "2026-12-10")
        self.assertGreater(res["environment"]["bias_thr_pct"], 2.0)

    def test_rebound_picks_vwap_is_volume_weighted_not_amount_squared(self):
        from rebound_picks_engine import detect_stock_launch_time

        # 前 10 分钟在 10 元放巨量 (每分钟 1000 手), 第 11 分钟拉到 10.30 元仅 10 手
        # 真实 VWAP 应极其贴近 10.003 元 (price=10.25 远高于真实 VWAP, 但若用价格平方加权会被拉高)
        rows = []
        cum_v = 0
        cum_a = 0.0
        for i in range(10):
            cum_v += 1000
            cum_a += 10.0 * 1000 * 100
            rows.append(f"09{30 + i:02d} 10.00 {cum_v} {cum_a:.1f}")
        # 拉升触发行: +2.5%, 量放大且站上真实 VWAP
        cum_v += 2000
        cum_a += 10.25 * 2000 * 100
        rows.append(f"0940 10.25 {cum_v} {cum_a:.1f}")
        res = detect_stock_launch_time(rows, prev_close=10.0, index_turn_time=None)
        self.assertIsNotNone(res["launch_time"])

    def test_eval_engine_excess_return_uses_idx_open_and_net_cost(self):
        from eval_engine import COST_PCT, ClusterEngine, IndicatorEngine, PredictionEngine, eval_one_stock

        n = 40
        dates = [(datetime(2026, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]
        df = pd.DataFrame({
            "date": dates,
            "open": [10.0] * n,
            "close": [10.5] * n,
            "high": [10.6] * n,
            "low": [9.9] * n,
            "volume": [100000.0] * n,
            "amount": [1000000.0] * n,
            "change_pct": [0.5] * n,
        })
        df.attrs["adjustment"] = "qfq"
        idx_open = {d: 3000.0 for d in dates}
        idx_close = {d: 3030.0 for d in dates}

        def _fake_ind(frame):
            d = frame.copy()
            d["atr"] = 0.2
            return {"df": d}

        with patch.object(IndicatorEngine, "calculate_all_indicators", side_effect=_fake_ind), \
             patch.object(ClusterEngine, "cluster_support_resistance", return_value={}), \
             patch.object(PredictionEngine, "predict_and_plan", return_value={
                 "signal_type": "buy", "bullish_score": 65, "composite_score": 60,
                 "trade_plan": {"stop_loss": 9.0, "rr_ratio": 2.0},
             }):
            recs = eval_one_stock(("600519", df, idx_close, 10, 50, 10, idx_open))
        self.assertTrue(recs)
        rec = recs[0]
        # 个股 ret_5 = (10.5 - 10.0) / 10.0 * 100 - COST_PCT = 5.0 - COST_PCT
        # 基准 (3030 - 3000) / 3000 * 100 = 1.0% -> exc_5 = 4.0 - COST_PCT
        self.assertAlmostEqual(rec["ret_5"], round(5.0 - COST_PCT, 2), places=2)
        self.assertAlmostEqual(rec["exc_5"], round(4.0 - COST_PCT, 2), places=2)

    def test_volume_surge_ex_dividend_day_uses_prev_close_factor(self):
        from factor_engine import Panel
        from volume_surge_engine import VolumeSurgeEngine

        n_days = 70
        dates = pd.bdate_range("2026-01-01", periods=n_days).strftime("%Y-%m-%d").tolist()
        code = "600519"
        # 昨日后复权 close=40.0, 昨日不复权 raw_close=20.0 (旧因子 2.0); 今日 10 送 10 除权后昨收变为 10.0, 现价 10.0 (平盘 0%)
        close_df = pd.DataFrame({code: [40.0] * n_days}, index=dates)
        raw_df = pd.DataFrame({code: [20.0] * n_days}, index=dates)
        vol_df = pd.DataFrame({code: [1e5] * n_days}, index=dates)
        amt_df = pd.DataFrame({code: [2e6] * n_days}, index=dates)
        panel = Panel({
            "open": close_df.copy(), "close": close_df, "high": close_df.copy(), "low": close_df.copy(),
            "volume": vol_df, "amount": amt_df, "raw_close": raw_df,
        })
        with tempfile.TemporaryDirectory() as td:
            npz_path = os.path.join(td, "panel.npz")
            panel.save(npz_path)
            fetcher = MagicMock()
            fetcher.get_stock_list.return_value = [{"code": code, "name": "贵州茅台", "price": 10.0, "amount": 8e8, "change_pct": 0.0}]
            fetcher.get_stock_name.return_value = "贵州茅台"
            fetcher.get_stock_industry.return_value = "白酒"
            quote_map = {
                code: {
                    "code": code, "name": "贵州茅台", "date": "2026-04-15",
                    "open": 10.0, "high": 10.05, "low": 9.95, "price": 10.0,
                    "prev_close": 10.0, "volume": 4e5, "amount": 8e8, "change_pct": 0.0,
                }
            }
            eng = VolumeSurgeEngine(data_fetcher=fetcher, panel_path=npz_path, quote_fetcher=lambda _codes: quote_map)
            res = eng.scan(multiplier=1.5, min_amount_yi=0.0, mode="all_anomaly", use_projected=False)
            self.assertEqual(res["total_matched"], 1)
            # 除权平盘在后复权上仍是 40.0, 与 ma20 偏离为 0% (旧代码错用昨日因子 2.0 会算出 20.0 暴跌 -50%)
            self.assertAlmostEqual(res["items"][0]["bias_ma20"], 0.0, places=2)

    def test_pit_baostock_error_raises_and_does_not_mark_done(self):
        from core.pit_baostock import BaoStockQueryError, _rs_to_rows, run_cold_backfill
        from core.pit_store import PITStore

        class _ErrRs:
            error_code = "-1"
            error_msg = "network reset"

        with self.assertRaises(BaoStockQueryError):
            _rs_to_rows(_ErrRs(), context="unit_test")

        class _OkRs:
            def __init__(self, fields, rows):
                self.error_code = "0"
                self.error_msg = "success"
                self.fields = fields
                self._rows = list(rows)
                self._i = -1

            def next(self):
                self._i += 1
                return self._i < len(self._rows)

            def get_row_data(self):
                return self._rows[self._i]

        class _FakeBS:
            def login(self):
                return type("LG", (), {"error_code": "0", "error_msg": "ok"})()

            def logout(self):
                return None

            def query_stock_basic(self):
                return _OkRs(
                    ["code", "code_name", "ipoDate", "outDate", "type"],
                    [["sh.600000", "浦发银行", "1999-11-10", "", "1"], ["sz.000001", "平安银行", "1991-04-03", "", "1"]],
                )

            def query_history_k_data_plus(self, bs_code, fields, **kwargs):
                if bs_code == "sz.000001":
                    return _ErrRs()
                return _OkRs(
                    ["date", "code", "open", "high", "low", "close", "preclose", "volume", "amount", "turn", "tradestatus", "pctChg", "isST"],
                    [["2026-11-02", bs_code, "10", "10.2", "9.9", "10.1", "10.0", "1000", "10000", "1.0", "1", "1.0", "0"]],
                )

            def query_adjust_factor(self, code, start_date, end_date):
                return _OkRs(["dividOperateDate", "backAdjustFactor"], [["2026-01-01", "2.5"]])

        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            res = run_cold_backfill(store, start_date="2026-11-01", end_date="2026-11-02", bs_module=_FakeBS())
            self.assertEqual(res["status"], "partial_error")
            self.assertEqual(res["failed_codes"], 1)
            prog = store.get_backfill_progress()
            self.assertIn("600000", prog)
            self.assertNotIn("000001", prog)

    def test_http_client_half_open_probe_and_404_isolation(self):
        from core.http_client import (
            CircuitOpenError,
            ThreadLocalHttpClient,
            get_circuit_breaker,
            get_http_health_tracker,
            throttled_request,
        )

        cb = get_circuit_breaker()
        tracker = get_http_health_tracker()
        tracker.reset()
        test_url = "https://example.invalid/unit_test_resource"
        try:
            for _ in range(cb.failure_threshold):
                cb.record_failure(test_url)
            # 强行让熔断窗过期进入半开
            bucket = cb._bucket(test_url)
            with cb._lock:
                cb._opened_until[bucket] = 0.001

            with self.assertRaises(KeyboardInterrupt):
                with throttled_request(test_url):
                    raise KeyboardInterrupt("simulated cancel")

            # 半开探针异常退出后不得永久锁死，下次应仍被放行
            allowed, _, _ = cb.allow_request(test_url)
            self.assertTrue(allowed)
            cb.record_success(test_url)

            # 连续 6 次 404 不应熔断整域名
            client = ThreadLocalHttpClient()
            fake_404 = MagicMock(status_code=404)
            with patch.object(client, "get_session", return_value=MagicMock(get=MagicMock(return_value=fake_404))):
                for _ in range(6):
                    self.assertIsNone(client.get_json(test_url, attempts=1))
            state, _ = cb.state_snapshot(bucket)
            self.assertEqual(state, "closed")
        finally:
            cb.reset()
            tracker.reset()

    def test_auth_non_ascii_cookie_jti_revocation_and_xff_rightmost(self):
        from fastapi import Request
        from core.auth import create_session_token, revoke_session_token, verify_session_token
        from routers.auth_router import _client_ip

        self.assertFalse(verify_session_token("测试.非ASCII签名"))
        self.assertFalse(verify_session_token("YWJj.中文签名"))

        fixed_now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone(timedelta(hours=8)))
        tok = create_session_token("lwj", now=fixed_now)
        self.assertTrue(verify_session_token(tok, now=fixed_now))
        self.assertTrue(revoke_session_token(tok, now=fixed_now))
        self.assertFalse(verify_session_token(tok, now=fixed_now))

        scope = {
            "type": "http",
            "client": ("127.0.0.1", 12345),
            "headers": [(b"x-forwarded-for", b"1.2.3.4, 203.0.113.9")],
        }
        req = Request(scope)
        with patch.dict(os.environ, {"APP_TRUST_PROXY": "true", "APP_TRUSTED_PROXY_HOPS": "1"}):
            self.assertEqual(_client_ip(req), "203.0.113.9")

    def test_date_path_traversal_rejected_and_prediction_journal_timedelta(self):
        from market_report import MarketReportEngine
        from prediction_journal import PredictionJournalEngine
        from volume_pulse_engine import VolumePulseEngine

        with tempfile.TemporaryDirectory() as td:
            mr = MarketReportEngine(report_dir=td)
            with self.assertRaises(ValueError):
                mr.build_review("../../etc/passwd")
            with self.assertRaises(ValueError):
                mr._disk_path("../escape.json")

            vp = VolumePulseEngine(cache_dir=td)
            with self.assertRaises(ValueError):
                vp.build(target_date="2026-02-30")

            # 非当日延迟核验时，prediction_journal 中的 timedelta 分支可正常执行不抛 NameError
            mock_mr = MagicMock()
            mock_mr.build_review.return_value = {
                "date": "2026-12-10",
                "indices": [
                    {"symbol": "sh000001", "pct": 0.8},
                    {"symbol": "sz399006", "pct": 1.1},
                ],
                "breadth": {"up": 3000, "down": 1800, "limit_up": 60, "limit_down": 5},
                "industries": {"top": [{"name": "半导体", "change_pct": 2.5}], "bottom": []},
            }
            mock_news = MagicMock()
            mock_news.list_news.return_value = {"data": [{"title": "测试利好", "published_at": "2026-12-09 20:00:00"}]}
            pj = PredictionJournalEngine(market_report=mock_mr, news_engine=mock_news, journal_dir=td)
            pj._save_one("2026-12-10", {
                "target_date": "2026-12-10",
                "status": "pending",
                "prediction": {"index_direction": "看涨", "index_change_range": [0.1, 1.0]},
            })
            ver = pj.verify_prediction("2026-12-10", now=datetime(2026, 12, 12, 16, 0))
            self.assertEqual(ver["status"], "verified")

    def test_app_lifespan_refuses_weak_password_and_health_is_minimal(self):
        import asyncio
        from fastapi.testclient import TestClient
        import app as app_mod

        async def _run_lifespan():
            async with app_mod.lifespan(app_mod.app):
                pass

        with patch.dict(os.environ, {"APP_HOST": "0.0.0.0", "APP_AUTH_PASSWORD": "", "APP_AUTH_PASS_SALT": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                asyncio.run(_run_lifespan())

        with (
            patch.object(app_mod, "start_prewarm_threads"),
            patch.object(app_mod, "RefreshScheduler", return_value=MagicMock()),
        ):
            with TestClient(app_mod.app) as client:
                r = client.get("/api/health")
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertIn(body["status"], ("ok", "degraded"))
                self.assertNotIn("version", body)
                self.assertNotIn("http_health", body)
                # 未登录访问 /api/health/detail 返回 401
                self.assertEqual(client.get("/api/health/detail").status_code, 401)

        # 直接以 ASGI Request 模拟客户端发送原始非 ASCII Cookie，中间件必须返回 401 而非 500
        from fastapi import Request

        bad_req = Request({
            "type": "http",
            "method": "GET",
            "path": "/api/health/detail",
            "headers": [(b"cookie", "sid=测试.非ASCII".encode("utf-8"))],
        })

        async def _dummy_next(_r):
            raise AssertionError("should not pass auth gate")

        resp = asyncio.run(app_mod.auth_gate_middleware(bad_req, _dummy_next))
        self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()
