"""
机构资金建仓/出逃警示引擎 (SmartMoneyEngine) 离线回归测试。
覆盖：6 级行为状态判定、龙虎榜机构榜聚合、大宗交易机构折溢价、历史回放 <= asof_date 截断、自选盯盘联动。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from smart_money_engine import (
    SmartMoneyEngine,
    aggregate_core_market_flow,
    aggregate_market_org_leaderboard,
    evaluate_smart_money_state,
)
from watchlist_engine import WatchlistEngine


def _make_kline_rows(n: int = 130, start: float = 10.0, step: float = 0.05, last_upper_shadow: bool = False) -> list:
    dates = pd.bdate_range("2026-05-01", periods=n).strftime("%Y-%m-%d").tolist()
    rows = []
    for i, d in enumerate(dates):
        c = round(start + i * step, 2)
        o = round(c * 0.995, 2)
        h = round(c * 1.01, 2)
        l = round(c * 0.99, 2)
        v = 1_000_000.0
        if last_upper_shadow and i >= n - 2:
            o = c + 0.05
            h = round(c * 1.08, 2)
            l = round(c * 0.99, 2)
            v = 2_200_000.0
        rows.append({"date": d, "open": o, "close": c, "high": h, "low": l, "volume": v})
    return rows


def _make_flow_rows(dates: list, main_wan_seq: list, retail_wan_seq: list, total_wan: float = 50000.0) -> list:
    rows = []
    for d, m, r in zip(dates, main_wan_seq, retail_wan_seq):
        rows.append({
            "date": d,
            "main_net_wan": float(m),
            "super_net_wan": float(m) * 0.65,
            "large_net_wan": float(m) * 0.35,
            "retail_net_wan": float(r),
            "total_amt_wan": float(total_wan),
            "main_ratio_pct": float(m) / float(total_wan) * 100.0,
        })
    return rows


class TestSmartMoneyClassification(unittest.TestCase):
    def test_heavy_exit_at_high_level_with_lhb_sell(self):
        kl = _make_kline_rows(130, start=10.0, step=0.08, last_upper_shadow=True)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(
            dates,
            main_wan_seq=[-500, -800, -1200, -2500, -3200, -3500, -4000, -4200, -4500, -5000],
            retail_wan_seq=[300, 600, 900, 1800, 2200, 2500, 3000, 3100, 3400, 3800],
            total_wan=60000.0,
        )
        lhb = [{"date": dates[-1], "net_buy_wan": -4800.0, "buy_times": 1, "sell_times": 4}]
        res = evaluate_smart_money_state("300750", flows, kline_rows=kl, lhb_rows=lhb)
        self.assertTrue(res["available"])
        self.assertEqual(res["state"], "HEAVY_EXIT")
        self.assertEqual(res["alert_level"], "danger")
        self.assertLess(res["score"], -40.0)

    def test_distribution_warn_on_rising_price_with_outflow(self):
        kl = _make_kline_rows(130, start=10.0, step=0.06, last_upper_shadow=False)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(
            dates,
            main_wan_seq=[200, 100, -200, -400, -600, -1300, -1400, -1500, -1600, -1500],
            retail_wan_seq=[-100, 0, 100, 200, 400, 900, 1000, 1100, 1200, 1100],
            total_wan=60000.0,
        )
        res = evaluate_smart_money_state("600519", flows, kline_rows=kl)
        self.assertTrue(res["available"])
        self.assertEqual(res["state"], "DISTRIBUTION_WARN")
        self.assertEqual(res["alert_level"], "warn")

    def test_accum_confirmed_at_mid_low_with_inflow_and_lhb(self):
        kl = _make_kline_rows(130, start=20.0, step=-0.05)
        # 末几日放量小幅企稳回升，处于低位
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(
            dates,
            main_wan_seq=[500, 800, 1000, 1500, 2200, 2800, 3200, 3500, 4100, 4600],
            retail_wan_seq=[-300, -400, -600, -900, -1400, -1800, -2100, -2500, -2900, -3200],
            total_wan=60000.0,
        )
        lhb = [{"date": dates[-1], "net_buy_wan": 5200.0, "buy_times": 3, "sell_times": 0}]
        res = evaluate_smart_money_state("002594", flows, kline_rows=kl, lhb_rows=lhb)
        self.assertTrue(res["available"])
        self.assertEqual(res["state"], "ACCUM_CONFIRMED")
        self.assertEqual(res["alert_level"], "bull")
        self.assertGreater(res["score"], 35.0)

    def test_stealth_accum_at_low_level(self):
        kl = _make_kline_rows(130, start=20.0, step=-0.06)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(
            dates,
            main_wan_seq=[100, 200, 150, 300, 400, 350, 420, 380, 450, 500],
            retail_wan_seq=[-100, -150, -120, -200, -250, -200, -300, -220, -280, -310],
            total_wan=40000.0,
        )
        blk = [{"date": dates[-1], "deal_amt_wan": 2200.0, "premium_pct": 1.2, "buyer": "机构专用", "seller": "营业部"}]
        res = evaluate_smart_money_state("000001", flows, kline_rows=kl, block_rows=blk)
        self.assertTrue(res["available"])
        self.assertIn(res["state"], ("STEALTH_ACCUM", "ACCUM_CONFIRMED"))

    def test_wash_out_and_neutral(self):
        kl = _make_kline_rows(130, start=10.0, step=0.05)
        # 构造前段上涨后近5日小幅回调但仍在 MA20 之上
        for i in range(-5, 0):
            kl[i]["close"] = round(kl[-6]["close"] * (1.0 - 0.004 * (6 + i)), 2)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(dates, [50] * 5 + [-100, -50, 80, -60, 40], [-50] * 10, total_wan=50000.0)
        res = evaluate_smart_money_state("600036", flows, kline_rows=kl)
        self.assertTrue(res["available"])
        self.assertIn(res["state"], ("WASH_OUT", "NEUTRAL"))

    def test_replay_truncates_future_data(self):
        kl = _make_kline_rows(130, start=20.0, step=-0.04)
        asof = kl[100]["date"]
        future_d = kl[120]["date"]
        flows = _make_flow_rows(
            [r["date"] for r in kl[90:125]],
            [300] * 11 + [-9000] * 24,  # 未来暴跌砸盘出逃不得污染 asof
            [-200] * 11 + [8000] * 24,
            total_wan=40000.0,
        )
        lhb = [{"date": future_d, "net_buy_wan": -12000.0, "buy_times": 0, "sell_times": 5}]
        res = evaluate_smart_money_state("600519", flows, kline_rows=kl, lhb_rows=lhb, asof_date=asof)
        self.assertTrue(res["is_replay"])
        self.assertLessEqual(res["asof_date"], asof)
        self.assertNotEqual(res["state"], "HEAVY_EXIT")
        self.assertEqual(len(res["lhb_records"]), 0)

    def test_heavy_outflow_low_pos_never_triggers_stealth_accum(self):
        # 构造低位暴跌 + 主力大额净流出 + OBV 底背离场景，禁止误判为 STEALTH_ACCUM
        kl = _make_kline_rows(130, start=20.0, step=-0.03)
        # 末5日明显下挫
        for i in range(-5, 0):
            kl[i]["close"] = round(kl[-6]["close"] * (1.0 - 0.025 * (6 + i)), 2)
            kl[i]["low"] = round(kl[i]["close"] * 0.96, 2)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(
            dates,
            main_wan_seq=[100, 200, 150, 50, -200, -1500, -1800, -2000, -2200, -2500],
            retail_wan_seq=[-50] * 10,
            total_wan=30000.0,
        )
        res = evaluate_smart_money_state("300308", flows, kline_rows=kl)
        self.assertTrue(res["available"])
        self.assertNotEqual(res["state"], "STEALTH_ACCUM")
        self.assertIn(res["state"], ("DISTRIBUTION_WARN", "HEAVY_EXIT"))


class TestMarketOrgLeaderboardAndWatchlist(unittest.TestCase):
    def test_aggregate_market_org_leaderboard(self):
        raw = [
            {"SECURITY_CODE": "300750", "SECURITY_NAME_ABBR": "宁德时代", "TRADE_DATE": "2026-12-04 00:00:00",
             "NET_BUY_AMT": 150000000, "BUY_AMT": 200000000, "SELL_AMT": 50000000, "BUY_TIMES": 3, "SELL_TIMES": 1, "CLOSE_PRICE": 250.0, "CHANGE_RATE": 6.5},
            {"SECURITY_CODE": "300308", "SECURITY_NAME_ABBR": "中际旭创", "TRADE_DATE": "2026-12-04 00:00:00",
             "NET_BUY_AMT": -90000000, "BUY_AMT": 10000000, "SELL_AMT": 100000000, "BUY_TIMES": 1, "SELL_TIMES": 3, "CLOSE_PRICE": 130.0, "CHANGE_RATE": -4.2},
            {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "贵州茅台", "TRADE_DATE": "2026-12-05 00:00:00",
             "NET_BUY_AMT": 80000000, "BUY_AMT": 80000000, "SELL_AMT": 0, "BUY_TIMES": 2, "SELL_TIMES": 0, "CLOSE_PRICE": 1520.0, "CHANGE_RATE": 2.1},
        ]
        lb = aggregate_market_org_leaderboard(raw, target_date="2026-12-04")
        self.assertTrue(lb["available"])
        self.assertEqual(lb["trade_date"], "2026-12-04")
        self.assertEqual(lb["org_buy_top"][0]["code"], "300750")
        self.assertEqual(lb["org_sell_top"][0]["code"], "300308")
        self.assertAlmostEqual(lb["total_org_net_yi"], 0.6, places=2)

    def test_lhb_deduplicates_same_stock_same_day_and_splits_single_day(self):
        raw = [
            # 同股同日两条：一条单日 + 一条三日累计，优先保留单日且绝不重复累加
            {"SECURITY_CODE": "002226", "SECURITY_NAME_ABBR": "江南化工", "TRADE_DATE": "2026-12-04 00:00:00",
             "NET_BUY_AMT": -150000000, "BUY_AMT": 20000000, "SELL_AMT": 170000000, "BUY_TIMES": 1, "SELL_TIMES": 3,
             "CLOSE_PRICE": 6.5, "CHANGE_RATE": 10.0, "EXPLANATION": "日涨幅偏离值达到7%的前5只证券"},
            {"SECURITY_CODE": "002226", "SECURITY_NAME_ABBR": "江南化工", "TRADE_DATE": "2026-12-04 00:00:00",
             "NET_BUY_AMT": -200000000, "BUY_AMT": 30000000, "SELL_AMT": 230000000, "BUY_TIMES": 1, "SELL_TIMES": 4,
             "CLOSE_PRICE": 6.5, "CHANGE_RATE": 10.0, "EXPLANATION": "连续三个交易日内，涨幅偏离值累计达到20%的证券"},
            # 另一只纯三日累计净买入
            {"SECURITY_CODE": "688489", "SECURITY_NAME_ABBR": "三未信安", "TRADE_DATE": "2026-12-04 00:00:00",
             "NET_BUY_AMT": 300000000, "BUY_AMT": 500000000, "SELL_AMT": 200000000, "BUY_TIMES": 2, "SELL_TIMES": 2,
             "CLOSE_PRICE": 49.6, "CHANGE_RATE": 20.0, "EXPLANATION": "连续10个交易日内收盘价格涨幅偏离值累计达到100%的证券"},
        ]
        lb = aggregate_market_org_leaderboard(raw, target_date="2026-12-04")
        self.assertTrue(lb["available"])
        self.assertEqual(lb["buy_count"], 1)
        self.assertEqual(lb["sell_count"], 1)
        # 全量去重净额: (-1.5亿 + 3.0亿) = +1.5亿（若未去重会变成 -0.5亿）
        self.assertAlmostEqual(lb["total_org_net_yi"], 1.5, places=2)
        # 纯单日异动净额: 仅 002226 的 -1.5亿
        self.assertAlmostEqual(lb["single_day_org_net_yi"], -1.5, places=2)
        self.assertEqual(lb["single_day_sell_count"], 1)
        self.assertEqual(lb["multi_day_count"], 1)

        # 个股评估同日两条 LHB 也不得重复累加
        kl = _make_kline_rows(130, start=10.0, step=0.05)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(dates, [100] * 10, [-50] * 10, total_wan=40000.0)
        lhb = [
            {"date": dates[-1], "net_buy_wan": -15000.0, "buy_times": 1, "sell_times": 3, "reason": "日涨幅偏离值达到7%"},
            {"date": dates[-1], "net_buy_wan": -20000.0, "buy_times": 1, "sell_times": 4, "reason": "连续三个交易日涨幅偏离值累计达到20%"},
        ]
        res = evaluate_smart_money_state("002226", flows, kline_rows=kl, lhb_rows=lhb)
        self.assertAlmostEqual(res["metrics"]["lhb_org_net_30d_wan"], -15000.0, places=1)
        self.assertEqual(len(res["lhb_records"]), 1)

    def test_aggregate_core_market_flow_45_exit_and_broad_accum(self):
        # 构造类似 2026-11-27 全线抢筹 vs 2026-12-04 日内45°放量单边出逃
        stock_flows = []
        for idx in range(20):
            # 前2名权重 12-04 仍大幅拉升护盘，其余18名普遍大额净流出
            dec4_main = 350000.0 if idx < 2 else -55000.0
            stock_flows.append({
                "code": f"{600000 + idx}",
                "name": f"样本{idx}",
                "flows": [
                    {"date": "2026-11-27", "main_net_wan": 65000.0, "super_net_wan": 52000.0, "retail_net_wan": -3000.0, "total_amt_wan": 300000.0, "change_pct": 10.0},
                    {"date": "2026-12-04", "main_net_wan": dec4_main, "super_net_wan": dec4_main * 0.8, "retail_net_wan": 1000.0, "total_amt_wan": 400000.0, "change_pct": 8.0 if idx < 2 else -4.5},
                    {"date": "2026-12-07", "main_net_wan": 999999.0, "super_net_wan": 999999.0, "retail_net_wan": 0.0, "total_amt_wan": 100000.0, "change_pct": 5.0},  # 未来日不得泄漏
                ],
            })
        # 12-04 上证 30m 阶梯 45° 下砸至最低点收盘
        bars_1204 = {
            "sh000001": [
                {"date": "2026-12-04 10:00:00", "open": 3685.0, "high": 3686.0, "low": 3665.0, "close": 3672.0},
                {"date": "2026-12-04 10:30:00", "open": 3672.0, "high": 3675.0, "low": 3664.0, "close": 3665.0},
                {"date": "2026-12-04 11:00:00", "open": 3665.0, "high": 3665.0, "low": 3632.0, "close": 3637.0},
                {"date": "2026-12-04 13:30:00", "open": 3638.0, "high": 3639.0, "low": 3612.0, "close": 3618.0},
                {"date": "2026-12-04 15:00:00", "open": 3618.0, "high": 3622.0, "low": 3607.0, "close": 3610.0},
            ]
        }

        res_1127 = aggregate_core_market_flow(stock_flows, target_date="2026-11-27")
        self.assertTrue(res_1127["available"])
        self.assertEqual(res_1127["trade_date"], "2026-11-27")
        self.assertEqual(res_1127["market_state"], "BROAD_ACCUM")
        self.assertGreater(res_1127["main_net_yi"], 100.0)
        self.assertEqual(res_1127["inflow_count"], 20)

        res_1204 = aggregate_core_market_flow(stock_flows, target_date="2026-12-04", index_bars=bars_1204)
        self.assertTrue(res_1204["available"])
        self.assertEqual(res_1204["trade_date"], "2026-12-04")
        self.assertTrue(res_1204["intraday_shape"]["slope_45_exit"])
        self.assertEqual(res_1204["market_state"], "UNILATERAL_EXIT")
        self.assertLess(res_1204["median_main_wan"], -50000.0)
        self.assertEqual(len(res_1204["daily_series"]), 2)  # 未来日 12-07 已被严格截断

    def test_watchlist_attaches_smart_money_summary(self):
        with tempfile.TemporaryDirectory() as td:
            sm = MagicMock()
            sm.get_watchlist_badge.side_effect = lambda c: {
                "available": True,
                "state": "HEAVY_EXIT" if c == "300750" else "ACCUM_CONFIRMED",
                "state_label": "🚨 机构大幅出逃" if c == "300750" else "🟢 明确建仓 / 机构扫货",
                "alert_level": "danger" if c == "300750" else "bull",
                "score": -60.0 if c == "300750" else 55.0,
            }
            wl = WatchlistEngine(store_path=os.path.join(td, "wl.json"), smart_money_engine=sm)
            wl.upsert_item({"code": "300750", "name": "宁德时代"})
            wl.upsert_item({"code": "600519", "name": "贵州茅台"})
            wl._fetch_quotes_batch = MagicMock(return_value={
                "300750": {"code": "300750", "name": "宁德时代", "price": 240.0, "pct": -3.0, "low": 238.0, "amount_yi": 50.0},
                "600519": {"code": "600519", "name": "贵州茅台", "price": 1520.0, "pct": 2.1, "low": 1500.0, "amount_yi": 60.0},
            })
            res = wl.list_items(with_quotes=True)
            self.assertEqual(res["alert_summary"]["org_exit_count"], 1)
            self.assertEqual(res["alert_summary"]["org_accum_count"], 1)
            it_exit = next(x for x in res["items"] if x["code"] == "300750")
            self.assertEqual(it_exit["smart_money"]["state"], "HEAVY_EXIT")


if __name__ == "__main__":
    unittest.main()

