"""
共振攻击图谱选股引擎离线回归测试 (v4.3.0)
覆盖:
1. 1-1 破冰首阳正例与反例 (长上影骗线、缩量假阳、前期爆涨透支拒收)
2. 2-2 双阳接力正例与反例 (重心下移/第2天弱阴拒收)
3. 强阳反包 (REVERSAL) 与平台突破 (BREAKOUT)
4. BBI / SKDJ / DMI / OBV / MFI / MACD 五维指标共振打分
5. 中大盘市值/成交额过滤门槛、涨停情绪锚标记、分歧低吸区与防守位、三层图谱节点连线
6. 历史交易日点时间严格截断 (绝不泄漏未来数据)、PIT 样本不足安全降级及 FastAPI jsonable_encoder 序列化
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import atlas_picker_engine as ape


def _make_df(bars: list[tuple[float, float, float, float, float]]) -> pd.DataFrame:
    """bars: [(open, high, low, close, volume), ...]"""
    start = datetime(2026, 10, 1)
    rows = []
    for idx, (o, h, l, c, v) in enumerate(bars):
        d = (start + timedelta(days=idx)).strftime("%Y-%m-%d")
        rows.append({"date": d, "open": o, "high": h, "low": l, "close": c, "volume": v, "amount": c * v})
    return pd.DataFrame(rows)


def _pullback_base(n: int = 28) -> list[tuple[float, float, float, float, float]]:
    """构造 28 根先温和回调再企稳的基础 K 线"""
    bars = []
    p = 22.0
    for k in range(n):
        if k < 18:
            c = p - 0.12 if k % 2 == 0 else p + 0.04
        else:
            c = p + 0.03
        o = p
        h = max(o, c) + 0.15
        l = min(o, c) - 0.15
        bars.append((round(o, 2), round(h, 2), round(l, 2), round(c, 2), 1_000_000.0))
        p = c
    return bars


class TestAttackPatterns(unittest.TestCase):
    def test_pattern_1_1_positive_and_rejects(self):
        base = _pullback_base(28)
        last_c = base[-1][3]
        o_t = round(last_c * 1.002, 2)
        c_t = round(last_c * 1.052, 2)
        h_t = round(c_t * 1.005, 2)
        l_t = round(o_t * 0.996, 2)
        df_ok = _make_df(base + [(o_t, h_t, l_t, c_t, 2_200_000.0)])
        res = ape.detect_attack_patterns(df_ok, code="600036")
        self.assertIn("1-1", res["matched_patterns"])
        self.assertEqual(res["primary_pattern"], "1-1")
        self.assertEqual(res["highlight_bars"], 1)
        self.assertLess(res["dip_zone"][0], c_t)
        self.assertLessEqual(res["defense_price"], l_t + 0.01)

        # 反例1: 长上影骗线
        h_bad = round(last_c * 1.09, 2)
        c_bad = round(last_c * 1.032, 2)
        df_shadow = _make_df(base + [(o_t, h_bad, l_t, c_bad, 2_200_000.0)])
        self.assertNotIn("1-1", ape.detect_attack_patterns(df_shadow, code="600036")["matched_patterns"])

        # 反例2: 无量假阳
        df_lowvol = _make_df(base + [(o_t, h_t, l_t, c_t, 700_000.0)])
        self.assertNotIn("1-1", ape.detect_attack_patterns(df_lowvol, code="600036")["matched_patterns"])

        # 反例3: 前期连续爆涨透支
        hot_base = list(base)
        for k in range(-5, 0):
            prev_c = hot_base[k - 1][3]
            nc = round(prev_c * 1.028, 2)
            hot_base[k] = (prev_c, nc + 0.1, prev_c - 0.05, nc, 1_500_000.0)
        lc2 = hot_base[-1][3]
        df_hot = _make_df(hot_base + [(lc2, round(lc2 * 1.052, 2), lc2 * 0.99, round(lc2 * 1.048, 2), 3_000_000.0)])
        self.assertNotIn("1-1", ape.detect_attack_patterns(df_hot, code="600036")["matched_patterns"])

    def test_pattern_2_2_positive_and_reject(self):
        base = _pullback_base(28)
        c0 = base[-1][3]
        o1, c1 = round(c0 * 1.002, 2), round(c0 * 1.032, 2)
        h1, l1 = round(c1 * 1.005, 2), round(o1 * 0.996, 2)
        o2, c2 = round(c1 * 0.998, 2), round(c1 * 1.040, 2)
        h2, l2 = round(c2 * 1.004, 2), round(o2 * 0.995, 2)
        df_22 = _make_df(base + [(o1, h1, l1, c1, 1_800_000.0), (o2, h2, l2, c2, 2_100_000.0)])
        res = ape.detect_attack_patterns(df_22, code="601138")
        self.assertIn("2-2", res["matched_patterns"])
        self.assertEqual(res["primary_pattern"], "2-2")
        self.assertEqual(res["highlight_bars"], 2)

        df_fail = _make_df(base + [(o1, h1, l1, c1, 1_800_000.0), (c1, round(c1 * 1.01, 2), round(l1 * 0.96, 2), round(c1 * 0.99, 2), 1_500_000.0)])
        self.assertNotIn("2-2", ape.detect_attack_patterns(df_fail, code="601138")["matched_patterns"])

    def test_reversal_and_breakout(self):
        bars = [(10.0, 10.3, 9.8, 10.0, 1_000_000.0) for _ in range(28)]
        bars[-1] = (10.25, 10.28, 9.92, 9.95, 950_000.0)
        bars.append((9.98, 10.60, 9.95, 10.55, 2_300_000.0))
        df = _make_df(bars)
        res = ape.detect_attack_patterns(df, code="002475")
        self.assertIn("REVERSAL", res["matched_patterns"])
        self.assertIn("BREAKOUT", res["matched_patterns"])


class TestConfluenceScoringAndHistory(unittest.TestCase):
    def test_indicator_confluence_and_candidate_scoring(self):
        base = _pullback_base(35)
        last_c = base[-1][3]
        df = _make_df(base + [(last_c, round(last_c * 1.058, 2), last_c * 0.995, round(last_c * 1.055, 2), 2_600_000.0)])
        ind_conf = ape.evaluate_indicator_confluence(df)
        self.assertEqual(len(ind_conf["items"]), 6)
        self.assertGreater(ind_conf["hit_count"], 2)
        self.assertGreater(ind_conf["indicator_score"], 10.0)

        mkt_ctx = {"window_code": "rebound_day1", "window_label": "🟢 回调反弹第 1 天 · 破冰先手窗"}
        cand = ape.score_atlas_candidate(
            {"code": "300750", "name": "宁德时代", "board_name": "新能源", "board_rank": 0, "float_yi": 950.0, "amount_yi": 45.0},
            df,
            mkt_ctx,
            timing={"sync_code": "lead", "sync_label": "🚀 领涨先手(早10分)", "launch_time": "09:42"},
        )
        self.assertIsNotNone(cand)
        self.assertGreaterEqual(cand["score"], 65.0)
        self.assertEqual(cand["buy_tone"], "buyable")
        self.assertEqual(len(cand["mini_kline"]), 12)

        graph = ape.build_atlas_graph(mkt_ctx, [{"name": "新能源", "pct": 3.2, "net_yi": 18.0}], [cand])
        self.assertEqual(len(graph["nodes"]), 3)
        self.assertEqual(len(graph["links"]), 2)

    def test_limit_up_marked_not_buyable(self):
        base = _pullback_base(30)
        c0 = base[-1][3]
        c_lu = round(c0 * 1.10, 2)
        df = _make_df(base + [(round(c0 * 1.02, 2), c_lu, c0, c_lu, 2_800_000.0)])
        cand = ape.score_atlas_candidate(
            {"code": "600030", "name": "中信证券", "board_name": "券商", "board_rank": 0, "float_yi": 2500.0, "amount_yi": 60.0},
            df,
            {"window_code": "rebound_day1"},
        )
        self.assertTrue(cand["is_limit_up"])
        self.assertEqual(cand["buy_tone"], "limit")

    def test_history_truncation_prevents_future_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            npz_path = os.path.join(tmp, "panel.npz")
            dates = np.array([(datetime(2026, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(45)])
            codes = np.array(["600519", "600036"])
            T, N = len(dates), len(codes)
            O = np.full((T, N), 20.0)
            H = np.full((T, N), 20.4)
            L = np.full((T, N), 19.7)
            C = np.full((T, N), 20.0)
            V = np.full((T, N), 1e7)
            A = np.full((T, N), 1.2e9)
            t_target = 35
            C[t_target, 0] = 20.30
            H[t_target, 0] = 20.35
            O[t_target + 1, 0] = 20.30
            C[t_target + 1, 0] = 22.10
            H[t_target + 1, 0] = 22.20
            V[t_target + 1, 0] = 3e7

            np.savez(npz_path, dates=dates, codes=codes, open=O, high=H, low=L, close=C, volume=V, amount=A)
            eng = ape.AtlasPickerEngine(panel_path=npz_path)
            res = eng.build(target_date=str(dates[t_target]), min_float_yi=0, min_amount_yi=5.0, pattern="ALL")
            self.assertEqual(res["mode"], "history")
            self.assertEqual(res["target_date"], str(dates[t_target]))
            for c in res["candidates"]:
                self.assertEqual(c["mini_kline"][-1]["date"], str(dates[t_target]))
                self.assertLess(c["pct"], 3.0)

            bt = ape.compute_atlas_pit_backtest(npz_path, min_samples=5)
            self.assertEqual(bt["strategies"][0]["status"], "insufficient_data")

            from fastapi.encoders import jsonable_encoder
            encoded = jsonable_encoder(res)
            self.assertEqual(encoded["mode"], "history")


if __name__ == "__main__":
    unittest.main()

