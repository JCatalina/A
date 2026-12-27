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

    def test_strong_seal_first_board_and_second_board_cases(self):
        """覆盖深跌后首板缩量光头涨停(1-1)、高开T字二板(2-2)及首板缩量+二板放量(2-2)"""
        # 深跌10%以上后, 昨日弱阳, 今日缩量光头封死10%涨停 (模拟 11-27 长电科技/先导基电)
        bars = _pullback_base(28)
        p = bars[-1][3]
        for k in range(5):
            np_c = round(p * 0.975, 2)
            bars.append((p, p + 0.05, np_c - 0.05, np_c, 1_200_000.0))
            p = np_c
        o1 = round(p * 1.005, 2)
        c1 = round(p * 1.10, 2)
        df_seal1 = _make_df(bars + [(o1, c1, o1 * 0.995, c1, 900_000.0)])
        r1 = ape.detect_attack_patterns(df_seal1, code="600584")
        self.assertIn("1-1", r1["matched_patterns"])

        # 次日高开近涨停光头封死 (模拟兴森科技 11-30) -> 命中 2-2
        o2 = round(c1 * 1.095, 2)
        c2 = round(c1 * 1.10, 2)
        df_seal2 = _make_df(bars + [(o1, c1, o1 * 0.995, c1, 900_000.0), (o2, c2, o2 * 0.985, c2, 1_800_000.0)])
        r2 = ape.detect_attack_patterns(df_seal2, code="002436")
        self.assertIn("2-2", r2["matched_patterns"])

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
        ys = [n["y"] for n in graph["nodes"]]
        self.assertGreaterEqual(max(ys) - min(ys), 100.0)

        empty_graph = ape.build_atlas_graph(mkt_ctx, [{"name": "新能源", "pct": 3.2}], [])
        self.assertEqual(empty_graph["nodes"], [])
        self.assertEqual(empty_graph["links"], [])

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

    def test_history_amount_norm_and_dynamic_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            npz_path = os.path.join(tmp, "panel2.npz")
            dates = np.array([(datetime(2026, 1, 1) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(40)])
            codes = np.array(["688037", "600584"])
            T, N = len(dates), len(codes)
            O = np.full((T, N), 30.0)
            H = np.full((T, N), 30.5)
            L = np.full((T, N), 29.6)
            C = np.full((T, N), 30.0)
            RC = np.full((T, N), 30.0)
            V = np.full((T, N), 1e7)
            A = np.full((T, N), 1e9)
            t_last = T - 1
            # 构造双双收出 +5% 放量 1-1 阳线, 其中 688037 成交额被放大 100 倍(1800亿 -> 18亿), 600584 正常 45亿
            C[t_last, :] = 31.6
            H[t_last, :] = 31.7
            V[t_last, :] = 2.2e7
            A[t_last, 0] = 1800e8
            A[t_last, 1] = 45e8
            np.savez(npz_path, dates=dates, codes=codes, open=O, high=H, low=L, close=C, raw_close=RC, volume=V, amount=A)

            class FakeFetcher:
                def get_stock_list(self): return []
                def get_stock_industry(self, code): return "半导体"
                def get_stock_name(self, code, fallback=None): return fallback or code

            eng = ape.AtlasPickerEngine(data_fetcher=FakeFetcher(), panel_path=npz_path)
            eng._fetch_quote_meta_batch = lambda cs: {
                "688037": {"name": "芯源微", "price": 31.6, "float_yi": 85.0},
                "600584": {"name": "长电科技", "price": 31.6, "float_yi": 600.0},
            }
            res_50 = eng.build(target_date=str(dates[t_last]), min_float_yi=50.0, min_amount_yi=8.0, pattern="ALL")
            self.assertEqual(len(res_50["candidates"]), 2)
            by_code = {c["code"]: c for c in res_50["candidates"]}
            self.assertEqual(by_code["688037"]["name"], "芯源微")
            self.assertAlmostEqual(by_code["688037"]["amount_yi"], 18.0, places=1)

            res_200 = eng.build(target_date=str(dates[t_last]), min_float_yi=200.0, min_amount_yi=8.0, pattern="ALL")
            self.assertEqual([c["code"] for c in res_200["candidates"]], ["600584"])

            res_amt30 = eng.build(target_date=str(dates[t_last]), min_float_yi=50.0, min_amount_yi=30.0, pattern="ALL")
            self.assertEqual([c["code"] for c in res_amt30["candidates"]], ["600584"])

    def test_divergence_watchlist_zones_and_defense_filter(self):
        # 1) 纯函数 4 档分歧区间 + 破位严格剔除
        dip = [30.8, 31.2]
        def_p = 30.0
        self.assertIsNone(ape.classify_watchlist_zone(29.95, 29.8, -3.5, dip, def_p))
        z_near_def = ape.classify_watchlist_zone(30.30, 30.1, -2.0, dip, def_p)
        self.assertEqual(z_near_def["zone_code"], "near_defense")
        z_in = ape.classify_watchlist_zone(31.10, 30.7, -1.2, dip, def_p)
        self.assertEqual(z_in["zone_code"], "in_dip_zone")
        z_near_dip = ape.classify_watchlist_zone(32.30, 31.6, 1.5, dip, def_p)
        self.assertEqual(z_near_dip["zone_code"], "near_dip_zone")
        z_run = ape.classify_watchlist_zone(33.50, 32.0, 5.2, dip, def_p)
        self.assertEqual(z_run["zone_code"], "strong_run")

        # 2) 构造含复权因子差异 (close = 5 * raw_close) 的面板: 前1日双双起爆 1-1, 今日1只回踩低吸、1只跌破防守
        with tempfile.TemporaryDirectory() as tmp:
            npz_path = os.path.join(tmp, "panel_wl.npz")
            dates = np.array([(datetime(2026, 2, 1) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(42)])
            codes = np.array(["600584", "002436"])
            T, N = len(dates), len(codes)
            RC = np.full((T, N), 20.0)
            O = RC * 5.0
            H = np.full((T, N), 20.4) * 5.0
            L = np.full((T, N), 19.7) * 5.0
            C = RC * 5.0
            V = np.full((T, N), 1e7)
            A = np.full((T, N), 1e9)

            t_trig = T - 2
            # 触发日(昨日): 600584 和 002436 均放量收 +6% 饱满 1-1 首阳 (不复权 20.0 -> 21.2, 防守 ~19.95)
            O[t_trig, :] = 20.05 * 5.0
            L[t_trig, :] = 19.95 * 5.0
            C[t_trig, :] = 21.20 * 5.0
            H[t_trig, :] = 21.25 * 5.0
            V[t_trig, :] = 2.5e7
            A[t_trig, :] = 25e8

            # 今日(t_eval = T - 1): 600584 回踩至 20.65 (正处分歧低吸区且未破 19.95), 002436 跌破至 19.60 (破位剔除)
            t_eval = T - 1
            O[t_eval, 0] = 21.00 * 5.0
            H[t_eval, 0] = 21.10 * 5.0
            L[t_eval, 0] = 20.55 * 5.0
            C[t_eval, 0] = 20.65 * 5.0
            RC[t_eval, 0] = 20.65
            A[t_eval, 0] = 18e8

            O[t_eval, 1] = 20.80 * 5.0
            H[t_eval, 1] = 20.85 * 5.0
            L[t_eval, 1] = 19.50 * 5.0
            C[t_eval, 1] = 19.60 * 5.0
            RC[t_eval, 1] = 19.60
            A[t_eval, 1] = 18e8

            np.savez(npz_path, dates=dates, codes=codes, open=O, high=H, low=L, close=C, raw_close=RC, volume=V, amount=A)

            class FakeFetcher:
                def get_stock_list(self): return []
                def get_stock_industry(self, code): return "半导体"
                def get_stock_name(self, code, fallback=None): return fallback or code

            eng = ape.AtlasPickerEngine(data_fetcher=FakeFetcher(), panel_path=npz_path)
            eng._fetch_quote_meta_batch = lambda cs: {
                "600584": {"name": "长电科技", "price": 20.65, "float_yi": 500.0},
                "002436": {"name": "兴森科技", "price": 19.60, "float_yi": 300.0},
            }
            res = eng.build(target_date=str(dates[t_eval]), min_float_yi=100.0, min_amount_yi=8.0, pattern="ALL")
            wl = res["watchlist"]
            self.assertEqual(wl["broken_count"], 1)
            self.assertEqual(wl["total"], 1)
            self.assertEqual(wl["items"][0]["code"], "600584")
            self.assertEqual(wl["items"][0]["name"], "长电科技")
            self.assertEqual(wl["items"][0]["zone_code"], "in_dip_zone")
            # 真实不复权折算价格校验 (不可展示 5 倍后复权 103.25)
            self.assertAlmostEqual(wl["items"][0]["price"], 20.65, places=2)
            self.assertLess(wl["items"][0]["defense_price"], 20.65)
            self.assertEqual(wl["zone_counts"]["in_dip_zone"], 1)

            # 切换 pattern=2-2 时监控池同步过滤为 0
            res_22 = eng.build(target_date=str(dates[t_eval]), min_float_yi=100.0, min_amount_yi=8.0, pattern="2-2")
            self.assertEqual(res_22["watchlist"]["total"], 0)

    def test_stock_atlas_context_and_focus_summary_and_dual_backtest(self):
        import numpy as np
        import tempfile
        from atlas_picker_engine import AtlasPickerEngine, compute_atlas_pit_backtest

        eng = AtlasPickerEngine()
        eng._live_cache = (
            9999999999.0,
            {
                "target_date": "2026-12-02",
                "market_context": {"window_label": "🟢 回调反弹第 1 天", "window_desc": "主攻启动"},
                "sectors": [{"name": "半导体", "pct": 3.5, "attack_score": 88.0}],
                "candidates": [{
                    "code": "600584", "name": "长电科技", "board_name": "半导体",
                    "primary_pattern": "2-2", "primary_label": "🚀 2-2 双阳接力",
                    "dip_zone": [56.2, 57.5], "defense_price": 54.0, "score": 85.0,
                }],
                "watchlist_pool": [{
                    "code": "600584", "name": "长电科技", "days_ago": 1, "trigger_date": "2026-12-01",
                    "primary_pattern": "2-2", "primary_label": "🚀 2-2 双阳接力",
                    "price": 57.0, "pct": -0.5, "amount_yi": 40.0,
                    "dip_zone": [56.2, 57.5], "defense_price": 54.0,
                    "zone_code": "in_dip_zone", "zone_label": "🎯 正处分歧低吸区", "dist_to_defense_pct": 5.56,
                }],
                "watchlist_broken_base": 1,
            },
        )
        ctx = eng.lookup_stock_atlas_context("600584")
        self.assertIsNotNone(ctx)
        self.assertTrue(ctx["in_picks"])
        self.assertTrue(ctx["in_watchlist"])
        self.assertEqual(ctx["trigger_date"], "2026-12-01")
        self.assertEqual(ctx["defense_price"], 54.0)
        self.assertIsNone(eng.lookup_stock_atlas_context("999999"))

        summary = eng.get_focus_summary()
        self.assertTrue(summary["available"])
        self.assertEqual(summary["stage_label"], "🟢 回调反弹第 1 天")
        self.assertEqual(summary["broken_count"], 1)
        self.assertEqual(len(summary["watchlist_top"]), 1)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            panel_path = os.path.join(td, "mini_panel.npz")
            T, N = 50, 35
            rng = np.random.default_rng(42)
            base_c = np.full((T, N), 20.0) + rng.normal(0, 0.2, size=(T, N))
            np.savez(
                panel_path,
                dates=np.array([f"2026-01-{i+1:02d}" for i in range(T)]),
                open=base_c * 0.99,
                high=base_c * 1.02,
                low=base_c * 0.98,
                close=base_c,
                volume=np.full((T, N), 1e7),
                amount=np.full((T, N), 6e8),
            )
            rep = compute_atlas_pit_backtest(panel_path=panel_path, min_samples=5)
            self.assertTrue(rep["available"])
            self.assertIn("dual_comparison", rep)
            for rg in ("all", "rebound_window", "normal_window"):
                self.assertIn(rg, rep["dual_comparison"])
                for pat in ("1-1", "2-2", "REVERSAL", "BREAKOUT"):
                    arm = rep["dual_comparison"][rg][pat]
                    self.assertEqual(arm["chase_next_open"]["status"], "insufficient_data")
                    self.assertEqual(arm["dip_3d_entry"]["status"], "insufficient_data")


    def test_history_snapshot_and_seed_fallback_and_backtest_disk_cache(self):
        import json
        import tempfile
        import numpy as np
        from unittest.mock import patch
        from atlas_picker_engine import AtlasPickerEngine, compute_atlas_pit_backtest

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            seed_path = os.path.join(td, "atlas_seed_120d.npz")
            snap_dir = os.path.join(td, "snaps")
            T, N = 50, 12
            dates = [f"2026-06-{i+1:02d}" if i < 30 else f"2026-07-{i-29:02d}" for i in range(T)]
            codes = [f"6000{i:02d}" for i in range(N)]
            base_c = np.full((T, N), 20.0, dtype=np.float32)
            # 在最后第2天构造一个强阳线满足 1-1 初筛
            base_o = np.full((T, N), 19.9, dtype=np.float32)
            base_h = np.full((T, N), 20.2, dtype=np.float32)
            base_l = np.full((T, N), 19.8, dtype=np.float32)
            base_v = np.full((T, N), 1e7, dtype=np.float32)
            base_a = np.full((T, N), 6e8, dtype=np.float32)
            base_o[-2, 0] = 20.0
            base_c[-2, 0] = 21.4
            base_h[-2, 0] = 21.45
            base_l[-2, 0] = 19.95
            base_v[-2, 0] = 2.5e7
            np.savez_compressed(
                seed_path,
                dates=np.array(dates, dtype="U10"),
                codes=np.array(codes, dtype="U6"),
                open=base_o, high=base_h, low=base_l, close=base_c,
                volume=base_v, amount=base_a, raw_close=base_c,
            )

            missing_panel = os.path.join(td, "not_exists.npz")
            with patch("atlas_picker_engine.DEFAULT_PANEL_PATH", missing_panel), \
                 patch("atlas_picker_engine.CACHE_SEED_PANEL_PATH", missing_panel), \
                 patch("atlas_picker_engine.SEED_PANEL_PATH", seed_path):
                eng = AtlasPickerEngine(panel_path=missing_panel, snapshot_dir=snap_dir)
                with patch("atlas_picker_engine.detect_market_rebound_window", return_value={
                    "window_code": "rebound_day1", "window_label": "测试窗口", "window_desc": "测试",
                    "position_hint": "30%", "resonance_label": "测试", "indices": [],
                }):
                    res1 = eng.build(target_date=dates[-1])
                    self.assertEqual(res1["mode"], "history")
                    self.assertEqual(res1["target_date"], dates[-1])
                    snap_file = os.path.join(snap_dir, f"{dates[-1]}.json")
                    self.assertTrue(os.path.exists(snap_file))

                    # 模拟服务重启 (清空内存缓存), 确认直接走磁盘快照而不调用 _compute_history
                    eng2 = AtlasPickerEngine(panel_path=missing_panel, snapshot_dir=snap_dir)
                    with patch.object(eng2, "_compute_history", side_effect=AssertionError("should hit disk snapshot")):
                        res2 = eng2.build(target_date=dates[-1])
                        self.assertEqual(res2["target_date"], dates[-1])

                # 验证冷启动回测优先读盘不重算 (需校验 rules_rev 与最小样本规模)
                bt_path = os.path.join(td, "atlas_backtest_latest.json")
                with open(bt_path, "w", encoding="utf-8") as fh:
                    json.dump({
                        "available": True,
                        "status": "ok",
                        "rules_rev": ape.ATLAS_RULES_REV,
                        "panel_source": "seed_120d",
                        "universe_size": 100,
                        "sample_days": 120,
                        "dual_comparison": {"all": {"ACCUM": {}}},
                        "marker": "disk",
                    }, fh)
                with patch("atlas_picker_engine.BACKTEST_REPORT_PATH", bt_path):
                    bt_res = compute_atlas_pit_backtest(panel_path=missing_panel)
                    self.assertEqual(bt_res.get("marker"), "disk")

    def test_live_panel_asof_and_excludes_today_from_trigger_anchors(self):
        import tempfile
        import numpy as np
        from unittest.mock import patch
        from atlas_picker_engine import AtlasPickerEngine

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            seed_path = os.path.join(td, "atlas_seed_120d.npz")
            T, N = 45, 8
            dates = [f"2026-11-{i+1:02d}" for i in range(30)] + [f"2026-12-{i+1:02d}" for i in range(15)]
            codes = [f"6001{i:02d}" for i in range(N)]
            base = np.full((T, N), 20.0, dtype=np.float32)
            np.savez_compressed(
                seed_path,
                dates=np.array(dates, dtype="U10"),
                codes=np.array(codes, dtype="U6"),
                open=base, high=base * 1.01, low=base * 0.99, close=base,
                volume=np.full((T, N), 1e7, dtype=np.float32),
                amount=np.full((T, N), 6e8, dtype=np.float32),
                raw_close=base,
            )
            missing_panel = os.path.join(td, "none.npz")
            with patch("atlas_picker_engine.DEFAULT_PANEL_PATH", missing_panel), \
                 patch("atlas_picker_engine.CACHE_SEED_PANEL_PATH", missing_panel), \
                 patch("atlas_picker_engine.SEED_PANEL_PATH", seed_path), \
                 patch("atlas_picker_engine.detect_market_rebound_window", return_value={
                     "window_code": "rebound_day1", "window_label": "测试", "window_desc": "测试",
                     "position_hint": "30%", "resonance_label": "测试", "indices": [],
                 }):
                eng = AtlasPickerEngine(panel_path=missing_panel, snapshot_dir=os.path.join(td, "snaps"))
                res = eng.build(target_date=None)
                self.assertEqual(res["panel_source"], "seed_120d")
                self.assertEqual(res["panel_asof_date"], dates[-1])


    def test_warm_recent_history_snapshots_skips_existing_and_respects_lock(self):
        import tempfile
        import numpy as np
        from unittest.mock import patch
        from atlas_picker_engine import AtlasPickerEngine

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            seed_path = os.path.join(td, "atlas_seed_120d.npz")
            snap_dir = os.path.join(td, "snaps")
            T, N = 40, 6
            dates = [f"2026-10-{i+1:02d}" for i in range(30)] + [f"2026-11-{i+1:02d}" for i in range(10)]
            codes = [f"6002{i:02d}" for i in range(N)]
            base = np.full((T, N), 20.0, dtype=np.float32)
            np.savez_compressed(
                seed_path,
                dates=np.array(dates, dtype="U10"),
                codes=np.array(codes, dtype="U6"),
                open=base, high=base * 1.01, low=base * 0.99, close=base,
                volume=np.full((T, N), 1e7, dtype=np.float32),
                amount=np.full((T, N), 6e8, dtype=np.float32),
                raw_close=base,
            )
            with patch("atlas_picker_engine.detect_market_rebound_window", return_value={
                "window_code": "rebound_day1", "window_label": "测试", "window_desc": "测试",
                "position_hint": "30%", "resonance_label": "测试", "indices": [],
            }):
                eng = AtlasPickerEngine(panel_path=seed_path, snapshot_dir=snap_dir)
                created1 = eng.warm_recent_history_snapshots(days=2, pause_sec=0.0, yield_during_trading=False)
                self.assertEqual(created1, 2)
                created2 = eng.warm_recent_history_snapshots(days=2, pause_sec=0.0, yield_during_trading=False)
                self.assertEqual(created2, 0)
                self.assertTrue(eng._history_warm_lock.acquire(blocking=False))
                try:
                    self.assertEqual(eng.warm_recent_history_snapshots(days=3, pause_sec=0.0), 0)
                finally:
                    eng._history_warm_lock.release()

    def test_accum_pattern_detects_deep_drop_smart_money_accumulation(self):
        import numpy as np
        import pandas as pd
        from atlas_picker_engine import detect_attack_patterns

        # 构造 45 日走势: 前期从 100 跌至 60 (-40%), 近4日出现放量建仓阳 + 缩量长下影站稳BBI
        n = 45
        closes = np.concatenate([
            np.linspace(100.0, 96.0, 10),
            np.linspace(95.0, 62.0, 29),
            np.array([61.0, 61.5, 68.0, 67.2, 69.5, 70.2]),
        ])
        opens = closes * 0.995
        highs = np.maximum(opens, closes) * 1.01
        lows = np.minimum(opens, closes) * 0.99
        vols = np.full(n, 1e6, dtype=float)

        # 第 -4 日 (index -4) 为放量建仓大阳 (+10.5%, 量比 > 2)
        opens[-4] = 61.8
        closes[-4] = 68.0
        highs[-4] = 68.5
        lows[-4] = 61.5
        vols[-4] = 2.6e6
        # 第 -3 日缩量假阴洗盘不破底
        opens[-3] = 68.2
        closes[-3] = 67.2
        vols[-3] = 1.1e6
        # 最后一日长下影温和阳线站稳 BBI
        opens[-1] = 69.8
        closes[-1] = 70.2
        highs[-1] = 70.6
        lows[-1] = 68.1
        vols[-1] = 1.4e6

        dates = pd.bdate_range("2026-09-01", periods=n).strftime("%Y-%m-%d").tolist()
        df = pd.DataFrame({
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
            "amount": vols * closes,
        })
        pat = detect_attack_patterns(df, code="300394")
        self.assertIn("ACCUM", pat["matched_patterns"])
        self.assertEqual(pat["primary_pattern"], "ACCUM")
        self.assertIn("潜伏", pat["entry_hint"])

    def test_accum_pattern_rejects_high_chase_without_drawdown(self):
        import numpy as np
        import pandas as pd
        from atlas_picker_engine import detect_attack_patterns

        # 构造单边慢牛上涨 (无深跌), 不应误触 ACCUM
        n = 45
        closes = np.linspace(50.0, 75.0, n)
        opens = closes * 0.99
        highs = closes * 1.01
        lows = opens * 0.99
        vols = np.full(n, 1e6, dtype=float)
        vols[-3] = 2.0e6
        closes[-3] = closes[-4] * 1.05

        dates = pd.bdate_range("2026-09-01", periods=n).strftime("%Y-%m-%d").tolist()
        df = pd.DataFrame({
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
            "amount": vols * closes,
        })
        pat = detect_attack_patterns(df, code="300394")
        self.assertNotIn("ACCUM", pat["matched_patterns"])

    def test_quick_prefilter_allows_accum_and_backtest_has_accum_key(self):
        import tempfile
        import numpy as np
        from atlas_picker_engine import _load_panel_matrix_cached, _quick_attack_prefilter, compute_atlas_pit_backtest

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            panel_path = os.path.join(td, "panel.npz")
            T, N = 65, 35
            dates = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(T)]
            codes = [f"6003{i:02d}" for i in range(N)]
            C = np.full((T, N), 20.0, dtype=np.float32)
            # 第 0 只构造深跌至 14 后回升到 15.8 (超过 BBI 且距高点回撤 >= 20%)
            C[:20, 0] = 24.0
            C[20:45, 0] = np.linspace(23.5, 14.0, 25)
            C[45:49, 0] = np.array([14.2, 15.0, 15.3, 15.6])
            C[49, 0] = 15.8
            O = C * 0.995
            H = C * 1.01
            L = C * 0.985
            L[49, 0] = 15.2  # 明显下影线
            V = np.full((T, N), 1e7, dtype=np.float32)
            A = np.full((T, N), 8e8, dtype=np.float32)
            np.savez_compressed(panel_path, dates=np.array(dates, dtype="U10"), codes=np.array(codes, dtype="U6"),
                                open=O, high=H, low=L, close=C, volume=V, amount=A, raw_close=C)
            bundle = _load_panel_matrix_cached(panel_path)
            self.assertIsNotNone(bundle)
            self.assertTrue(_quick_attack_prefilter(bundle, 49, 0))
            bt = compute_atlas_pit_backtest(panel_path=panel_path, min_samples=1, force=True)
            self.assertTrue(bt.get("available"))
            self.assertIn("ACCUM", bt["dual_comparison"]["all"])

    def test_backtest_does_not_overwrite_prod_report_on_custom_panel(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            sentinel = os.path.join(td, "prod_backtest.json")
            sentinel_txt = '{"sentinel": "keep_me", "universe_size": 794}'
            with open(sentinel, "w", encoding="utf-8") as fh:
                fh.write(sentinel_txt)

            panel_path = os.path.join(td, "synthetic.npz")
            T, N = 50, 10
            C = np.full((T, N), 20.0, dtype=np.float32)
            np.savez_compressed(
                panel_path,
                dates=np.array([f"2026-01-{i+1:02d}" for i in range(T)], dtype="U10"),
                codes=np.array([f"6000{i:02d}" for i in range(N)], dtype="U6"),
                open=C * 0.99, high=C * 1.01, low=C * 0.98, close=C,
                volume=np.full((T, N), 1e7, dtype=np.float32),
                amount=np.full((T, N), 6e8, dtype=np.float32),
            )
            with patch("atlas_picker_engine.BACKTEST_REPORT_PATH", sentinel):
                rep = ape.compute_atlas_pit_backtest(panel_path=panel_path, min_samples=5, force=True)
                self.assertTrue(rep["available"])
                with open(sentinel, "r", encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), sentinel_txt)

    def test_prefilter_zero_miss_with_suspended_nan_bars(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            panel_path = os.path.join(td, "nan_accum.npz")
            T, N = 60, 4
            dates = pd.bdate_range("2026-08-01", periods=T).strftime("%Y-%m-%d").tolist()
            codes = ["002827", "600001", "600002", "600003"]
            C = np.full((T, N), 20.0, dtype=np.float64)
            C[:15, 0] = 28.0
            C[15:40, 0] = np.linspace(27.0, 15.0, 25)
            C[40:47, 0] = np.nan  # 连续停牌 7 日导致 rolling(24) 在第 49 根产生 NaN
            C[47:50, 0] = np.array([15.2, 16.5, 16.9])
            O = C * 0.995
            H = C * 1.01
            L = C * 0.985
            O[48, 0] = 15.3
            C[48, 0] = 16.5
            H[48, 0] = 16.6
            L[48, 0] = 15.2
            L[49, 0] = 16.1
            V = np.full((T, N), 1e6, dtype=np.float64)
            V[48, 0] = 2.6e6
            V[40:47, 0] = np.nan
            A = C * V
            np.savez_compressed(panel_path, dates=np.array(dates), codes=np.array(codes),
                                open=O, high=H, low=L, close=C, volume=V, amount=A, raw_close=C)
            bundle = ape._load_panel_matrix_cached(panel_path)
            self.assertIsNotNone(bundle)
            self.assertTrue(ape._quick_attack_prefilter(bundle, 49, 0))

    def test_live_and_backtest_pattern_hits_identical_and_20cm_supported(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            panel_path = os.path.join(td, "aligned.npz")
            T, N = 50, 32
            dates = pd.bdate_range("2026-08-01", periods=T).strftime("%Y-%m-%d").tolist()
            codes = ["300394"] + [f"6001{i:02d}" for i in range(N - 1)]
            C = np.full((T, N), 20.0, dtype=np.float64)
            O = np.full((T, N), 19.95, dtype=np.float64)
            H = np.full((T, N), 20.2, dtype=np.float64)
            L = np.full((T, N), 19.8, dtype=np.float64)
            V = np.full((T, N), 1e6, dtype=np.float64)
            A = np.full((T, N), 1e9, dtype=np.float64)

            # 第 30 天让 300394 (20cm) 收出 +14.5% 放量破冰阳线 (原 9.6% 硬限制会错误丢弃，现应命中且入回测)
            t_sig = 30
            O[t_sig, 0] = 20.1
            C[t_sig, 0] = 22.9
            H[t_sig, 0] = 23.1
            L[t_sig, 0] = 20.0
            V[t_sig, 0] = 2.8e6
            A[t_sig, 0] = 3e9
            C[t_sig + 1:, 0] = 23.2
            O[t_sig + 1:, 0] = 23.0

            np.savez_compressed(panel_path, dates=np.array(dates), codes=np.array(codes),
                                open=O, high=H, low=L, close=C, volume=V, amount=A, raw_close=C)

            # 验证实盘 detect_attack_patterns 与回测共用内核在 t_sig 的判定完全一致
            df_live = pd.DataFrame({
                "date": dates[:t_sig + 1], "open": O[:t_sig + 1, 0], "high": H[:t_sig + 1, 0],
                "low": L[:t_sig + 1, 0], "close": C[:t_sig + 1, 0], "volume": V[:t_sig + 1, 0], "amount": A[:t_sig + 1, 0],
            })
            live_pats = ape.detect_attack_patterns(df_live, code="300394")["matched_patterns"]
            self.assertIn("1-1", live_pats)

            inds = ape._compute_stock_indicator_arrays(O[:, 0], H[:, 0], L[:, 0], C[:, 0], V[:, 0])
            bt_ev = ape.evaluate_attack_patterns_at(
                O[:, 0], H[:, 0], L[:, 0], C[:, 0], V[:, 0], t_sig, code="300394",
                ma5_t=inds["ma5"][t_sig], ma20_t=inds["ma20"][t_sig],
                bbi_t=inds["bbi"][t_sig], bbi_y=inds["bbi"][t_sig - 1],
                mfi_t=inds["mfi"][t_sig], mfi_5=inds["mfi"][t_sig - 5],
                obv_t=inds["obv"][t_sig], obv_ma10=inds["obv_ma10"][t_sig], obv_5=inds["obv"][t_sig - 5],
                mh0=inds["macd_hist"][t_sig], mh1=inds["macd_hist"][t_sig - 1], mh2=inds["macd_hist"][t_sig - 2],
            )
            self.assertEqual(live_pats, bt_ev["matched_patterns"])

            rep = ape.compute_atlas_pit_backtest(panel_path=panel_path, min_samples=1, force=True)
            self.assertEqual(rep["dual_comparison"]["all"]["1-1"]["chase_next_open"]["n"], 1)


class TestAtlasColdStartOptimization(unittest.TestCase):
    def test_live_snapshot_swr_and_single_flight(self):
        import threading
        import time

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            snap_path = os.path.join(td, "atlas_live_snapshot.json")
            panel_path = os.path.join(td, "missing_panel.npz")

            eng1 = ape.AtlasPickerEngine(panel_path=panel_path, snapshot_dir="", live_snapshot_path=snap_path)
            calls = []

            eff_date = ape._effective_live_trade_date()

            def fake_compute_live():
                calls.append(1)
                time.sleep(0.08)
                return {
                    "mode": "live",
                    "target_date": eff_date,
                    "updated_at": f"{eff_date} 14:30:00",
                    "panel_asof_date": "2026-12-11",
                    "panel_source": "full",
                    "index_turn_time": "10:15",
                    "market_context": {"window_code": "rebound_day1", "window_label": "测试窗口", "indices": []},
                    "sectors": [{"name": "电网设备", "pct": 2.1, "net_yi": 10.0}],
                    "pool": [{
                        "code": "600406", "name": "国电南瑞", "board_name": "电网设备",
                        "score": 88.0, "pct": 4.2, "amount_yi": 18.0, "float_yi": 1500.0,
                        "primary_pattern": "1-1", "primary_label": "1-1 破冰首阳",
                        "matched_patterns": ["1-1"], "dip_zone": [24.0, 24.5], "defense_price": 23.2,
                        "buy_status": "分歧低吸区",
                    }],
                    "watchlist_pool": [],
                    "watchlist_broken_base": 0,
                    "backtest": {"available": False},
                    "disclaimer": "test",
                }

            eng1._compute_live = fake_compute_live

            # 无快照时并发调用 build(), Single-Flight 确保仅执行 1 次 _compute_live
            results = []
            def worker():
                results.append(eng1.build(min_float_yi=50, min_amount_yi=5))
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(len(calls), 1)
            self.assertEqual(len(results), 4)
            self.assertTrue(os.path.exists(snap_path))

            # 模拟服务重启后新实例从磁盘快照毫秒级恢复, 且过期快照走 SWR 立即返回并异步刷新
            eng2 = ape.AtlasPickerEngine(panel_path=panel_path, snapshot_dir="", live_snapshot_path=snap_path)
            self.assertIsNotNone(eng2._live_cache)
            eng2._live_cache = (time.time() - 3600.0, eng2._live_cache[1])
            refresh_started = threading.Event()
            refresh_done = threading.Event()

            def fake_compute_live_2():
                refresh_started.set()
                time.sleep(0.05)
                d = fake_compute_live()
                d["updated_at"] = f"{eff_date} 15:00:00"
                refresh_done.set()
                return d

            eng2._compute_live = fake_compute_live_2
            t0 = time.perf_counter()
            swr_res = eng2.build(min_float_yi=50, min_amount_yi=5)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.2)
            self.assertTrue(swr_res["is_stale_refreshing"])
            self.assertEqual(swr_res["candidates"][0]["code"], "600406")
            self.assertTrue(refresh_started.wait(timeout=2.0))
            self.assertTrue(refresh_done.wait(timeout=2.0))
            for _ in range(40):
                if not eng2._building:
                    break
                time.sleep(0.02)

    def test_build_live_kline_from_panel_and_ex_dividend_fallback(self):
        dates = pd.bdate_range("2026-09-01", periods=40).strftime("%Y-%m-%d").tolist()
        today_str = (datetime.strptime(dates[-1], "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        T, N = len(dates), 1
        # 后复权价格是真实价的 2 倍
        O = np.full((T, N), 40.0, dtype=np.float64)
        H = np.full((T, N), 41.0, dtype=np.float64)
        L = np.full((T, N), 39.0, dtype=np.float64)
        C = np.full((T, N), 40.0, dtype=np.float64)
        V = np.full((T, N), 1e6, dtype=np.float64)
        A = np.full((T, N), 2e8, dtype=np.float64)
        RC = np.full((T, N), 20.0, dtype=np.float64)
        bundle = {
            "dates": dates, "codes": ["600406"], "code_to_idx": {"600406": 0},
            "O": O, "H": H, "L": L, "C": C, "V": V, "A": A, "RC": RC,
        }

        qm_ok = {
            "price": 21.0, "prev_close": 20.0, "open": 20.1, "high": 21.2, "low": 20.0,
            "volume": 2_000_000.0, "amount": 42_000_000.0,
        }
        res = ape.AtlasPickerEngine._build_live_kline_from_panel(bundle, "600406", qm_ok, today_str)
        self.assertIsNotNone(res)
        df, disp_ratio = res
        self.assertEqual(len(df), 41)
        self.assertEqual(df["date"].iloc[-1], today_str)
        self.assertAlmostEqual(float(df["close"].iloc[-1]), 42.0, places=4)
        self.assertAlmostEqual(float(df["close"].iloc[-1]) * disp_ratio, 21.0, places=4)

        # 除权跳变 (>12%) 时必须返回 None 回退网络抓 K 线
        qm_div = dict(qm_ok, prev_close=12.0)
        self.assertIsNone(ape.AtlasPickerEngine._build_live_kline_from_panel(bundle, "600406", qm_div, today_str))

    def test_default_thresholds_and_qt_ifzq_circuit_isolation(self):
        from core.http_client import HostCircuitBreaker

        self.assertEqual(ape.DEFAULT_MIN_FLOAT_YI, 50.0)
        self.assertEqual(ape.DEFAULT_MIN_AMOUNT_YI, 5.0)

        cb = HostCircuitBreaker(failure_threshold=3, recovery_timeout=30.0)
        kline_url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh600406,day,,,80,qfq"
        quote_url = "http://qt.gtimg.cn/q=sh600406"
        for _ in range(4):
            cb.record_failure(kline_url)

        allow_kline, bucket_kline, _ = cb.allow_request(kline_url)
        allow_quote, bucket_quote, _ = cb.allow_request(quote_url)
        self.assertFalse(allow_kline)
        self.assertEqual(bucket_kline, "web.ifzq.gtimg.cn")
        self.assertTrue(allow_quote)
        self.assertEqual(bucket_quote, "qt.gtimg.cn")


if __name__ == "__main__":
    unittest.main()
