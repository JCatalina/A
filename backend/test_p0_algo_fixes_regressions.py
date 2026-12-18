"""P0 算法缺陷修复防复发回归测试"""
import math
import os
import sys
import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from atlas_picker_engine import _summarize_dual_arm
from factor_engine import FACTOR_NAMES, FactorEngine, Panel, walk_forward_evaluate
from indicator_engine import IndicatorEngine
from intraday_t_engine import compute_intraday_t_signals
from prediction_engine import PredictionEngine
from smart_money_engine import evaluate_smart_money_state


class TestP0AlgorithmFixes(unittest.TestCase):
    def test_p0_rsi_flat_price_returns_neutral_50(self):
        """连续平盘/停牌价格序列(gain==0且loss==0)必须返回中性 RSI=50.0，与前端一致，而非 0.0。"""
        n = 40
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
        df = pd.DataFrame({
            "date": dates,
            "open": [10.0] * n,
            "close": [10.0] * n,
            "high": [10.0] * n,
            "low": [10.0] * n,
            "volume": [1000.0] * n,
            "change_pct": [0.0] * n,
        })
        res = IndicatorEngine.calculate_all_indicators(df)
        out = res["df"]
        for span in (6, 12, 24):
            val = float(out[f"rsi_{span}"].iloc[-1])
            self.assertAlmostEqual(val, 50.0, places=4, msg=f"rsi_{span} on flat prices should be 50.0")

    def test_p0_chip_distribution_mass_conservation_on_limit_days(self):
        """涨跌停日降权应同步作用于衰减与注入，保证总质量守恒，不令后续正常日相对权重被人为放大。"""
        n = 30
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
        # 前20天在 10 元稳定换手建立筹码基底，第21-25天在 11 元一字涨停高换手，最后5天在 12 元正常换手
        rows = []
        for i in range(n):
            if i < 20:
                p, lim = 10.0, False
            elif i < 25:
                p, lim = 11.0, True
            else:
                p, lim = 12.0, False
            rows.append({
                "date": dates[i],
                "open": p, "close": p, "high": p + 0.05, "low": p - 0.05,
                "volume": 10000.0,
                "turnover": 20.0,
                "is_limit_up": lim,
                "is_limit_down": False,
            })
        df = pd.DataFrame(rows)
        df.attrs["turnover_provenance"] = {"status": "reliable", "basis": "historical"}
        chips = IndicatorEngine.calculate_chip_distribution(df, bins=50)
        self.assertTrue(chips["turnover_used"])
        # 按守恒模型：涨停日 eff_t = 0.06，衰减与注入平衡，10元旧筹码残留占比应显著高于旧非守恒衰减模型
        # 验证总概率和为 100% 且 10元附近筹码不被过度稀释
        total_pct = sum(b["ratio"] for b in chips["bins"])
        self.assertAlmostEqual(total_pct, 100.0, delta=1.5)
        low_zone_pct = sum(b["ratio"] for b in chips["bins"] if b["price"] < 10.5)
        self.assertGreater(low_zone_pct, 18.0)

    def test_p0_lhb_same_sign_overlap_keeps_incremental_net(self):
        """龙虎榜同向重叠：单日+5000万与3日累计+8000万合计应为+8000万；若3日累计<=单日(+4000万)则剔除重叠保+5000万。"""
        dates = [(date(2026, 6, 1) + timedelta(days=i)).isoformat() for i in range(15)]
        flows = [{"date": d, "main_net_wan": 100.0, "super_net_wan": 50.0, "retail_net_wan": -50.0, "total_amt_wan": 50000.0} for d in dates]
        kl = [{"date": d, "open": 10.0, "close": 10.1, "high": 10.2, "low": 9.9, "volume": 10000.0} for d in dates]

        lhb_inc = [
            {"date": dates[-3], "net_buy_wan": 5000.0, "buy_times": 2, "sell_times": 0, "reason": "日涨幅偏离值达到7%"},
            {"date": dates[-1], "net_buy_wan": 8000.0, "buy_times": 3, "sell_times": 0, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
        ]
        res_inc = evaluate_smart_money_state("000001", flows, kline_rows=kl, lhb_rows=lhb_inc)
        self.assertAlmostEqual(res_inc["metrics"]["lhb_org_net_30d_wan"], 8000.0, places=1)

        lhb_covered = [
            {"date": dates[-3], "net_buy_wan": 5000.0, "buy_times": 2, "sell_times": 0, "reason": "日涨幅偏离值达到7%"},
            {"date": dates[-1], "net_buy_wan": 4000.0, "buy_times": 2, "sell_times": 0, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
        ]
        res_cov = evaluate_smart_money_state("000001", flows, kline_rows=kl, lhb_rows=lhb_covered)
        self.assertAlmostEqual(res_cov["metrics"]["lhb_org_net_30d_wan"], 5000.0, places=1)

    def test_p0_intraday_t_bse_30cm_thresholds_wider_than_10cm(self):
        """北交所 30cm (92/8/4开头) 应使用独立宽乖离阈值，而非退化为 10cm 主板阈值。"""
        bars = [
            {"time": f"09:{30 + i:02d}", "price": 10.0, "vwap": 10.0, "vol": 100.0, "pct": 0.0}
            for i in range(15)
        ]
        res_10 = compute_intraday_t_signals(bars, [], prev_close=10.0, code="600519", name="主板")
        res_20 = compute_intraday_t_signals(bars, [], prev_close=10.0, code="300750", name="创业板")
        res_30 = compute_intraday_t_signals(bars, [], prev_close=10.0, code="920001", name="北交所")
        self.assertGreater(res_30["environment"]["bias_thr_pct"], res_20["environment"]["bias_thr_pct"])
        self.assertGreater(res_20["environment"]["bias_thr_pct"], res_10["environment"]["bias_thr_pct"])

    def test_p0_atlas_summarize_dual_arm_excludes_censored_nan_stops(self):
        """图谱回测中连续跌停截尾的 NaN 止损记录应被排除在 stopped_ret_5d_median 之外并计入 censored_stop_count。"""
        recs = [
            (0.01, 0.02, 0.03, -0.01, False, 0.02),
            (0.01, -0.04, -0.05, -0.06, True, -0.05),
            (-0.02, -0.10, -0.15, -0.10, True, float("nan")),
        ]
        summary = _summarize_dual_arm(recs, min_samples=3)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["censored_stop_count"], 1)
        self.assertAlmostEqual(summary["stopped_ret_5d_median"], -1.5, places=1)

    def test_p0_prediction_backtest_pending_stop_exits_at_open_not_close(self):
        """个股相似形态路径止损在跌停打开次日应按开盘价 opens[idx] 结算，而非收盘价 closes[idx]。"""
        n = 120
        dates = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
        # 构造稳定上涨趋势，在 i=50 满足近 MA20 + 多头趋势，i+1 一字跌停破止损，i+2 低开大涨收盘
        closes = np.linspace(10.0, 12.0, n)
        opens = closes.copy()
        highs = closes * 1.01
        lows = closes * 0.99
        is_ld = np.zeros(n, dtype=bool)

        # 触发点 i=50 附近
        for idx in (30, 40, 50, 60, 70, 80):
            # idx+1: 一字跌停 (high == low, is_limit_down=True) 且击穿 3*ATR 止损
            drop_px = closes[idx] * 0.85
            opens[idx + 1] = highs[idx + 1] = lows[idx + 1] = closes[idx + 1] = drop_px
            is_ld[idx + 1] = True
            # idx+2: 跌停打开，低开在 drop_px * 0.95，但尾盘拉高到 closes[idx] * 1.15
            opens[idx + 2] = drop_px * 0.95
            lows[idx + 2] = drop_px * 0.94
            highs[idx + 2] = closes[idx] * 1.16
            closes[idx + 2] = closes[idx] * 1.15

        df = pd.DataFrame({
            "date": dates,
            "open": opens, "high": highs, "low": lows, "close": closes,
            "volume": np.full(n, 10000.0),
            "ma_20": pd.Series(closes).rolling(20).mean().values,
            "ma_60": pd.Series(closes).rolling(60).mean().values,
            "kdj_j": np.full(n, 30.0),
            "atr": np.full(n, 0.2),
            "is_limit_down": is_ld,
        })
        # 只需要验证 _backtest_similar_patterns 对此类跌停次日低开高走不会产出虚高正收益
        # 调整足够样本以满足 sample_count >= 5
        for idx in (35, 45, 55, 65):
            df.loc[idx, "close"] = df.loc[idx, "ma_20"]
        res = PredictionEngine._backtest_similar_patterns(df, is_near_support=False, is_oversold=True, is_uptrend=False)
        self.assertEqual(res["status"], "sufficient_data")
        # 至少有一半以上样本遭遇跌停并在次日低开离场 -> 10日均收益应为负（若错用收盘价 1.15 会变成正收益）
        self.assertLess(res["avg_gain_pct"], 0.0)

    def test_p0_factor_engine_renormalizes_when_long_window_factors_missing(self):
        """上市 150 根（满足 eligibility>120 但缺 200/252 根长窗因子）的股票应通过有效权重重归一化获得综合分。"""
        rng = np.random.default_rng(7)
        n_dates = 420
        n_codes = 70
        dates = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(n_dates)]
        codes = [f"600{i:03d}" for i in range(n_codes)]
        records = {}
        for idx, c in enumerate(codes):
            # 后 10 只股票仅上市 150 天（缺 high52/turn_abn/mom_12_1，但其余 6 个因子完备）
            start_i = n_dates - 150 if idx >= n_codes - 10 else 0
            px = 10.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, n_dates - start_i)))
            rows = []
            for k, d in enumerate(dates[start_i:]):
                p = float(px[k])
                rows.append({
                    "date": d, "open": p * 0.995, "close": p, "high": p * 1.01, "low": p * 0.99,
                    "volume": float(rng.uniform(1e5, 5e5)), "amount": float(p * 2e5), "raw_close": p,
                })
            records[c] = rows
        panel = Panel.from_records(records)
        eng = FactorEngine.__new__(FactorEngine)
        eng.fetcher = None
        eng.universe_size = len(codes)
        eng.bars = n_dates
        eng.panel = panel
        eng.report = None
        eng._scores = eng._raw_latest = eng._weights = eng._asof = None
        eng._refresh_scores(use_default_pit=False)
        self.assertIsNotNone(eng._scores)
        # 150天次新股应成功获得有限 composite 分数，而非被 NaN 丢弃
        young_code = codes[-1]
        self.assertIn(young_code, eng._scores.index)
        self.assertTrue(math.isfinite(float(eng._scores.loc[young_code, "composite"])))
        sc = eng.score(young_code)
        self.assertTrue(sc["available"])
        self.assertIsNone(sc["factor_percentiles"]["mom_12_1"])
        self.assertIsNotNone(sc["factor_percentiles"]["rev_5d"])


if __name__ == "__main__":
    unittest.main()
