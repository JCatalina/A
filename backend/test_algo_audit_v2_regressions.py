"""
算法正确性审计回归测试 (v2)

覆盖 6 项算法/回测方法论修复：
1. atlas_picker_engine: _find_dip_sim 消除日内破防守幸存者偏差 + T+1 当日破防守次日立即止损 + strategies 可执行次日开盘/同日配对超额
2. eval_engine: exc_h 基准与个股开盘入场时点对齐 + Rank-IC Newey-West HAC t 检验修正重叠窗口自相关
3. factor_engine: 后复权口径下 turn_abn 与 vwap60_prem 在 10送10 拆股前后的严格不变性
4. resonance_engine: 平盘 K 线 (high==low, delta==0) 下 RSI(14) 与 KDJ_J 归中性 50.0
5. ice_engine: 历史回放禁用未来校准元数据泄漏 + 统一北京时间 now_cn()
6. probability_calibration: reliability_table 末桶右闭区间包含 p == 1.0
"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class TestAtlasDipSurvivorshipFix(unittest.TestCase):
    def test_intraday_dip_fill_followed_by_defense_breach_is_not_dropped(self):
        """开盘>=防守线且盘中触及低吸区，即使当日收盘跌破防守线也必须计入成交并在 T+1 止损，不能静默丢弃。"""
        from atlas_picker_engine import compute_atlas_pit_backtest

        with tempfile.TemporaryDirectory() as td:
            panel_path = os.path.join(td, "dip_breach.npz")
            T, N = 60, 35
            dates = [f"2026-01-{i+1:02d}" if i < 31 else f"2026-02-{i-30:02d}" for i in range(T)]
            codes = [f"600{i:03d}" for i in range(N)]

            O = np.full((T, N), 20.0, dtype=np.float64)
            H = np.full((T, N), 20.3, dtype=np.float64)
            L = np.full((T, N), 19.7, dtype=np.float64)
            C = np.full((T, N), 20.0, dtype=np.float64)
            V = np.full((T, N), 1e7, dtype=np.float64)
            A = np.full((T, N), 8e8, dtype=np.float64)

            t_sig = 30
            for j in range(10):
                C[:t_sig, j] = np.linspace(19.0, 19.6, t_sig)
                O[:t_sig, j] = C[:t_sig, j] - 0.05
                H[:t_sig, j] = C[:t_sig, j] + 0.15
                L[:t_sig, j] = C[:t_sig, j] - 0.15
                V[:t_sig, j] = 8e6
                # 起爆日 t_sig: 开 19.65, 低 19.60, 高 21.05, 收 21.00 (+7.1%), 放量 2.5 倍
                O[t_sig, j] = 19.65
                L[t_sig, j] = 19.60
                H[t_sig, j] = 21.05
                C[t_sig, j] = 21.00
                V[t_sig, j] = 2.0e7
                A[t_sig, j] = 1.5e9
                # 次日 t_sig+1: 开盘 20.60 (>= def_px ~19.40), 盘中回踩低吸区 dip_high (~20.32) 成交后
                # 暴跌击穿防守线 (low=18.80, close=18.90 < def_px)
                O[t_sig + 1, j] = 20.60
                H[t_sig + 1, j] = 20.65
                L[t_sig + 1, j] = 18.80
                C[t_sig + 1, j] = 18.90
                V[t_sig + 1, j] = 1.8e7
                # t_sig+2 (T+1 可卖出日): 反弹到 19.80 (高于防守线)，验证因前日收盘已破防守，次日仍触发 pending_stop 止损
                O[t_sig + 2, j] = 19.00
                H[t_sig + 2, j] = 19.90
                L[t_sig + 2, j] = 18.95
                C[t_sig + 2, j] = 19.80
                V[t_sig + 2, j] = 1.2e7
                O[t_sig + 3:, j] = 19.80
                H[t_sig + 3:, j] = 20.00
                L[t_sig + 3:, j] = 19.60
                C[t_sig + 3:, j] = 19.80

            np.savez(panel_path, dates=np.array(dates), codes=np.array(codes),
                     open=O, high=H, low=L, close=C, volume=V, amount=A)
            rep = compute_atlas_pit_backtest(panel_path=panel_path, min_samples=1)
            self.assertTrue(rep["available"])
            dip_arms = rep["dual_comparison"]["all"]
            total_dip_n = sum(arm["dip_3d_entry"]["n"] for arm in dip_arms.values())
            self.assertGreaterEqual(total_dip_n, 10, "日内触及低吸区后破防守的真实成交不应被静默丢弃")
            for arm in dip_arms.values():
                if arm["dip_3d_entry"]["status"] == "ok":
                    self.assertEqual(arm["dip_3d_entry"]["stop_trigger_rate_pct"], 100.0)


class TestEvalEngineAlignmentAndHAC(unittest.TestCase):
    def test_newey_west_t_penalizes_positive_autocorrelation(self):
        """强正自相关重叠序列上，Newey-West HAC t 值应显著小于天真 i.i.d. t 值。"""
        import math
        from eval_engine import _newey_west_t

        rng = np.random.default_rng(7)
        eps = rng.normal(0.0, 0.1, size=200)
        x = pd.Series(eps).rolling(10).mean().dropna().to_numpy() + 0.02
        iid_t = float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))
        nw_t = _newey_west_t(x, lag=10)
        self.assertIsNotNone(nw_t)
        self.assertLess(abs(nw_t), abs(iid_t) * 0.65)
        nw_t0 = _newey_west_t(x, lag=0)
        self.assertIsNotNone(nw_t0)
        self.assertGreater(abs(nw_t0), abs(nw_t))

    def test_compute_metrics_reports_hac_t_stat_and_lag(self):
        """EvalEngine.compute_metrics 在 step=3 时使用 nw_lag=3 并同时返回 t_stat_iid。"""
        from eval_engine import EvalEngine

        rows = []
        rng = np.random.default_rng(12)
        for day_i in range(25):
            dt = f"2026-03-{day_i+1:02d}"
            for k in range(10):
                score = 40 + k * 5
                ret10 = 0.2 * k + float(rng.normal(0, 0.5))
                rows.append({
                    "code": f"6000{k:02d}", "date": dt, "fillable": True,
                    "signal_type": "震荡", "composite_score": score, "bullish_prob": score,
                    "trend": score, "chips": score, "momentum": score, "position": score,
                    "s_dist_pct": 1.5, "s1_stars": 3, "r_dist_pct": 5.0, "r1_stars": 3,
                    "kdj_j": 50.0, "vol_ratio": 1.0,
                    "bullish_div": False, "bearish_div": False,
                    "vol_breakout": False, "shrink_pullback": False,
                    "bt_status": "ok", "bt_win10": 55.0 + k, "bt_n": 20,
                    "rr_ratio": 1.5 + 0.1 * k, "stop_loss": 9.5, "weekly_trend": "震荡",
                    "ret_5": ret10 * 0.5, "ret_10": ret10, "ret_20": ret10 * 1.5,
                    "exc_5": ret10 * 0.4, "exc_10": ret10 * 0.8, "exc_20": ret10 * 1.2,
                    "path_ret_10": ret10, "sl_hit_10": False, "path_censored_10": False, "atr_pct": 2.0,
                })
        eng = EvalEngine(fetcher=None, step=3)
        metrics = eng.compute_metrics(pd.DataFrame(rows), pd.DataFrame())
        ic_cs = metrics["rank_ic"]["composite_score"]
        self.assertEqual(ic_cs["t_stat_nw_lag"], 3)
        self.assertIn("t_stat", ic_cs)
        self.assertIn("t_stat_iid", ic_cs)

    def test_exc_h_uses_index_open_when_provided(self):
        """传入 idx_open 时，exc_h 使用 open[e] -> close[e+h] 与个股入场时点完全对齐。"""
        from eval_engine import eval_one_stock

        n = 30
        dates = [f"2026-01-{i+1:02d}" for i in range(n)]
        df = pd.DataFrame({
            "date": dates,
            "open": [10.0] * n,
            "high": [10.5] * n,
            "low": [9.5] * n,
            "close": [10.0] * n,
            "volume": [1e6] * n,
            "amount": [1e7] * n,
        })
        # 股票在 e=2 开盘 10.0 买入，在 e+5=7 收盘 11.0 => gross = +10.0%
        df.loc[7, "close"] = 11.0
        df.attrs["adjustment"] = "qfq"

        # 指数在 e=2 开盘 100.0，当天盘中大涨收盘 105.0，到 e+5=7 收盘 110.0
        # 正确基准收益 (open[2]->close[7]) = +10.0%，故 exc_5 = 0.0%
        idx_close = {d: 100.0 for d in dates}
        idx_close[dates[2]] = 105.0
        idx_close[dates[7]] = 110.0
        idx_open = {d: 100.0 for d in dates}

        def _fake_ind(frame):
            d = frame.copy()
            d["kdj_j"] = 50.0
            d["vol_ratio"] = 1.0
            d["atr"] = 0.2
            return {"df": d, "divergences": {}, "volume_features": {}}

        fake_pred = {
            "signal_type": "震荡", "bullish_score": 50.0, "bullish_probability": 50.0,
            "composite_score": 50.0, "radar_scores": {}, "trade_plan": {"stop_loss": 9.0, "rr_ratio": 2.0},
            "backtest_stats": {},
        }
        with patch("eval_engine.IndicatorEngine.calculate_all_indicators", side_effect=_fake_ind), \
             patch("eval_engine.ClusterEngine.cluster_support_resistance", return_value={}), \
             patch("eval_engine.PredictionEngine.predict_and_plan", return_value=fake_pred):
            recs = eval_one_stock(("600000", df, idx_close, 2, 100, 20, idx_open))

        self.assertEqual(len(recs), 1)
        self.assertAlmostEqual(recs[0]["exc_5"], 0.0, places=2)


class TestFactorEngineSplitInvariance(unittest.TestCase):
    def test_turn_abn_and_vwap60_prem_invariant_to_stock_split(self):
        """10送10 拆股（经济含义完全不变）下，turn_abn 与 vwap60_prem 应保持严格不变。"""
        from factor_engine import Panel, compute_factors

        n = 280
        dates = [f"2025-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(n)]
        hfq_c = np.linspace(20.0, 24.0, n)
        vol_a = np.full(n, 1e6)
        amt = hfq_c * vol_a

        raw_a = hfq_c.copy()
        raw_b = hfq_c.copy()
        vol_b = vol_a.copy()
        raw_b[260:] = raw_b[260:] * 0.5
        vol_b[260:] = vol_b[260:] * 2.0

        def _make_records(c, rc, v):
            return pd.DataFrame({
                "date": dates, "open": c, "high": c * 1.01, "low": c * 0.99,
                "close": c, "raw_close": rc, "volume": v, "amount": amt,
            }).to_dict("records")

        panel = Panel.from_records({"A": _make_records(hfq_c, raw_a, vol_a),
                                    "B": _make_records(hfq_c, raw_b, vol_b)})
        factors = compute_factors(panel)
        for name in ("turn_abn", "vwap60_prem"):
            val_a = float(factors[name]["A"].iloc[-1])
            val_b = float(factors[name]["B"].iloc[-1])
            self.assertTrue(np.isfinite(val_a) and np.isfinite(val_b))
            self.assertAlmostEqual(val_a, val_b, places=6, msg=f"{name} 在拆股前后发生跳变: {val_a} vs {val_b}")


class TestResonanceFlatBarNeutral(unittest.TestCase):
    def test_flat_bars_yield_neutral_rsi14_and_kdj_j(self):
        """连续平盘 K 线下，resonance_engine 的 rsi14 和 kdj_j 应为中性 50.0，而非 0.0。"""
        from resonance_engine import compute_features

        n = 40
        df = pd.DataFrame({
            "date": [f"2026-01-{i+1:02d}" if i < 31 else f"2026-02-{i-30:02d}" for i in range(n)],
            "open": [10.0] * n, "high": [10.0] * n, "low": [10.0] * n, "close": [10.0] * n,
            "volume": [1e5] * n,
        })
        out = compute_features(df)
        self.assertAlmostEqual(float(out["rsi14"].iloc[-1]), 50.0, places=4)
        self.assertAlmostEqual(float(out["kdj_j"].iloc[-1]), 50.0, places=4)


class TestIceEngineReplayGuardAndCalibrationEdge(unittest.TestCase):
    def test_ice_replay_suppresses_future_calibration_metadata(self):
        """历史回放 asof 早于本地校准文件 asof_date 时，不得泄漏未来校准期的 validation/reliability/baseline。"""
        from ice_engine import IceEngine

        ice = IceEngine()
        future_calib = {
            "symbol": "sh000001",
            "asof_date": "2026-06-01",
            "baseline_rebound_hit_10d_pct": 42.5,
            "baseline_mean_fwd10_pct": 1.23,
            "vol_model": {
                "validation": {
                    "status": "validated_oos_skill",
                    "reliability": [{"bucket": "0.20-0.40", "n": 100, "realized_pct": 33.0, "n_eff_overlap_adj": 9}],
                },
                "band_coverage": {"cov68": 0.68},
                "challengers": {"dummy": 1},
            },
        }
        frame = pd.DataFrame([
            {"date": "2026-04-01", "sigma10_pct": 3.5, "ret20": -2.0, "dev_ma20": -1.5,
             "ret60": -3.0, "consec_down": 2, "vol_ratio20": 0.9, "margin5d_pct": -0.5,
             "band_q16": -3.0, "band_q84": 3.2, "band_q05": -5.5, "band_q95": 5.8},
        ])
        with patch.object(ice, "_load_calibration", return_value=future_calib), \
             patch.object(ice, "build_frame", return_value=frame), \
             patch.object(ice, "_load_archive_sentiment", return_value={}):
            res = ice._predict_sync("sh000001", asof_date="2026-04-01")

        self.assertEqual(res["status"], "success")
        self.assertTrue(res["is_replay"])
        self.assertEqual(res["probability_status"], "vol_conditional_replay_pit")
        self.assertEqual(res["validation"]["status"], "suppressed_future_calibration_in_replay")
        self.assertIsNone(res["reliability_hint"])
        self.assertIsNone(res["ci_low_pct"])
        self.assertIsNone(res["ci_high_pct"])
        self.assertIsNone(res["baseline_rebound_pct"])
        self.assertIsNone(res["band_coverage"])

    def test_reliability_table_includes_probability_equal_to_one(self):
        """probability_calibration.reliability_table 末桶应包含 p == 1.0，不丢弃极端边界样本。"""
        from probability_calibration import reliability_table

        rows = reliability_table([0.1, 0.5, 1.0], [0, 1, 1], horizon=10)
        total_n = sum(r["n"] for r in rows)
        self.assertEqual(total_n, 3)


if __name__ == "__main__":
    unittest.main()
