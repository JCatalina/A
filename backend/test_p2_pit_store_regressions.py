"""P2 点时间（PIT）历史股票池、BaoStock 冷回补与停机增量补缺回归测试"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.pit_baostock import (
    baostock_to_code,
    code_to_baostock,
    is_a_share_bs_code,
    run_cold_backfill,
    run_incremental_gap_fill,
)
from core.pit_store import PITStore
from factor_engine import Panel, eligibility
from market_report import MarketReportEngine


class _FakeResultSet:
    def __init__(self, fields, rows, error_code="0"):
        self.fields = list(fields)
        self._rows = list(rows)
        self._pos = -1
        self.error_code = error_code
        self.error_msg = ""

    def next(self):
        self._pos += 1
        return self._pos < len(self._rows)

    def get_row_data(self):
        return self._rows[self._pos]


class _FakeBaoStock:
    """离线模拟 BaoStock API（含在市股、ST股、已退市股与后复权因子）。"""

    def __init__(self, bars_by_code, adj_by_code=None, master_rows=None):
        self.bars_by_code = bars_by_code
        self.adj_by_code = adj_by_code or {}
        self.master_rows = master_rows or []
        self.kline_calls = []

    def login(self):
        return _FakeResultSet([], [], error_code="0")

    def logout(self):
        return _FakeResultSet([], [], error_code="0")

    def query_stock_basic(self):
        fields = ["code", "code_name", "ipoDate", "outDate", "type", "status"]
        return _FakeResultSet(fields, self.master_rows)

    def query_history_k_data_plus(self, code, fields, start_date="", end_date="", frequency="d", adjustflag="3"):
        self.kline_calls.append((code, start_date, end_date))
        cols = fields.split(",")
        rows = [
            r for r in self.bars_by_code.get(code, [])
            if (not start_date or r[0] >= start_date) and (not end_date or r[0] <= end_date)
        ]
        return _FakeResultSet(cols, rows)

    def query_adjust_factor(self, code="", start_date="", end_date=""):
        fields = ["code", "dividOperateDate", "foreAdjustFactor", "backAdjustFactor", "adjustFactor"]
        rows = [
            r for r in self.adj_by_code.get(code, [])
            if (not start_date or r[1] >= start_date) and (not end_date or r[1] <= end_date)
        ]
        return _FakeResultSet(fields, rows)


class TestP2PITStoreAndBaoStock(unittest.TestCase):
    def test_p2_code_filters_and_mapping(self):
        self.assertTrue(is_a_share_bs_code("sh.600519"))
        self.assertTrue(is_a_share_bs_code("sz.300750"))
        self.assertTrue(is_a_share_bs_code("sh.688981"))
        self.assertFalse(is_a_share_bs_code("sh.000001"))  # 上证指数非个股
        self.assertFalse(is_a_share_bs_code("sh.510300"))  # ETF
        self.assertEqual(baostock_to_code("sh.600519"), "600519")
        self.assertEqual(code_to_baostock("600519"), "sh.600519")
        self.assertEqual(code_to_baostock("000001"), "sz.000001")

    def test_p2_pit_store_recompute_breadth_limits_lianban_and_hfq_panel(self):
        """验证全A日线离线反算：涨跌家数、10%/20%/ST5%涨停、炸板、连板高度、晋级率、动态排名与后复权面板。"""
        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            store.upsert_securities([
                {"code": "600001", "name": "龙头A", "list_date": "2020-01-01"},
                {"code": "300001", "name": "创业B", "list_date": "2020-01-01"},
                {"code": "000002", "name": "ST风险", "list_date": "2020-01-01"},
                {"code": "600003", "name": "停牌C", "list_date": "2020-01-01"},
            ])
            # Day 1 (2026-11-02): 600001 涨停(+10%), 300001 20cm涨停(+20%), 000002 ST 5%炸板(high=10.50, close=10.20), 600003 停牌
            # Day 2 (2026-11-03): 600001 2连板(+10%), 300001 下跌(-5%), 000002 跌停(-5%), 600003 复牌平盘
            df = pd.DataFrame([
                # Day 1
                {"trade_date": "2026-11-02", "code": "600001", "open": 10.5, "high": 11.00, "low": 10.2, "close": 11.00, "preclose": 10.00, "volume": 1e7, "amount": 5e8, "turn": 5.0, "hfq_factor": 2.0, "is_st": 0, "tradestatus": 1},
                {"trade_date": "2026-11-02", "code": "300001", "open": 21.0, "high": 24.00, "low": 20.5, "close": 24.00, "preclose": 20.00, "volume": 2e7, "amount": 9e8, "turn": 8.0, "hfq_factor": 1.5, "is_st": 0, "tradestatus": 1},
                {"trade_date": "2026-11-02", "code": "000002", "open": 10.0, "high": 10.50, "low": 9.9, "close": 10.20, "preclose": 10.00, "volume": 5e6, "amount": 6e8, "turn": 3.0, "hfq_factor": 1.0, "is_st": 1, "tradestatus": 1},
                {"trade_date": "2026-11-02", "code": "600003", "open": 15.0, "high": 15.00, "low": 15.0, "close": 15.00, "preclose": 15.00, "volume": 0.0, "amount": 0.0, "turn": 0.0, "hfq_factor": 1.0, "is_st": 0, "tradestatus": 0},
                # Day 2
                {"trade_date": "2026-11-03", "code": "600001", "open": 11.5, "high": 12.10, "low": 11.4, "close": 12.10, "preclose": 11.00, "volume": 1.2e7, "amount": 6e8, "turn": 6.0, "hfq_factor": 2.0, "is_st": 0, "tradestatus": 1},
                {"trade_date": "2026-11-03", "code": "300001", "open": 23.5, "high": 23.60, "low": 22.5, "close": 22.80, "preclose": 24.00, "volume": 1e7, "amount": 4e8, "turn": 4.0, "hfq_factor": 1.5, "is_st": 0, "tradestatus": 1},
                {"trade_date": "2026-11-03", "code": "000002", "open": 9.8, "high": 9.80, "low": 9.69, "close": 9.69, "preclose": 10.20, "volume": 3e6, "amount": 1e8, "turn": 1.5, "hfq_factor": 1.0, "is_st": 1, "tradestatus": 1},
                {"trade_date": "2026-11-03", "code": "600003", "open": 15.0, "high": 15.10, "low": 14.9, "close": 15.00, "preclose": 15.00, "volume": 2e6, "amount": 3e7, "turn": 1.0, "hfq_factor": 1.0, "is_st": 0, "tradestatus": 1},
            ])
            written = store.upsert_bars_df(df)
            self.assertEqual(written, 8)
            agg = store.recompute_daily_aggregates()
            self.assertEqual(agg["days_updated"], 2)

            b1 = store.get_market_breadth("2026-11-02")
            self.assertEqual(b1["up"], 3)
            self.assertEqual(b1["limit_up"], 2)
            self.assertEqual(b1["limit_up_20cm"], 1)
            self.assertEqual(b1["broken_limit_up"], 1)  # 000002 ST 5% 炸板
            self.assertEqual(b1["max_lianban"], 1)

            b2 = store.get_market_breadth("2026-11-03")
            self.assertEqual(b2["up"], 1)
            self.assertEqual(b2["down"], 2)
            self.assertEqual(b2["flat"], 1)
            self.assertEqual(b2["limit_up"], 1)
            self.assertEqual(b2["limit_down"], 1)       # 000002 ST 5% 跌停
            self.assertEqual(b2["max_lianban"], 2)      # 600001 2连板
            self.assertAlmostEqual(b2["promotion_rate"], 50.0, places=1)  # 昨日2涨停今日1晋级

            # 验证当日 Top 成分池严格剔除 ST (000002) 和停牌股 (600003) 且按当日成交额排序
            u1 = store.get_day_universe("2026-11-02", top_n=10, exclude_st=True)
            self.assertEqual([x["code"] for x in u1], ["300001", "600001"])

            # 验证后复权面板拼装：600001 close=11.0 * hfq_factor=2.0 -> 22.0, raw_close=11.0
            frames = store.load_panel_frames(adjust="hfq")
            self.assertAlmostEqual(float(frames["close"].loc["2026-11-02", "600001"]), 22.0, places=4)
            self.assertAlmostEqual(float(frames["raw_close"].loc["2026-11-02", "600001"]), 11.0, places=4)

            # 验证 market_report.breadth 离线回退生效
            with tempfile.TemporaryDirectory() as rep_dir:
                mr = MarketReportEngine(report_dir=rep_dir)
                with patch("core.pit_store.get_default_pit_store", return_value=store):
                    fb = mr.breadth("2026-11-03")
                    self.assertTrue(fb["available"])
                    self.assertEqual(fb["max_lianban"], 2)
                    hist = mr.breadth_history("2026-11-03", n=10)
                    self.assertEqual(len(hist), 2)

    def test_p2_baostock_cold_backfill_resume_and_incremental_gap_fill(self):
        """验证 BaoStock 全A冷回补（含退市股+复权因子）、断点续传以及停机多日后自动增量补缺。"""
        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            master_rows = [
                ["sh.600519", "贵州茅台", "2001-08-27", "", "1", "1"],
                ["sz.000999", "某退市股", "2010-01-01", "2026-11-03", "1", "0"],
                ["sh.000001", "上证指数", "1990-12-19", "", "2", "1"],  # 非个股，应被过滤
            ]
            bars_by_code = {
                "sh.600519": [
                    ["2026-11-02", "sh.600519", "100", "105", "99", "104", "100", "1000000", "102000000", "0.5", "1", "4.0", "0"],
                    ["2026-11-03", "sh.600519", "104", "108", "103", "107", "104", "1100000", "115000000", "0.6", "1", "2.88", "0"],
                    # 停机 3 个交易日 (11-04, 11-05, 11-06)
                    ["2026-11-04", "sh.600519", "107", "110", "106", "109", "107", "1200000", "130000000", "0.7", "1", "1.87", "0"],
                    ["2026-11-05", "sh.600519", "109", "112", "108", "111", "109", "1300000", "140000000", "0.8", "1", "1.83", "0"],
                    ["2026-11-06", "sh.600519", "111", "115", "110", "114", "111", "1400000", "150000000", "0.9", "1", "2.70", "0"],
                ],
                "sz.000999": [
                    ["2026-11-02", "sz.000999", "2.0", "2.1", "1.9", "2.05", "2.0", "500000", "1000000", "1.2", "1", "2.5", "1"],
                    ["2026-11-03", "sz.000999", "2.0", "2.0", "1.95", "1.95", "2.05", "400000", "800000", "1.0", "1", "-4.88", "1"],
                ],
            }
            adj_by_code = {
                "sh.600519": [["sh.600519", "2026-11-03", "1.0", "3.5", "3.5"]],
            }
            fake_bs = _FakeBaoStock(bars_by_code, adj_by_code, master_rows)

            # 1) 首次冷回补截至 2026-11-03（包含已退市股 000999）
            r1 = run_cold_backfill(store, start_date="2026-11-02", end_date="2026-11-03", bs_module=fake_bs)
            self.assertEqual(r1["status"], "ok")
            self.assertEqual(r1["total_securities"], 2)  # 上证指数被正确过滤
            self.assertEqual(store.get_latest_archived_date(), "2026-11-03")
            # 校验退市股已入主档与日线
            summ = store.summary()
            self.assertEqual(summ["delisted_securities"], 1)

            # 2) 断点续传重跑同一区间：已完成标的不再重复拉取
            prev_calls = len(fake_bs.kline_calls)
            r_resume = run_cold_backfill(store, start_date="2026-11-02", end_date="2026-11-03", resume=True, bs_module=fake_bs)
            self.assertEqual(r_resume["processed_codes"], 0)
            self.assertEqual(len(fake_bs.kline_calls), prev_calls)

            # 3) 模拟停机 3 个交易日到 2026-11-06：自动检测缺失 3 日并增量补齐（自动跳过已退市 000999）
            missing = store.find_missing_trade_dates(end_date="2026-11-06")
            self.assertEqual(missing, ["2026-11-04", "2026-11-05", "2026-11-06"])
            r_gap = run_incremental_gap_fill(store, end_date="2026-11-06", bs_module=fake_bs)
            self.assertEqual(r_gap["status"], "ok")
            self.assertEqual(r_gap["missing_dates"], ["2026-11-04", "2026-11-05", "2026-11-06"])
            self.assertEqual(store.get_latest_archived_date(), "2026-11-06")
            # 确认增量补缺后不再有缺失交易日
            self.assertEqual(store.find_missing_trade_dates(end_date="2026-11-06"), [])
            # 确认复权因子生效：11-02 为 1.0，11-03 起为 3.5
            frames = store.load_panel_frames(codes=["600519"], adjust="hfq")
            self.assertAlmostEqual(float(frames["close"].loc["2026-11-02", "600519"]), 104.0, places=2)
            self.assertAlmostEqual(float(frames["close"].loc["2026-11-06", "600519"]), 114.0 * 3.5, places=2)

    def test_p2_factor_eligibility_enforces_strict_pit_mask(self):
        """因子截面 eligibility 叠加 PITStore 后，未在当日进入 TopN 或当日为 ST 的股票必被严格剔除。"""
        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            dates = pd.bdate_range("2026-01-05", periods=130).strftime("%Y-%m-%d").tolist()
            rows_p = []
            for d in dates:
                # 600001 每日正常成交排名第1；600002 前125日为ST(不可进池)，最后5日摘帽进池
                is_st_2 = 1 if d < dates[-5] else 0
                rows_p.append({"trade_date": d, "code": "600001", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1, "preclose": 10.0, "volume": 1e6, "amount": 5e8, "turn": 2.0, "hfq_factor": 1.0, "is_st": 0, "tradestatus": 1})
                rows_p.append({"trade_date": d, "code": "600002", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1, "preclose": 10.0, "volume": 1e6, "amount": 4e8, "turn": 2.0, "hfq_factor": 1.0, "is_st": is_st_2, "tradestatus": 1})
            store.upsert_bars_df(pd.DataFrame(rows_p))
            store.recompute_daily_aggregates()

            frames = store.load_panel_frames(adjust="hfq")
            panel = Panel(frames)
            elig = eligibility(panel, pit_store=store, top_n=800)
            # 第 122 天 (>120 满足 IPO_SKIP_BARS): 600001 允许，600002 当日仍为 ST 必须为 False
            self.assertTrue(bool(elig.loc[dates[122], "600001"]))
            self.assertFalse(bool(elig.loc[dates[122], "600002"]))
            # 最后一天 600002 摘帽后允许进入截面
            self.assertTrue(bool(elig.loc[dates[-1], "600002"]))

    def test_p2_incremental_gap_fill_partial_failure_preserves_missing_dates(self):
        """增量补缺途中若部分股票拉取失败，不得把缺失日写入宽度封口，以便下次重试自动补齐。"""
        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            master_rows = [
                ["sh.600519", "贵州茅台", "2001-08-27", "", "1", "1"],
                ["sz.000001", "平安银行", "1991-04-03", "", "1", "1"],
            ]
            bars_by_code = {
                "sh.600519": [
                    ["2026-11-02", "sh.600519", "100", "105", "99", "104", "100", "1000000", "102000000", "0.5", "1", "4.0", "0"],
                    ["2026-11-03", "sh.600519", "104", "108", "103", "107", "104", "1100000", "115000000", "0.6", "1", "2.88", "0"],
                ],
                "sz.000001": [
                    ["2026-11-02", "sz.000001", "10", "10.5", "9.9", "10.2", "10", "1000000", "10200000", "0.5", "1", "2.0", "0"],
                    ["2026-11-03", "sz.000001", "10.2", "10.6", "10.1", "10.4", "10.2", "1100000", "11200000", "0.6", "1", "1.96", "0"],
                ],
            }
            fake_bs = _FakeBaoStock(bars_by_code, {}, master_rows)
            run_cold_backfill(store, start_date="2026-11-02", end_date="2026-11-02", bs_module=fake_bs)

            orig_query = fake_bs.query_history_k_data_plus

            def _flaky_query(code, fields, start_date="", end_date="", frequency="d", adjustflag="3"):
                if code == "sz.000001" and start_date == "2026-11-03":
                    raise ConnectionError("network glitch")
                return orig_query(code, fields, start_date=start_date, end_date=end_date, frequency=frequency, adjustflag=adjustflag)

            fake_bs.query_history_k_data_plus = _flaky_query
            res_partial = run_incremental_gap_fill(store, end_date="2026-11-03", bs_module=fake_bs)
            self.assertEqual(res_partial["status"], "partial_error")
            self.assertEqual(res_partial["failed_codes"], 1)
            # 缺失交易日未被掩盖，依然可检出
            self.assertEqual(store.find_missing_trade_dates(end_date="2026-11-03"), ["2026-11-03"])

            # 恢复网络后重试，完整补齐并封口；且上次已成功的 sh.600519 应被断点跳过不再重拉
            calls_before_retry = len(fake_bs.kline_calls)
            fake_bs.query_history_k_data_plus = orig_query
            res_ok = run_incremental_gap_fill(store, end_date="2026-11-03", bs_module=fake_bs)
            self.assertEqual(res_ok["status"], "ok")
            self.assertEqual(store.find_missing_trade_dates(end_date="2026-11-03"), [])
            retried_codes = [c for c, _, _ in fake_bs.kline_calls[calls_before_retry:]]
            self.assertEqual(retried_codes, ["sz.000001"])

    def test_p2_unseen_code_in_gap_fill_falls_back_to_full_adjust_factor_and_retry_recovers(self):
        """未命中近 2 年复权缓存的标的必须回退 1990-01-01 查全历史复权因子；单次偶发抖动自动重试恢复。"""
        with tempfile.TemporaryDirectory() as td:
            store = PITStore(root_dir=td)
            # 11-02 仅冷回补了 600519；000888 此前长期停牌未出现在本地 Parquet 中，但历史上 2022 年曾分红 hfq=4.5
            master_rows = [
                ["sh.600519", "贵州茅台", "2001-08-27", "", "1", "1"],
                ["sz.000888", "复牌老股", "2010-01-01", "", "1", "1"],
            ]
            bars_by_code = {
                "sh.600519": [
                    ["2026-11-02", "sh.600519", "100", "105", "99", "104", "100", "1000000", "102000000", "0.5", "1", "4.0", "0"],
                    ["2026-11-03", "sh.600519", "104", "108", "103", "107", "104", "1100000", "115000000", "0.6", "1", "2.88", "0"],
                ],
                "sz.000888": [
                    ["2026-11-03", "sz.000888", "10", "10.5", "9.9", "10.2", "10", "500000", "5100000", "1.0", "1", "2.0", "0"],
                ],
            }
            adj_by_code = {
                "sz.000888": [["sz.000888", "2022-06-15", "1.0", "4.5", "4.5"]],
            }
            fake_bs = _FakeBaoStock(bars_by_code, adj_by_code, master_rows)
            run_cold_backfill(store, start_date="2026-11-02", end_date="2026-11-02", bs_module=fake_bs)

            # 模拟 sz.000888 首次拉取偶发失败、自动重试成功
            attempts = {"000888": 0}
            orig_query = fake_bs.query_history_k_data_plus

            def _transient_glitch(code, fields, start_date="", end_date="", frequency="d", adjustflag="3"):
                if code == "sz.000888" and attempts["000888"] == 0:
                    attempts["000888"] += 1
                    raise ConnectionError("transient glitch")
                return orig_query(code, fields, start_date=start_date, end_date=end_date, frequency=frequency, adjustflag=adjustflag)

            fake_bs.query_history_k_data_plus = _transient_glitch
            res = run_incremental_gap_fill(store, end_date="2026-11-03", bs_module=fake_bs)
            self.assertEqual(res["status"], "ok")
            frames = store.load_panel_frames(codes=["000888"], adjust="hfq")
            # 确认未命中 prev_hfq_map 的 000888 回退查到了 2022 年的 4.5 复权因子，而非错误重置为 1.0
            self.assertAlmostEqual(float(frames["close"].loc["2026-11-03", "000888"]), 10.2 * 4.5, places=2)


if __name__ == "__main__":
    unittest.main()
