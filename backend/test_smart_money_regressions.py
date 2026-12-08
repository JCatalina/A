"""
机构资金建仓/出逃警示引擎 (SmartMoneyEngine) 离线回归测试。
覆盖：6 级行为状态判定、龙虎榜机构榜聚合、大宗交易机构折溢价、历史回放 <= asof_date 截断、自选盯盘联动。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from smart_money_engine import (
    SmartMoneyEngine,
    aggregate_core_market_flow,
    aggregate_market_org_leaderboard,
    evaluate_smart_money_state,
    merge_ths_industry_pages,
    parse_ths_industry_flow_html,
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

    def test_intraday_realtime_core_flow_merges_today_bar(self):
        # 模拟 2026-12-07 13:05 盘中交易时段：历史接口仅到 12-04，盘中实时榜单返回 12-07 数据
        fake_now = datetime(2026, 12, 7, 13, 5, 0)
        df_mock = MagicMock()
        df_mock.get_stock_list.return_value = [
            {"code": "300308", "name": "中际旭创"},
            {"code": "688795", "name": "摩尔线程"},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            eng = SmartMoneyEngine(
                df_mock,
                ths_store_path=os.path.join(tmpdir, "ths.json"),
                em_store_path=os.path.join(tmpdir, "em.json"),
                intraday_dir=os.path.join(tmpdir, "intraday"),
            )
            eng.fetch_ths_full_market_flow = MagicMock(return_value={"available": False})
            eng._fetch_index_30m_bars = MagicMock(return_value=[])
            eng._fetch_stock_history_flow_only = MagicMock(side_effect=lambda code, days=20, asof_date=None: [
                {"date": "2026-12-04", "main_net_wan": -10000.0, "super_net_wan": -8000.0, "retail_net_wan": 2000.0, "total_amt_wan": 200000.0, "change_pct": -5.0}
            ])
            eng._fetch_realtime_market_map = MagicMock(return_value=("2026-12-07", {
                "688795": {"code": "688795", "name": "摩尔线程", "date": "2026-12-07", "close": 285.0, "change_pct": 4.5, "main_net_wan": 350000.0, "super_net_wan": 340000.0, "large_net_wan": 10000.0, "retail_net_wan": 0.0, "total_amt_wan": 840000.0, "main_ratio_pct": 41.7, "is_realtime": True},
                "300308": {"code": "300308", "name": "中际旭创", "date": "2026-12-07", "close": 415.0, "change_pct": -5.6, "main_net_wan": -89000.0, "super_net_wan": -85000.0, "large_net_wan": -4000.0, "retail_net_wan": 0.0, "total_amt_wan": 950000.0, "main_ratio_pct": -9.4, "is_realtime": True},
            }))
            with patch("smart_money_engine.now_cn", return_value=fake_now):
                res = eng.get_market_core_flow(limit=240, force=True)
        self.assertTrue(res["available"])
        self.assertTrue(res["is_realtime"])
        self.assertEqual(res["trade_date"], "2026-12-07")
        self.assertEqual(res["realtime_time"], "13:05:00")
        self.assertEqual([x["date"] for x in res["daily_series"]], ["2026-12-04", "2026-12-07"])
        self.assertEqual(res["top_inflow"][0]["code"], "688795")
        self.assertEqual(res["top_outflow"][0]["code"], "300308")

    def test_ths_90_industries_override_sina_positive_bias(self):
        html_desc = """
        <table><thead><tr><th>序号</th><th>行业</th><th>行业指数</th><th>涨跌幅</th><th>流入资金(亿)</th><th>流出资金(亿)</th><th>净额(亿)</th><th>公司家数</th></tr></thead>
        <tbody>
            <tr><td>1</td><td>白酒</td><td>2191.94</td><td>4.29%</td><td>100.68</td><td>77.20</td><td>23.48</td><td>19</td></tr>
            <tr><td>2</td><td>通信设备</td><td>12000.0</td><td>-3.58%</td><td>200.00</td><td>259.99</td><td>-59.99</td><td>85</td></tr>
        </tbody></table>
        """
        html_asc = """
        <table><thead><tr><th>序号</th><th>行业</th><th>行业指数</th><th>涨跌幅</th><th>流入资金(亿)</th><th>流出资金(亿)</th><th>净额(亿)</th><th>公司家数</th></tr></thead>
        <tbody>
            <tr><td>1</td><td>通信设备</td><td>12000.0</td><td>-3.58%</td><td>200.00</td><td>259.99</td><td>-59.99</td><td>85</td></tr>
            <tr><td>2</td><td>元件</td><td>9000.0</td><td>-4.79%</td><td>100.00</td><td>303.10</td><td>-203.10</td><td>62</td></tr>
        </tbody></table>
        """
        p1 = parse_ths_industry_flow_html(html_desc)
        p2 = parse_ths_industry_flow_html(html_asc)
        merged = merge_ths_industry_pages([p1, p2], trade_date="2026-12-07")
        self.assertTrue(merged["available"])
        self.assertEqual(merged["total_industries"], 3)  # 通信设备已去重
        self.assertAlmostEqual(merged["total_net_yi"], -239.61, places=2)
        self.assertEqual(merged["top_inflow_industries"][0]["name"], "白酒")
        self.assertEqual(merged["top_outflow_industries"][0]["name"], "元件")

        # 即使新浪 240 热门股受偏置显示 +96.4 亿，合入同花顺 -239.61 亿后主判定仍必须为大幅净流出
        stock_flows = [
            {
                "code": f"{600000 + i}",
                "name": f"热门{i}",
                "flows": [
                    {"date": "2026-12-07", "main_net_wan": 48200.0 if i < 12 else -10000.0, "super_net_wan": 40000.0, "retail_net_wan": -5000.0, "total_amt_wan": 300000.0, "change_pct": -1.73}
                ],
            }
            for i in range(20)
        ]
        res = aggregate_core_market_flow(stock_flows, target_date="2026-12-07", ths_history={"2026-12-07": merged})
        self.assertEqual(res["primary_source"], "ths_full")
        self.assertEqual(res["market_state"], "UNILATERAL_EXIT")
        self.assertEqual(res["market_alert_level"], "danger")
        self.assertAlmostEqual(res["ths_flow"]["total_net_yi"], -239.61, places=2)
        self.assertEqual(res["daily_series"][-1]["net_source"], "ths_full")
        self.assertAlmostEqual(res["daily_series"][-1]["display_net_yi"], -239.61, places=2)

    def test_ths_postclose_lock_and_em_history_merge(self):
        with tempfile.TemporaryDirectory() as td:
            store_p = os.path.join(td, "ths_hist.json")
            em_store = os.path.join(td, "em_hist.json")
            intraday_dir = os.path.join(td, "intraday")
            os.makedirs(intraday_dir, exist_ok=True)
            import json
            with open(os.path.join(intraday_dir, "prev_close_2026-11-27.json"), "w", encoding="utf-8") as fh:
                json.dump({"capital_flow": {"main_yi": 1076.73, "super_yi": 892.98, "small_yi": -396.99}}, fh)

            eng = SmartMoneyEngine(ths_store_path=store_p, em_store_path=em_store, intraday_dir=intraday_dir)
            locked_rec = {
                "available": True,
                "trade_date": "2026-12-07",
                "total_industries": 90,
                "total_stocks": 5666,
                "total_in_yi": 4793.94,
                "total_out_yi": 5033.5,
                "total_net_yi": -239.61,
                "inflow_industries": 42,
                "outflow_industries": 48,
                "is_final_close": True,
                "closed_at": "2026-12-07 15:10:00",
            }
            eng._save_ths_history_day(locked_rec, allow_overwrite_locked=True)
            eng._save_ths_history_day({**locked_rec, "total_net_yi": 0.0, "is_final_close": False}, allow_overwrite_locked=False)
            self.assertAlmostEqual(eng.get_ths_flow_history(days=10)[0]["total_net_yi"], -239.61, places=2)

            # 次日盘前 (09:05) 调用不得触网覆写昨日锁定记录
            eng._get_text = MagicMock(side_effect=AssertionError("盘前不应触网覆盖昨日已锁定历史"))
            with patch("smart_money_engine.now_cn", return_value=datetime(2026, 12, 8, 9, 5, 0)):
                pre_res = eng.fetch_ths_full_market_flow(force=True)
            self.assertAlmostEqual(pre_res["total_net_yi"], -239.61, places=2)

            # 验证东财已有存档加载与 push2his 补拉合并
            em_map = eng._load_em_history()
            self.assertAlmostEqual(em_map["2026-11-27"]["main_yi"], 1076.73, places=2)
            eng._get_json = MagicMock(return_value={
                "data": {"klines": ["2026-12-04,-45100000000.0,32000000000.0,13100000000.0,-20000000000.0,-25100000000.0"]}
            })
            sync_res = eng.sync_eastmoney_market_history(force=True)
            self.assertTrue(sync_res["synced"])
            em_map2 = eng._load_em_history()
            self.assertAlmostEqual(em_map2["2026-12-04"]["main_yi"], -451.0, places=2)
            self.assertAlmostEqual(em_map2["2026-11-27"]["main_yi"], 1076.73, places=2)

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




class TestSmartMoneyAuditFixesV491(unittest.TestCase):
    def test_archive_postclose_returns_scheduler_contract_and_rejects_partial_ths(self):
        with tempfile.TemporaryDirectory() as td:
            eng = SmartMoneyEngine(ths_store_path=os.path.join(td, "ths.json"), em_store_path=os.path.join(td, "em.json"))
            # 模拟仅 1 页 50 行业（另一页断连）——不得锁盘
            half_rows = [
                f"<tr><td>{i}</td><td>行业{i}</td><td>1000</td><td>1.0%</td><td>10.0</td><td>5.0</td><td>5.0</td><td>20</td></tr>"
                for i in range(1, 51)
            ]
            html_one_page = "<table><thead><tr><th>序号</th><th>行业</th><th>指数</th><th>涨跌幅</th><th>流入资金</th><th>流出资金</th><th>净额</th><th>公司家数</th></tr></thead><tbody>" + "".join(half_rows) + "</tbody></table>"
            eng._get_text = MagicMock(side_effect=[html_one_page, None])
            with patch("smart_money_engine.now_cn", return_value=datetime(2026, 12, 7, 15, 12, 0)):
                bad_res = eng.archive_postclose_market_flow(force=True)
            self.assertFalse(bad_res["archived"])
            self.assertFalse(bad_res["available"])
            self.assertEqual(eng._load_ths_history(), {})

            # 模拟完整双页 90 行业 —— 返回 archived & available & is_final_close 契约
            page1_rows = [
                f"<tr><td>{i}</td><td>行业{i}</td><td>1000</td><td>1.0%</td><td>10.0</td><td>12.0</td><td>-2.0</td><td>60</td></tr>"
                for i in range(1, 51)
            ]
            page2_rows = [
                f"<tr><td>{i}</td><td>行业{i + 40}</td><td>1000</td><td>-1.0%</td><td>10.0</td><td>12.0</td><td>-2.0</td><td>60</td></tr>"
                for i in range(1, 51)
            ]
            h1 = "<table><thead><tr><th>序号</th><th>行业</th><th>指数</th><th>涨跌幅</th><th>流入资金</th><th>流出资金</th><th>净额</th><th>公司家数</th></tr></thead><tbody>" + "".join(page1_rows) + "</tbody></table>"
            h2 = "<table><thead><tr><th>序号</th><th>行业</th><th>指数</th><th>涨跌幅</th><th>流入资金</th><th>流出资金</th><th>净额</th><th>公司家数</th></tr></thead><tbody>" + "".join(page2_rows) + "</tbody></table>"
            eng._get_text = MagicMock(side_effect=[h1, h2])
            with patch("smart_money_engine.now_cn", return_value=datetime(2026, 12, 7, 15, 15, 0)):
                ok_res = eng.archive_postclose_market_flow(force=True)
            self.assertTrue(ok_res["archived"])
            self.assertTrue(ok_res["available"])
            self.assertTrue(ok_res["is_final_close"])
            self.assertAlmostEqual(ok_res["total_net_yi"], -180.0, places=2)

    def test_realtime_market_map_does_not_leak_medium_or_retail_into_main_net(self):
        eng = SmartMoneyEngine()
        # 情况1: 仅返回 r0_net 与 netamount（无 r1/r2/r3），main_net 应保守取 r0_net，不得取 netamount
        # 情况2: 同时返回 r0_net 与 r1_net，main_net 精确等于 r0_net + r1_net
        eng._get_json = MagicMock(side_effect=[
            [
                {"symbol": "sz300308", "name": "中际旭创", "r0_net": "-50000000", "netamount": "80000000", "amount": "1000000000", "trade": "120.0", "changeratio": "-0.03"},
                {"symbol": "sh600519", "name": "贵州茅台", "r0_net": "30000000", "r1_net": "20000000", "r3_net": "-40000000", "netamount": "10000000", "amount": "1000000000", "trade": "1500.0", "changeratio": "0.02"},
            ],
            [],
        ])
        with patch("smart_money_engine.now_cn", return_value=datetime(2026, 12, 7, 10, 30, 0)):
            td, rt_map = eng._fetch_realtime_market_map(max_items=80, force=True)
        self.assertEqual(td, "2026-12-07")
        self.assertAlmostEqual(rt_map["300308"]["main_net_wan"], -5000.0, places=1)
        self.assertIsNone(rt_map["300308"]["retail_net_wan"])
        self.assertAlmostEqual(rt_map["600519"]["main_net_wan"], 5000.0, places=1)
        self.assertAlmostEqual(rt_map["600519"]["retail_net_wan"], -4000.0, places=1)

    def test_intraday_kline_shape_path_efficiency_high_beta_and_divergence(self):
        from smart_money_engine import _detect_intraday_kline_shape

        # 1) 创业板 -1.1% 未达高波动 -1.6% 阈值 -> 不应误判 45° 出逃
        cyb_mild = {
            "sz399006": [
                {"date": "2026-12-04 10:00:00", "open": 2000.0, "high": 2002.0, "low": 1992.0, "close": 1995.0},
                {"date": "2026-12-04 10:30:00", "open": 1995.0, "high": 1996.0, "low": 1988.0, "close": 1990.0},
                {"date": "2026-12-04 11:00:00", "open": 1990.0, "high": 1991.0, "low": 1982.0, "close": 1984.0},
                {"date": "2026-12-04 15:00:00", "open": 1984.0, "high": 1985.0, "low": 1977.0, "close": 1978.0},
            ]
        }
        sh1 = _detect_intraday_kline_shape(cyb_mild, "2026-12-04")
        self.assertFalse(sh1["slope_45_exit"])

        # 2) 上证单边抢筹 + 创业板单边下砸 -> 应判 divergent，不得一票否决成 slope_45_exit
        div_bars = {
            "sh000001": [
                {"date": "2026-12-04 10:00:00", "open": 3300.0, "high": 3315.0, "low": 3299.0, "close": 3312.0},
                {"date": "2026-12-04 10:30:00", "open": 3312.0, "high": 3328.0, "low": 3311.0, "close": 3325.0},
                {"date": "2026-12-04 11:00:00", "open": 3325.0, "high": 3340.0, "low": 3324.0, "close": 3338.0},
                {"date": "2026-12-04 15:00:00", "open": 3338.0, "high": 3355.0, "low": 3337.0, "close": 3352.0},
            ],
            "sz399006": [
                {"date": "2026-12-04 10:00:00", "open": 2000.0, "high": 2001.0, "low": 1980.0, "close": 1984.0},
                {"date": "2026-12-04 10:30:00", "open": 1984.0, "high": 1985.0, "low": 1965.0, "close": 1968.0},
                {"date": "2026-12-04 11:00:00", "open": 1968.0, "high": 1970.0, "low": 1950.0, "close": 1952.0},
                {"date": "2026-12-04 15:00:00", "open": 1952.0, "high": 1953.0, "low": 1938.0, "close": 1940.0},
            ],
        }
        sh2 = _detect_intraday_kline_shape(div_bars, "2026-12-04")
        self.assertEqual(sh2["shape"], "divergent")
        self.assertFalse(sh2["slope_45_exit"])
        self.assertFalse(sh2["slope_45_rally"])

    def test_archive_only_replay_em_flow_contract_and_even_median(self):
        # 即使新浪 240 股在远期历史日为空，本地东财存档仍可支撑回放且补齐 available/total_net_yi
        em_hist = {
            "2026-10-15": {"trade_date": "2026-10-15", "main_yi": -260.5, "super_yi": -180.2, "small_yi": 150.0},
            "2026-10-14": {"trade_date": "2026-10-14", "main_yi": 120.0, "super_yi": 90.0, "small_yi": -80.0},
        }
        res = aggregate_core_market_flow([], target_date="2026-10-15", em_history=em_hist)
        self.assertTrue(res["available"])
        self.assertEqual(res["primary_source"], "em_full")
        self.assertTrue(res["em_flow"]["available"])
        self.assertAlmostEqual(res["em_flow"]["total_net_yi"], -260.5, places=2)
        self.assertAlmostEqual(res["prev_ths_net_yi"], 120.0, places=2)
        self.assertEqual(res["market_state"], "UNILATERAL_EXIT")

        # 偶数样本中位数精确取均值 + UNILATERAL_EXIT 均涨文案不写死“均跌”
        even_flows = [
            {"code": "600001", "name": "甲", "flows": [{"date": "2026-12-07", "main_net_wan": 100.0, "super_net_wan": 0.0, "retail_net_wan": 0.0, "total_amt_wan": 10000.0, "change_pct": 2.0}]},
            {"code": "600002", "name": "乙", "flows": [{"date": "2026-12-07", "main_net_wan": 300.0, "super_net_wan": 0.0, "retail_net_wan": 0.0, "total_amt_wan": 10000.0, "change_pct": 1.0}]},
        ]
        ths_exit = {
            "2026-12-07": {
                "available": True, "trade_date": "2026-12-07", "total_industries": 90, "total_stocks": 5600,
                "total_in_yi": 4000.0, "total_out_yi": 4200.0, "total_net_yi": -200.0, "inflow_industries": 20, "outflow_industries": 70,
            }
        }
        res_even = aggregate_core_market_flow(even_flows, target_date="2026-12-07", ths_history=ths_exit)
        self.assertAlmostEqual(res_even["median_main_wan"], 200.0, places=1)
        self.assertIn("核心股均涨 +1.50%", res_even["headline"])

    def test_cross_day_lhb_overlap_dedup_and_state_gates(self):
        kl = _make_kline_rows(130, start=15.0, step=0.01)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(dates, [100] * 10, [-50] * 10, total_wan=40000.0)
        # Day-2 单日异动 +5000万，Day0 连续三日累计 +8000万（包含前日）-> 剥离前日重叠后真实净额为 +8000万（既不重复累加为+13000万，也不丢弃新增+3000万）
        lhb = [
            {"date": dates[-3], "net_buy_wan": 5000.0, "buy_times": 2, "sell_times": 0, "reason": "日涨幅偏离值达到7%"},
            {"date": dates[-1], "net_buy_wan": 8000.0, "buy_times": 3, "sell_times": 0, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
        ]
        res = evaluate_smart_money_state("002226", flows, kline_rows=kl, lhb_rows=lhb)
        self.assertAlmostEqual(res["metrics"]["lhb_org_net_30d_wan"], 8000.0, places=1)

        # 微小龙虎榜净买 +100万不得放行近5日大幅净流出进入 STEALTH_ACCUM
        kl_low = _make_kline_rows(130, start=20.0, step=-0.05)
        for i in range(-5, 0):
            kl_low[i]["low"] = round(kl_low[i]["close"] * 0.94, 2)  # 制造下影线拉高 wy_score
        dates_l = [r["date"] for r in kl_low[-10:]]
        flows_out = _make_flow_rows(dates_l, [0] * 5 + [-300, -300, -300, -300, -300], [100] * 10, total_wan=100000.0)
        lhb_tiny = [{"date": dates_l[0], "net_buy_wan": 100.0, "buy_times": 1, "sell_times": 0, "reason": "日涨幅偏离值达到7%"}]
        blk_big = [{"date": dates_l[-1], "deal_amt_wan": 2000.0, "premium_pct": 1.0, "buyer": "机构专用", "seller": "营业部"}]
        res_gate = evaluate_smart_money_state("000002", flows_out, kline_rows=kl_low, lhb_rows=lhb_tiny, block_rows=blk_big)
        self.assertNotEqual(res_gate["state"], "STEALTH_ACCUM")

    def test_intraday_fallback_supports_em_flow_when_ths_missing(self):
        from engines.intraday.engine import IntradaySentimentEngine

        eng = IntradaySentimentEngine()
        sm = MagicMock()
        sm.get_market_core_flow.return_value = {
            "available": True,
            "trade_date": "2026-11-27",
            "prev_date": "2026-11-26",
            "prev_ths_net_yi": -80.0,
            "ths_flow": None,
            "em_flow": {"available": True, "main_yi": 1076.73, "total_net_yi": 1076.73, "super_yi": 892.98, "small_yi": -396.99},
        }
        eng.smart_money_engine = sm
        fb = eng._fallback_core_capital_flow("2026-11-27", is_replay=True)
        self.assertIsNotNone(fb)
        self.assertEqual(fb["source"], "em_full")
        self.assertAlmostEqual(fb["main_yi"], 1076.73, places=2)

    def test_missing_realtime_retail_blocks_scissor_and_lhb_handles_holiday_and_reversal(self):
        # 1) 盘中实时行缺失 retail_net_wan (None) 时，即使前 4 天有小单数据，也不得触发资金剪刀差
        kl = _make_kline_rows(130, start=15.0, step=0.02)
        dates = [r["date"] for r in kl[-10:]]
        flows = _make_flow_rows(dates, [100] * 10, [-50] * 10, total_wan=4000.0)
        flows[-1]["retail_net_wan"] = None
        res_no_scissor = evaluate_smart_money_state("002226", flows, kline_rows=kl)
        self.assertFalse(any(ev.get("dim") == "资金剪刀差" for ev in res_no_scissor["evidences"]))

        # 2) 跨长假多日累计去重（自然日差 9 天但交易日差 2 天）+ 机构反手出逃不被掩盖
        lhb_holiday = [
            {"date": "2026-09-30", "net_buy_wan": 5000.0, "buy_times": 2, "sell_times": 0, "reason": "日涨幅偏离值达到7%"},
            {"date": "2026-10-09", "net_buy_wan": 8000.0, "buy_times": 3, "sell_times": 0, "reason": "连续三个交易日内涨幅偏离值累计达到20%"},
        ]
        res_holiday = evaluate_smart_money_state("002226", flows, kline_rows=kl, lhb_rows=lhb_holiday)
        self.assertAlmostEqual(res_holiday["metrics"]["lhb_org_net_30d_wan"], 8000.0, places=1)

        lhb_reversal = [
            {"date": dates[-3], "net_buy_wan": 5000.0, "buy_times": 2, "sell_times": 0, "reason": "日涨幅偏离值达到7%"},
            {"date": dates[-1], "net_buy_wan": -8000.0, "buy_times": 1, "sell_times": 4, "reason": "连续三个交易日内跌幅偏离值累计达到20%"},
        ]
        res_rev = evaluate_smart_money_state("002226", flows, kline_rows=kl, lhb_rows=lhb_reversal)
        self.assertAlmostEqual(res_rev["metrics"]["lhb_org_net_30d_wan"], -8000.0, places=1)


if __name__ == "__main__":
    unittest.main()

