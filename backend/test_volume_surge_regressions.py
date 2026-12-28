"""
v4.10.0 异常放量突击与量价阶段判定引擎回归测试（完全离线、零外网请求）
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime

import numpy as np
import pandas as pd

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from scanner_engine import ScannerEngine
from volume_surge_engine import (
    VolumeSurgeEngine,
    classify_surge_stage,
    compute_volume_ratio_metrics,
    estimate_intraday_volume_progress,
)


def _save_synthetic_panel(path: str, dates, codes, O, H, L, C, V, A, RC=None):
    if RC is None:
        RC = C.copy()
    np.savez_compressed(
        path,
        dates=np.array(dates, dtype="U10"),
        codes=np.array(codes, dtype="U6"),
        open=np.asarray(O, dtype=np.float64),
        high=np.asarray(H, dtype=np.float64),
        low=np.asarray(L, dtype=np.float64),
        close=np.asarray(C, dtype=np.float64),
        volume=np.asarray(V, dtype=np.float64),
        amount=np.asarray(A, dtype=np.float64),
        raw_close=np.asarray(RC, dtype=np.float64),
        meta=np.array("{}"),
    )


class VolumeSurgeRegressionTests(unittest.TestCase):
    def test_intraday_u_curve_progress_and_non_trading(self):
        # 周末非交易日 -> 1.0
        sat = estimate_intraday_volume_progress(datetime(2026, 12, 5, 10, 0))
        self.assertFalse(sat["is_intraday"])
        self.assertEqual(sat["progress"], 1.0)

        # 开盘前5分钟保护钳位 0.06 + early_warning
        open_early = estimate_intraday_volume_progress(datetime(2026, 12, 4, 9, 31))
        self.assertTrue(open_early["is_intraday"])
        self.assertTrue(open_early["early_warning"])
        self.assertGreaterEqual(open_early["progress"], 0.06)

        # 10:00 (开盘30分钟) -> 0.24
        am10 = estimate_intraday_volume_progress(datetime(2026, 12, 4, 10, 0))
        self.assertTrue(am10["is_intraday"])
        self.assertFalse(am10["early_warning"])
        self.assertAlmostEqual(am10["progress"], 0.24, places=3)

        # 11:30 -> 0.58; 午休 12:15 -> 仍为 0.58
        noon = estimate_intraday_volume_progress(datetime(2026, 12, 4, 11, 30))
        lunch = estimate_intraday_volume_progress(datetime(2026, 12, 4, 12, 15))
        self.assertAlmostEqual(noon["progress"], 0.58, places=3)
        self.assertAlmostEqual(lunch["progress"], 0.58, places=3)

        # 收盘后 15:05 -> 1.0
        after = estimate_intraday_volume_progress(datetime(2026, 12, 4, 15, 5))
        self.assertFalse(after["is_intraday"])
        self.assertEqual(after["progress"], 1.0)

    def test_volume_ratio_metrics_no_overlap_and_zero_suspension_guard(self):
        # 构造 70 天数据：前 67 天成交量均为 100，近 3 天（idx 67,68,69）均为 300
        vols = np.full(70, 100.0)
        vols[67:] = 300.0
        # 仅在近期第 67 天做3日均量对比 ma5/ma20/ma60/max20/prev_1d：因为基准严格前移 3 天，全部应精确等于 3.0！
        for base in ("prev_1d", "ma5", "ma10", "ma20", "ma60", "max20"):
            m = compute_volume_ratio_metrics(vols, 69, recent_days=3, baseline=base)
            self.assertIsNotNone(m, f"baseline={base} returned None")
            self.assertAlmostEqual(m["surge_ratio"], 3.0, places=4, msg=f"baseline={base} overlapped!")

        # 停牌前日 0 成交防护：prev_1d 必须返回 None 而不是除零爆表
        vols_susp = np.full(30, 100.0)
        vols_susp[28] = 0.0
        vols_susp[29] = 500.0
        self.assertIsNone(compute_volume_ratio_metrics(vols_susp, 29, recent_days=1, baseline="prev_1d"))

    def test_stage_classification_early_mid_late_and_divergence(self):
        n = 70
        o = np.full(n, 10.0)
        h = np.full(n, 10.2)
        l = np.full(n, 9.8)
        c = np.full(n, 10.0)
        v = np.full(n, 1000.0)

        # Case 1: 起涨点 (低位沉寂后第1天放量收饱满阳线)
        c1, o1, h1, l1, v1 = c.copy(), o.copy(), h.copy(), l.copy(), v.copy()
        l1[:50] = 9.0
        h1[:50] = 15.0  # 60日区间 [9, 15]，当前 10.5 处于低位 25%
        o1[-1], c1[-1], h1[-1], l1[-1], v1[-1] = 10.0, 10.6, 10.65, 9.95, 3000.0
        st_early = classify_surge_stage("600001", o1, h1, l1, c1, v1, n - 1, 2.0, 1, 3.0, 3000.0, 6.0, 10.0, 10.0)
        self.assertEqual(st_early["stage"], "early")

        # Case 2: 中期接力 (连续4天放量推升，累计涨幅约14%，位置中游)
        c2, o2, h2, l2, v2 = c.copy(), o.copy(), h.copy(), l.copy(), v.copy()
        l2[:50] = 8.0
        h2[:50] = 14.0
        for idx, px in zip(range(n - 4, n), [10.4, 10.8, 11.1, 11.5]):
            o2[idx] = px - 0.25
            c2[idx] = px
            h2[idx] = px + 0.05
            l2[idx] = px - 0.3
            v2[idx] = 2500.0
        st_mid = classify_surge_stage("600001", o2, h2, l2, c2, v2, n - 1, 2.0, 3, 2.5, 2500.0, 3.6, 10.4, 10.6)
        self.assertEqual(st_mid["stage"], "mid")

        # Case 3a: 后期警戒 (连续8天放量)
        c3, o3, h3, l3, v3 = c.copy(), o.copy(), h.copy(), l.copy(), v.copy()
        for k in range(n - 8, n):
            o3[k] = 10.0 + (k - (n - 8)) * 0.3
            c3[k] = o3[k] + 0.25
            h3[k] = c3[k] + 0.05
            l3[k] = o3[k] - 0.05
            v3[k] = 2600.0
        st_late_streak = classify_surge_stage("600001", o3, h3, l3, c3, v3, n - 1, 2.0, 1, 2.6, 2600.0, 2.2, 10.8, 11.2)
        self.assertEqual(st_late_streak["stage"], "late")

        # Case 3b: 高位放量滞涨/派发 -> late
        c4, o4, h4, l4, v4 = c.copy(), o.copy(), h.copy(), l.copy(), v.copy()
        l4[:60] = 8.0
        c4[-1], o4[-1], h4[-1], l4[-1], v4[-1] = 14.0, 14.5, 14.6, 13.9, 4000.0
        st_late_dump = classify_surge_stage("600001", o4, h4, l4, c4, v4, n - 1, 2.0, 1, 4.0, 4000.0, -3.5, 11.0, 11.5)
        self.assertEqual(st_late_dump["stage"], "late")

        # Case 4: 低位放量下跌 -> divergence
        c5, o5, h5, l5, v5 = c.copy(), o.copy(), h.copy(), l.copy(), v.copy()
        l5[:50] = 9.0
        h5[:50] = 18.0
        o5[-1], c5[-1], h5[-1], l5[-1], v5[-1] = 10.1, 9.6, 10.2, 9.5, 3200.0
        st_div = classify_surge_stage("600001", o5, h5, l5, c5, v5, n - 1, 2.0, 1, 3.2, 3200.0, -4.0, 10.0, 10.0)
        self.assertEqual(st_div["stage"], "divergence")

    def test_scan_replay_hfq_scale_and_backtest_pit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            panel_path = os.path.join(tmpdir, "panel.npz")
            t_len = 180
            dates = pd.bdate_range("2026-03-01", periods=t_len).strftime("%Y-%m-%d").tolist()
            codes = ["600001", "600002", "300001"]  # 600001=后复权比例2.0且回放日放量; 600002=平稳对照组; 300001=放量下跌
            O = np.full((t_len, 3), 20.0)
            H = np.full((t_len, 3), 20.4)
            L = np.full((t_len, 3), 19.6)
            C = np.full((t_len, 3), 20.0)
            RC = np.full((t_len, 3), 10.0)  # hfq_k = 2.0
            V = np.full((t_len, 3), 10_000_000.0)
            A = np.full((t_len, 3), 100_000_000.0)  # 1亿

            # 每6个交易日注入1次独立的放量进攻样本 (前5日均量恒为10M -> 3.0x), 共16笔 >= 10
            for idx in range(70, 166, 6):
                O[idx, 0], C[idx, 0], H[idx, 0], L[idx, 0] = 20.0, 21.0, 21.1, 19.9
                RC[idx, 0] = 10.5
                V[idx, 0] = 30_000_000.0
                A[idx, 0] = 400_000_000.0  # 4亿
                for fwd in range(1, 5):
                    O[idx + fwd, 0] = 21.1 + fwd * 0.1
                    C[idx + fwd, 0] = 21.2 + fwd * 0.1
                    H[idx + fwd, 0] = 21.4 + fwd * 0.1
                    L[idx + fwd, 0] = 21.0 + fwd * 0.1

            # 最后一个历史日也给 600001 放量 3.5x
            O[-1, 0], C[-1, 0], H[-1, 0], L[-1, 0] = 20.0, 21.2, 21.3, 19.9
            RC[-1, 0] = 10.6
            V[-1, 0] = 35_000_000.0
            A[-1, 0] = 500_000_000.0

            # 300001 在倒数第3天放量下跌(检验 bullish_surge 过滤 & all_anomaly 保留)
            O[-1, 2], C[-1, 2], H[-1, 2], L[-1, 2] = 20.4, 19.2, 20.5, 19.1
            RC[-1, 2] = 9.6
            V[-1, 2] = 32_000_000.0
            A[-1, 2] = 450_000_000.0

            _save_synthetic_panel(panel_path, dates, codes, O, H, L, C, V, A, RC)

            quote_calls = []

            def _mock_quotes(req_codes):
                quote_calls.append(list(req_codes))
                return {
                    "600001": {
                        "code": "600001", "name": "测试银行", "price": 10.8, "prev_close": 10.6,
                        "open": 10.6, "high": 10.9, "low": 10.55,
                        "volume": 40_000_000.0, "amount": 550_000_000.0, "turnover": 3.5,
                        "change_pct": 1.89, "date": dates[-1],  # 与面板最后一天同日 -> 覆盖不重复
                    }
                }

            eng = VolumeSurgeEngine(panel_path=panel_path, quote_fetcher=_mock_quotes)

            # 1. 历史回放日严格零前视截断且不触发实时快照请求
            replay_date = dates[70]
            replay_res = eng.scan(multiplier=2.0, recent_days=1, baseline="ma5", min_amount_yi=3.0, target_date=replay_date)
            self.assertEqual(quote_calls, [])
            self.assertTrue(replay_res["available"])
            self.assertTrue(replay_res["is_replay"])
            self.assertEqual(replay_res["asof_date"], replay_date)
            self.assertFalse(replay_res["is_projected"])
            self.assertEqual(len(replay_res["items"]), 1)
            item0 = replay_res["items"][0]
            self.assertEqual(item0["code"], "600001")
            # 真实价格还原: RC=10.5 而非后复权 21.0
            self.assertAlmostEqual(item0["price"], 10.5, places=2)
            self.assertLess(item0["defense_price"], 12.0)
            self.assertEqual(len(item0["vol_bars_10d"]), 10)

            # 2. 实时快照同日覆盖 + hfq_k 对齐 & all_anomaly 包含放量下跌标的
            live_res = eng.scan(
                multiplier=2.0, recent_days=1, baseline="ma5", mode="all_anomaly",
                min_amount_yi=3.0, use_projected=False, now_dt=datetime(2026, 12, 4, 15, 30)
            )
            self.assertEqual(len(quote_calls), 1)
            self.assertTrue(live_res["available"])
            self.assertAlmostEqual(live_res["items"][0]["price"], 10.8, places=2)

            # 2.5 过期实时快照 (q_date < last_panel_date) 不得覆盖面板新日期价量，且 asof_date 不倒退
            def _stale_quotes(req_codes):
                return {
                    "600001": {
                        "code": "600001",
                        "name": "测试龙头",
                        "price": 88.88,
                        "prev_close": 80.0,
                        "open": 81.0,
                        "high": 89.0,
                        "low": 80.5,
                        "volume": 900_000.0,
                        "amount": 9.9e8,
                        "turnover": 9.9,
                        "change_pct": 11.1,
                        "date": dates[-3],
                    }
                }

            eng_stale = VolumeSurgeEngine(panel_path=panel_path, quote_fetcher=_stale_quotes)
            stale_res = eng_stale.scan(
                multiplier=2.0, recent_days=1, baseline="ma5", mode="all_anomaly",
                min_amount_yi=3.0, use_projected=False, now_dt=datetime(2026, 12, 4, 15, 30)
            )
            self.assertEqual(stale_res["asof_date"], dates[-1])
            for it in stale_res["items"]:
                if it["code"] == "600001":
                    self.assertNotAlmostEqual(it["price"], 88.88, places=2)

            # 3. 参数化 Point-in-Time 历史回测
            bt = eng.run_backtest(multiplier=2.0, recent_days=1, baseline="ma5", mode="bullish_surge", min_amount_yi=3.0)
            self.assertEqual(bt["status"], "sufficient_data")
            self.assertGreaterEqual(bt["overall"]["sample_count"], 10)
            self.assertIn("early", bt["by_stage"])
            self.assertIn("low_pos", bt["by_position"])

            # 严苛门槛样本不足 -> insufficient_data
            bt_insuff = eng.run_backtest(multiplier=15.0, min_amount_yi=50.0)
            self.assertEqual(bt_insuff["status"], "insufficient_data")

    def test_scanner_engine_volume_surge_strategy(self):
        base_res = {
            "price": 12.0,
            "change_pct": 4.5,
            "prediction": {"signal_type": "HOLD", "trade_plan": {"rr_ratio": 1.5}, "weekly_trend_text": "震荡"},
            "chips": {"profit_ratio": 40, "concentration_90": 20, "poc": 11.8},
            "divergences": {},
            "clustered_levels": {},
            "volume_features": {"vol_ratio": 2.4},
            "daily_snapshot": {"open": 11.5, "close": 12.0, "high": 12.05, "low": 11.4, "prev_close": 11.48, "kdj_j": 65},
            "kline_chart_data": [],
        }
        matched = ScannerEngine.match_strategies(base_res)
        self.assertIn("VOLUME_SURGE", matched)
        self.assertNotIn("SUPPORT_PULLBACK", matched)

        # 长上影避雷针 (close_pos < 0.45) 不应命中 VOLUME_SURGE
        tombstone = dict(base_res)
        tombstone["daily_snapshot"] = {"open": 11.5, "close": 11.6, "high": 12.8, "low": 11.4, "prev_close": 11.48, "kdj_j": 65}
        self.assertNotIn("VOLUME_SURGE", ScannerEngine.match_strategies(tombstone))


if __name__ == "__main__":
    unittest.main()

