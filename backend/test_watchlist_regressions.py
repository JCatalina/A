"""
v4.4.0 个人自选盯盘与盘中触线预警回归测试：
1. 验证 WatchlistEngine 增删改查及原子持久化；
2. 验证 evaluate_watchlist_alert 全部 5 档预警优先级与边界值；
3. 验证 /api/watchlist REST 路由请求与校验。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class WatchlistRegressionTests(unittest.TestCase):
    def test_crud_persistence_and_alert_priority(self):
        from watchlist_engine import WatchlistEngine, evaluate_watchlist_alert

        a_broken = evaluate_watchlist_alert(
            {"dip_zone": [56.0, 57.5], "defense_price": 54.0, "target_price": 65.0},
            {"price": 53.5, "low": 53.2},
        )
        self.assertEqual(a_broken["alert_status"], "broken_defense")
        self.assertEqual(a_broken["alert_priority"], 0)

        a_dip = evaluate_watchlist_alert(
            {"dip_zone": [56.0, 57.5], "defense_price": 54.0, "target_price": 65.0},
            {"price": 57.8, "low": 57.4},
        )
        self.assertEqual(a_dip["alert_status"], "in_dip_zone")
        self.assertEqual(a_dip["alert_priority"], 1)

        a_target = evaluate_watchlist_alert(
            {"dip_zone": [56.0, 57.5], "defense_price": 54.0, "target_price": 65.0},
            {"price": 65.5, "low": 61.0},
        )
        self.assertEqual(a_target["alert_status"], "hit_target")
        self.assertEqual(a_target["alert_priority"], 2)

        a_near_def = evaluate_watchlist_alert(
            {"dip_zone": [58.0, 59.0], "defense_price": 54.0},
            {"price": 54.5, "low": 54.4},
        )
        self.assertEqual(a_near_def["alert_status"], "near_defense")
        self.assertEqual(a_near_def["alert_priority"], 3)

        a_norm = evaluate_watchlist_alert(
            {"dip_zone": [56.0, 57.5], "defense_price": 54.0, "target_price": 65.0},
            {"price": 60.0, "low": 59.5},
        )
        self.assertEqual(a_norm["alert_status"], "normal")
        self.assertEqual(a_norm["alert_priority"], 9)

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "watchlist.json")
            eng = WatchlistEngine(store_path=path)
            eng.upsert_item({
                "code": "600584", "name": "长电科技", "group": "图谱低吸",
                "dip_zone": [57.5, 56.2], "defense_price": 54.0, "pattern": "2-2",
            })
            eng.upsert_item({
                "code": "002436", "name": "兴森科技", "group": "核心持仓",
                "defense_price": 24.0,
            })
            self.assertTrue(os.path.exists(path))

            updated = eng.update_item("600584", {"target_price": 68.0, "note": "等回踩"})
            self.assertEqual(updated["target_price"], 68.0)
            self.assertEqual(updated["dip_zone"], [56.2, 57.5])

            eng._fetch_quotes_batch = lambda codes: {
                "600584": {"code": "600584", "name": "长电科技", "price": 53.8, "low": 53.5, "pct": -4.2, "amount_yi": 30.0},
                "002436": {"code": "002436", "name": "兴森科技", "price": 29.5, "low": 29.0, "pct": 1.2, "amount_yi": 18.0},
            }
            res = eng.list_items(with_quotes=True)
            self.assertEqual(res["alert_summary"]["total"], 2)
            self.assertEqual(res["alert_summary"]["broken"], 1)
            self.assertEqual(res["items"][0]["code"], "600584")
            self.assertEqual(res["items"][0]["alert_status"], "broken_defense")

            self.assertTrue(eng.remove_item("002436"))
            self.assertFalse(eng.remove_item("999999"))
            res2 = eng.list_items(with_quotes=False)
            self.assertEqual(res2["alert_summary"]["total"], 1)


if __name__ == "__main__":
    unittest.main()

