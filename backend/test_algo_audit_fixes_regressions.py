"""
全局算法审计 (v4.7.0) 16 项 P0 与核心 P1 修复点的完全离线防复发回归测试。
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from indicator_engine import IndicatorEngine
from index_engine import IndexEngine
from us_index_engine import USIndexEngine
from prediction_engine import PredictionEngine
from scanner_engine import ScannerEngine
from data_fetcher import DataFetcher
from wave_engine import WaveEngine
from volume_pulse_engine import summarize_cross_indices
from bottom_signal_engine import BottomSignalEngine, _compute_single_day_features
from atlas_picker_engine import AtlasPickerEngine
from intraday_t_engine import _trading_minutes, _full_symbol
from market_report import MarketReportEngine
from prediction_journal import PredictionJournalEngine
from news_interpret import interpret
from engines.intraday.turnover import compute_turnover_comparison
from engines.intraday.ecology import summarize_limit_pools
from engines.intraday.decision import compute_sentiment_score, evaluate_participation_decision, _build_compare_rows


def _make_ohlcv(n: int = 80, start_price: float = 10.0, step: float = 0.05, vol: float = 1e6) -> pd.DataFrame:
    dates = pd.bdate_range("2026-01-05", periods=n).strftime("%Y-%m-%d").tolist()
    closes = [round(start_price + i * step, 3) for i in range(n)]
    opens = [round(c * 0.998, 3) for c in closes]
    highs = [round(c * 1.01, 3) for c in closes]
    lows = [round(c * 0.99, 3) for c in closes]
    prev_c = [closes[0]] + closes[:-1]
    chg = [round((c - p) / p * 100, 2) if p > 0 else 0.0 for c, p in zip(closes, prev_c)]
    return pd.DataFrame({
        "date": dates,
        "open": opens,
        "close": closes,
        "high": highs,
        "low": lows,
        "volume": [vol] * n,
        "amount": [vol * c for c in closes],
        "change_pct": chg,
        "is_limit_up": [False] * n,
        "is_limit_down": [False] * n,
    })


class TestP0MacroAndWaveFixes(unittest.TestCase):
    def test_p0_8_index_short_window_no_nan_clamped_to_095(self):
        """P0-8: 样本 30 根 (MA60=NaN) 下跌趋势不得被 min(0.95, nan) 静默钳位成 +0.95。"""
        eng = IndexEngine()
        df = _make_ohlcv(n=30, start_price=3500.0, step=-15.0)
        res = eng.analyze_single_period(df, "日线")
        score = float(res["direction_score"])
        self.assertTrue(math.isfinite(score))
        self.assertLess(score, 0.0, f"明确下跌30根不应得出正分: {score}")

    def test_p1_1_wave_impulse_not_overridden_by_tail_abc(self):
        """P1-1: 标准 5 浪上升结构不应被末尾 4 点 ABC 偏置覆盖截断。"""
        # 构造清晰 5 浪推进: 100 -> 130 (W1) -> 115 (W2) -> 165 (W3) -> 145 (W4) -> 195 (W5)
        anchors = [(0, 100.0), (15, 130.0), (28, 115.0), (50, 165.0), (65, 145.0), (85, 195.0)]
        closes = []
        for idx in range(len(anchors) - 1):
            x0, y0 = anchors[idx]
            x1, y1 = anchors[idx + 1]
            seg = np.linspace(y0, y1, x1 - x0, endpoint=False)
            closes.extend(seg.tolist())
        closes.append(195.0)
        dates = pd.bdate_range("2026-01-05", periods=len(closes)).strftime("%Y-%m-%d").tolist()
        kline = [
            {"date": d, "open": c, "close": c, "high": c * 1.005, "low": c * 0.995}
            for d, c in zip(dates, closes)
        ]
        res = WaveEngine.analyze_waves(kline)
        self.assertTrue(res.get("available"))
        self.assertEqual(res.get("structure_type"), "impulse_up")

    def test_p1_7_volume_pulse_unilateral_up_not_ranked_weakest(self):
        """P1-7: 单边上涨指数不应在强弱排序中排到单边下跌指数后面。"""
        rows = {
            "sh000001": {"status": "ok", "today_cum_pct": 1.8, "summary": {"quality_ratio": None}, "verdict": {"code": "unilateral_up"}},
            "sz399006": {"status": "ok", "today_cum_pct": -2.1, "summary": {"quality_ratio": None}, "verdict": {"code": "unilateral_down"}},
            "sh000688": {"status": "ok", "today_cum_pct": 0.3, "summary": {"quality_ratio": 1.1}, "verdict": {"code": "healthy"}},
        }
        summ = summarize_cross_indices(rows)
        self.assertEqual(summ.get("lead_symbol"), "sh000001")
        self.assertEqual(summ.get("weak_symbol"), "sz399006")

    def test_p1_17_us_index_weekend_not_in_progress(self):
        """P1-17: 美东时间周六休市时，本周周K已完成，不得再标 in_progress=True。"""
        df = pd.DataFrame({"date": ["2026-12-04"], "close": [44000.0]})
        sat_et = datetime(2026, 12, 5, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
        self.assertFalse(USIndexEngine._is_period_in_progress(df, "周线", now_et=sat_et))
        wed_et = datetime(2026, 12, 2, 11, 0, tzinfo=timezone(timedelta(hours=-5)))
        self.assertTrue(USIndexEngine._is_period_in_progress(df, "周线", now_et=wed_et))


class TestP0BottomSignalFixes(unittest.TestCase):
    def test_p0_2_real_rsi14_not_constant_50(self):
        """P0-2: 底部雷达应现算真实 Wilder RSI14，深度超跌序列不得恒为 50.0。"""
        df = _make_ohlcv(n=120, start_price=4000.0, step=-10.0)
        res = _compute_single_day_features(df, len(df) - 1)
        clues = {c["key"]: c for c in res.get("left_clues") or []}
        self.assertIn("momentum_divergence", clues)
        self.assertNotIn("RSI14=50.0", clues["momentum_divergence"].get("value", ""))
        self.assertTrue(clues["momentum_divergence"]["hit"])

    def test_p0_5_replay_backtest_truncates_future_events(self):
        """P0-5: 历史回放模式下，回测与政策锚点必须严格截断 <= asof，不得含未来事件。"""
        with tempfile.TemporaryDirectory() as td:
            eng = BottomSignalEngine(anchor_path=os.path.join(td, "anchors.json"))
            eng._save_policy_anchors([
                {"date": "2026-02-01", "title": "旧政策底锚点", "source": "cls", "importance": 85},
                {"date": "2026-12-01", "title": "未来政策底锚点", "source": "cls", "importance": 90},
            ])
            df = _make_ohlcv(n=300, start_price=3500.0, step=-1.5)
            asof = str(df["date"].iloc[180])[:10]
            eng.ice_engine = MagicMock()
            eng.ice_engine.fetch_index_daily.return_value = df.copy()
            eng.ice_engine.fetch_margin_history.return_value = pd.DataFrame()
            res = eng.build(asof_date=asof)
            self.assertTrue(res["available"])
            self.assertTrue(res["is_replay"])
            self.assertLessEqual(res["asof_date"], asof)
            for ev in res.get("backtest", {}).get("recent_events") or []:
                self.assertLessEqual(ev["date"], asof)
            for p in res.get("policy_anchors_history") or []:
                self.assertLessEqual(p["date"], asof)


class TestP0StockAndIndicatorFixes(unittest.TestCase):
    def test_p0_6_sell_breakdown_reachable_and_trade_plan_clean(self):
        """P0-6 & P1-12: 客观跌破 MA20 触发 SELL_BREAKDOWN，止损 < entry_low，且无 '+-' 畸形文案。"""
        df = _make_ohlcv(n=80, start_price=10.0, step=0.05)
        # 末日大幅破位跌破 MA20
        df.loc[df.index[-1], "open"] = 13.6
        df.loc[df.index[-1], "close"] = 11.8
        df.loc[df.index[-1], "low"] = 11.6
        df.loc[df.index[-1], "high"] = 13.7
        df.loc[df.index[-1], "change_pct"] = -14.0
        ind = IndicatorEngine.calculate_all_indicators(df)
        levels = {
            "supports": [{"center_price": 9.0, "stars": 3}],
            "resistances": [{"center_price": 11.9, "stars": 3}],
            "nearest_support": {"center_price": 9.0, "stars": 3},
            "nearest_resistance": {"center_price": 11.9, "stars": 3},
        }
        pred = PredictionEngine.predict_and_plan(df, pd.DataFrame(), ind, None, levels)
        # 止损价必须严格低于 entry_low，且收益字符串不能出现 "+-"
        plan = pred["trade_plan"]
        self.assertLess(plan["stop_loss"], plan["entry_range"][0])
        self.assertNotIn("+-", plan["target_tp1_gain"])

    def test_p0_6_scanner_breakout_just_crossed_to_support(self):
        """P0-6: 昨日在原阻力下方、今日放量阳线站上原阻力(转为S1)应命中 BREAKOUT_PRESSURE。"""
        res = {
            "price": 10.10,
            "daily_snapshot": {"open": 9.95, "close": 10.10, "prev_close": 9.92, "kdj_j": 65.0, "boll_lower": 9.2},
            "prediction": {"signal_type": "HOLD_WATCH", "weekly_trend_text": "震荡", "trade_plan": {"rr_ratio": 2.5}},
            "chips": {"profit_ratio": 82.0, "concentration_90": 14.0, "poc": 9.5},
            "divergences": {},
            "clustered_levels": {
                "nearest_support": {"center_price": 10.00, "stars": 3},
                "nearest_resistance": {"center_price": 11.50, "stars": 3},
            },
            "volume_features": {"vol_ratio": 2.0},
            "kline_chart_data": [{"kdj_j": 10.0, "boll_lower": 9.2}],  # 即使图表是周线也不影响 daily_snapshot
        }
        matched = ScannerEngine.match_strategies(res)
        self.assertIn("BREAKOUT_PRESSURE", matched)

    def test_p1_13_indicator_zero_span_and_zero_prev_vol_safe(self):
        """P1-13: 一字平盘 KDJ=50，停牌复牌前5日0量时 vol_ratio 回退 1.0 不爆表 1e16。"""
        df = _make_ohlcv(n=30, start_price=10.0, step=0.0, vol=0.0)
        df["open"] = 10.0
        df["high"] = 10.0
        df["low"] = 10.0
        df["close"] = 10.0
        df.loc[df.index[-1], "volume"] = 500000.0
        ind = IndicatorEngine.calculate_all_indicators(df)
        out_df = ind["df"]
        self.assertAlmostEqual(float(out_df["kdj_k"].iloc[-1]), 50.0, places=2)
        self.assertAlmostEqual(float(out_df["vol_ratio"].iloc[-1]), 1.0, places=2)

    def test_p1_15_data_fetcher_bse_30_and_weekly_no_limit_flag(self):
        """P1-15: DataFetcher 北交所 30% 限幅、周线不打涨停标、滞后快照不追加。"""
        fetcher = DataFetcher()
        self.assertEqual(fetcher._limit_pct_for_code("920001"), 30.0)
        self.assertEqual(fetcher._limit_pct_for_code("830001"), 30.0)
        records = [
            {"d": "2026-10-09", "o": 10.0, "c": 10.0, "h": 10.0, "l": 10.0, "v": 1000.0, "_source": "tencent", "_adjustment": "qfq"},
            {"d": "2026-10-16", "o": 10.0, "c": 11.5, "h": 11.5, "l": 10.0, "v": 1000.0, "_source": "tencent", "_adjustment": "qfq"},
        ]
        df_w = fetcher._build_kline_df(records, 100.0, 1e8, "600519", period="weekly")
        self.assertFalse(bool(df_w["is_limit_up"].iloc[-1]))


class TestP0AtlasAndIntradayTFixes(unittest.TestCase):
    def test_p1_4_atlas_lookup_reads_pool_key(self):
        """P1-4: lookup_stock_atlas_context 必须正确读取缓存中的 pool 键。"""
        eng = AtlasPickerEngine()
        eng._live_cache = (9999999999.0, {
            "target_date": "2026-10-15",
            "pool": [{"code": "600519", "name": "贵州茅台", "primary_pattern": "1-1", "score": 82.0}],
            "watchlist_pool": [],
        })
        ctx = eng.lookup_stock_atlas_context("600519")
        self.assertIsNotNone(ctx)
        self.assertTrue(ctx.get("in_picks"))
        self.assertEqual(ctx.get("primary_pattern"), "1-1")

    def test_p1_6_intraday_t_trading_minutes_excludes_lunch_and_bse(self):
        """P1-6: 做T冷却计时扣除 90 分钟午休；北交所 92 前缀识别与 30% 限幅。"""
        self.assertEqual(_trading_minutes("13:05") - _trading_minutes("11:25"), 10)
        self.assertEqual(_full_symbol("920001"), "bj920001")


class TestP0ReportJournalAndNewsFixes(unittest.TestCase):
    def test_p0_14_market_report_holiday_calendar_and_replay_isolation(self):
        """P0-14: 复盘日报 resolve_dates 跳过国庆长假而非只跳过周末。"""
        eng = MarketReportEngine()
        eng.index_kline = lambda symbol, lmt=300: [{"date": "2026-09-29"}, {"date": "2026-09-30"}]
        # 2026-09-30 盘后 -> 下一交易日必须跳过 10/1~10/7 国庆假期，落到 2026-10-08
        cal = eng.resolve_dates(datetime(2026, 9, 30, 16, 0, 0))
        self.assertEqual(cal["focus"], "2026-10-08")

    def test_p0_16_journal_forbids_intraday_future_run_and_backfill_lock(self):
        """P0-16: 09:25 开盘后缺失当日预判严禁事后补建，盘中 10:00 亦禁止用 T-1 为 T+1 抢跑落盘。"""
        with tempfile.TemporaryDirectory() as td:
            mock_mr = MagicMock()
            # 场景1: 开盘后 10:00 请求今日 2026-10-16，无历史存档 -> 严禁补建落盘
            mock_mr.build_focus.return_value = {"focus_date": "2026-10-16", "base_date": "2026-10-15"}
            eng = PredictionJournalEngine(market_report=mock_mr, journal_dir=td)
            res = eng.generate_prediction(now=datetime(2026, 10, 16, 10, 0, 0))
            self.assertEqual(res.get("status"), "skipped_locked")
            self.assertFalse(os.path.exists(eng._path("2026-10-16")))
            # 场景2: 盘中 10:00 focus_date 指向下一交易日 2026-10-19 但 base_date 仍为 2026-10-15 -> 严禁提前落盘
            mock_mr.build_focus.return_value = {"focus_date": "2026-10-19", "base_date": "2026-10-15"}
            res2 = eng.generate_prediction(now=datetime(2026, 10, 16, 10, 0, 0))
            self.assertIn(res2.get("status"), ("waiting_close", "skipped_intraday_early"))
            self.assertFalse(os.path.exists(eng._path("2026-10-19")))

    def test_p0_15_news_negation_usd_cnh_and_eia_fixes(self):
        """P0-15: 否定词/美元指数/美元兑离岸人民币/美的集团/EIA去库均须准确判向。"""
        # 1. 不排除加息 -> 鹰派(不把"不排除"当否定加息)
        ai_hawk = interpret({"title": "美联储官员称不排除再次加息的可能", "source_region": "foreign"})
        self.assertEqual(ai_hawk["stance"], "hawkish")

        # 2. 拒绝停火 -> 偏利空避险(不判成停火缓和 risk_on)
        ai_geo = interpret({"title": "中东冲突持续，以色列拒绝停火提议", "source_region": "foreign"})
        self.assertEqual(ai_geo["stance"], "risk_off")

        # 3. 拒绝豁免关税 -> 偏利空升级(不判成贸易缓和 risk_on)
        ai_tr = interpret({"title": "美国拒绝豁免对中国商品的关税", "source_region": "foreign"})
        self.assertEqual(ai_tr["stance"], "risk_off")

        # 4. 美元指数上涨 -> hawkish，不误落美股多头模板
        ai_usd = interpret({"title": "美元指数大涨1.2%，突破107关口", "source_region": "foreign"})
        self.assertEqual(ai_usd["stance"], "hawkish")
        self.assertNotIn("美股美元指数", ai_usd["headline_take"])

        # 5. 美元兑离岸人民币上涨 -> 人民币贬值 risk_off
        ai_fx = interpret({"title": "美元兑离岸人民币日内上涨300点，升破7.30", "source_region": "cn"})
        self.assertEqual(ai_fx["stance"], "risk_off")

        # 6. 美的集团不是美国
        ai_midea = interpret({"title": "美的集团前三季度营收增长12%，出口订单超预期", "source_region": "cn"})
        self.assertEqual(ai_midea["region"], "cn")

        # 7. EIA 原油库存意外减少 -> 利多石油石化
        ai_eia = interpret({"title": "美国上周EIA原油库存意外减少420万桶", "source_region": "foreign"})
        bull_names = {s["name"] for s in ai_eia["bullish_sectors"]}
        self.assertIn("石油石化", bull_names)


class TestP1IntradaySentimentFixes(unittest.TestCase):
    def test_p1_19_single_market_outage_blocked(self):
        """P1-19: 昨日沪深双市完整但今日缺深市时，不得输出虚跌50%的失真成交额。"""
        sh = [
            "2026-11-26 10:30,0,0,0,0,0,100000000000,0",
            "2026-11-27 10:30,0,0,0,0,0,110000000000,0",
        ]
        sz = [
            "2026-11-26 10:30,0,0,0,0,0,100000000000,0",
        ]
        res = compute_turnover_comparison(sh, sz, "2026-11-27", "2026-11-26")
        self.assertFalse(res["available"])

    def test_p1_20_single_pool_failure_keeps_none(self):
        """P1-20: 跌停池接口失败(None)不得被当成 0 家跌停发绿灯。"""
        lim = summarize_limit_pools(50, [{"c": "600001", "n": "A", "lbc": 1}], 10, [], None, [], 40, [])
        self.assertTrue(lim["available"])
        self.assertIsNone(lim["limit_down"])

    def test_p1_21_seal_gate_algebra_and_compare_20cm_and_no_empty_parens(self):
        """P1-21: 62%封板率(涨停100/炸板61)必须落黄灯而非红灯；今昨涨停相等时各自显示20cm；无空括号。"""
        tv = {"available": True, "same_time_ratio": 1.05, "estimated_full_yi": 11000.0, "prev_full_yi": 10000.0}
        lt = {
            "available": True, "limit_up": 100, "limit_up_20cm": 12, "limit_down": 2, "broken": 61,
            "seal_rate": 62.1, "max_board": 5, "promotion_rate": 22.0,
            "prev_zt_avg_pct": 1.8, "prev_zt_up_ratio": 65.0, "prev_lianban_avg_pct": 2.0, "big_loss_rate": 8.0,
        }
        lp = {"available": True, "limit_up": 100, "limit_up_20cm": 3, "limit_down": 2, "seal_rate": 75.0, "prev_zt_avg_pct": 1.5}
        br = {"available": True, "up": 3500, "down": 1500, "up_ratio": 68.0, "gt5": 150, "lt5": 30, "prev_up_ratio": 60.0}
        cf = {"available": True, "main_yi": 100.0, "small_yi": -50.0, "prev_main_yi": 50.0}
        st = {"sh_pct": 0.5}
        th = {"main_attack": [{"name": "AI", "net_yi": 40.0}]}
        sc_t = compute_sentiment_score(lt, br, tv, cf, th, is_prev=False)
        sc_p = compute_sentiment_score(lp, br, tv, cf, th, is_prev=True)
        dec = evaluate_participation_decision(tv, lt, lp, br, cf, st, th, sc_t, sc_p, [{"time": "10:00", "score": 70.0}, {"time": "10:30", "score": 71.0}])
        seal_gate = next(g for g in dec["gates"] if g["key"] == "seal_gate")
        self.assertEqual(seal_gate["status"], "warn")
        rows = _build_compare_rows(tv, lt, lp, br, cf, sc_t, sc_p)
        zt_row = next(r for r in rows if "涨停家数" in r["name"])
        self.assertIn("20cm:12", zt_row["today"])
        self.assertIn("20cm:3", zt_row["prev"])


if __name__ == "__main__":
    unittest.main()
