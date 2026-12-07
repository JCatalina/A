"""
第二阶段数据与量化闭环回归测试：
1. HttpHealthTracker 域名级健康统计（成功率、P95延迟、降级状态）与 /api/health；
2. SignalJournal (SQLite) 信号幂等记录、T+1/T+3/T+5 自动验真与最大回撤汇总；
3. SmartMoneyEngine 盘后点时间 240 股活跃池存档与历史回放优先复用（消除前视选股偏差）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.http_client import HttpHealthTracker, get_http_health_tracker, throttled_request
from signal_journal import SignalJournal
from smart_money_engine import SmartMoneyEngine


class TestPhase2DataQuantLoop(unittest.TestCase):
    def test_http_health_tracker_metrics_and_degraded_status(self):
        trk = HttpHealthTracker(window=20)
        for ms in (40.0, 50.0, 60.0, 70.0, 200.0):
            trk.record("https://data.10jqka.com.cn/funds/hyzjl/", True, ms)
        trk.record("https://16.push2his.eastmoney.com/api/qt/stock/fflow/daykline/get", False, 1200.0, "remote closed")
        trk.record("https://16.push2his.eastmoney.com/api/qt/stock/fflow/daykline/get", False, 1100.0, "timeout")

        snap = trk.snapshot()
        self.assertEqual(snap["10jqka.com.cn"]["status"], "healthy")
        self.assertEqual(snap["10jqka.com.cn"]["success_rate_pct"], 100.0)
        self.assertEqual(snap["10jqka.com.cn"]["p95_ms"], 200.0)
        self.assertEqual(snap["eastmoney.com"]["status"], "down")
        self.assertEqual(snap["eastmoney.com"]["last_error"], "timeout")

    def test_signal_journal_record_verify_and_summary(self):
        with tempfile.TemporaryDirectory() as td:
            j = SignalJournal(db_path=os.path.join(td, "sig.db"))
            cnt = j.record_signals([
                {"signal_date": "2026-11-20", "module": "atlas", "code": "300308", "name": "中际旭创", "signal_type": "BREAKOUT", "score": 82.5, "entry_price": 100.0},
                {"signal_date": "2026-11-20", "module": "smart_money", "code": "600519", "name": "贵州茅台", "signal_type": "ACCUM_CONFIRMED", "score": 65.0, "entry_price": 200.0},
            ])
            self.assertEqual(cnt, 2)
            # 重复写入应幂等不增加行数
            j.record_signals([
                {"signal_date": "2026-11-20", "module": "atlas", "code": "300308", "name": "中际旭创", "signal_type": "BREAKOUT", "score": 85.0, "entry_price": 100.0},
            ])
            self.assertEqual(len(j.list_signals()), 2)

            klines = {
                "300308": [
                    {"date": "2026-11-20", "close": 100.0, "low": 98.0},
                    {"date": "2026-11-23", "close": 105.0, "low": 99.0},
                    {"date": "2026-11-24", "close": 103.0, "low": 96.0},
                    {"date": "2026-11-25", "close": 110.0, "low": 102.0},
                    {"date": "2026-11-26", "close": 108.0, "low": 105.0},
                    {"date": "2026-11-27", "close": 112.0, "low": 107.0},
                ],
                "600519": [
                    {"date": "2026-11-20", "close": 200.0, "low": 199.0},
                    {"date": "2026-11-23", "close": 198.0, "low": 195.0},
                    {"date": "2026-11-24", "close": 196.0, "low": 192.0},
                    {"date": "2026-11-25", "close": 194.0, "low": 190.0},
                    {"date": "2026-11-26", "close": 192.0, "low": 188.0},
                    {"date": "2026-11-27", "close": 190.0, "low": 186.0},
                ],
            }
            vres = j.verify_pending(lambda c: klines.get(c, []))
            self.assertEqual(vres["completed"], 2)

            summary = j.get_summary()
            self.assertEqual(summary["overall"]["verified_5d"], 2)
            self.assertAlmostEqual(summary["overall"]["win_rate_5d_pct"], 50.0, places=1)
            self.assertAlmostEqual(summary["by_signal"]["atlas:BREAKOUT"]["avg_ret_5d_pct"], 12.0, places=1)
            self.assertAlmostEqual(summary["by_signal"]["atlas:BREAKOUT"]["avg_max_dd_5d_pct"], -4.0, places=1)
            self.assertAlmostEqual(summary["by_signal"]["smart_money:ACCUM_CONFIRMED"]["avg_ret_5d_pct"], -5.0, places=1)

    def test_smart_money_replay_uses_archived_point_in_time_pool(self):
        with tempfile.TemporaryDirectory() as td:
            df_mock = MagicMock()
            # 模拟今日活跃池只有 600999，但 2026-11-27 存档池是 300750
            df_mock.get_stock_list.return_value = [{"code": "600999", "name": "今日新热"}]
            eng = SmartMoneyEngine(
                data_fetcher=df_mock,
                ths_store_path=os.path.join(td, "ths.json"),
                em_store_path=os.path.join(td, "em.json"),
                pool_store_path=os.path.join(td, "pool.json"),
            )
            eng._save_core_pool_day("2026-11-27", [{"code": "300750", "name": "宁德时代"}])
            eng._fetch_index_30m_bars = MagicMock(return_value=[])
            fetched_codes = []

            def _fake_flow(code, days=20, asof_date=None):
                fetched_codes.append(code)
                return [{"date": "2026-11-27", "main_net_wan": 50000.0, "super_net_wan": 40000.0, "retail_net_wan": -10000.0, "total_amt_wan": 200000.0, "change_pct": 5.0}]

            eng._fetch_stock_history_flow_only = MagicMock(side_effect=_fake_flow)
            res = eng.get_market_core_flow(target_date="2026-11-27", force=True)
            self.assertTrue(res["available"])
            self.assertTrue(res["pool_is_point_in_time"])
            self.assertEqual(fetched_codes, ["300750"])

    def test_throttled_request_probe_records_http_error_status(self):
        trk = get_http_health_tracker()
        trk.reset()
        with throttled_request("https://data.10jqka.com.cn/funds/hyzjl/") as probe:
            probe.mark_error("HTTP 403")
        snap = trk.snapshot()
        self.assertEqual(snap["10jqka.com.cn"]["error"], 1)
        self.assertEqual(snap["10jqka.com.cn"]["status"], "down")
        self.assertEqual(snap["10jqka.com.cn"]["last_error"], "HTTP 403")
        trk.reset()


if __name__ == "__main__":
    unittest.main()
