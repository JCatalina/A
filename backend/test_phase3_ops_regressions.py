"""
第三阶段工程化与运维回归测试：
验证过期缓存快照清理工具严格保护永久台账，并正确清理超期按日快照。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.cache_maintenance import prune_expired_snapshots
from scheduler import RefreshScheduler
from signal_journal import SignalJournal


class TestPhase3Ops(unittest.TestCase):
    def test_prune_expired_snapshots_removes_old_and_keeps_recent_and_protected(self):
        with tempfile.TemporaryDirectory() as td:
            sub = os.path.join(td, "intraday")
            os.makedirs(sub, exist_ok=True)
            old_f = os.path.join(sub, "prev_close_2025-01-10.json")
            new_f = os.path.join(sub, "prev_close_2026-11-27.json")
            prot_f = os.path.join(sub, "ths_market_flow_history.json")
            for p in (old_f, new_f, prot_f):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("{}")

            with patch("core.cache_maintenance.now_cn", return_value=datetime(2026, 12, 7, 16, 0, 0)):
                dry = prune_expired_snapshots(td, retention_days=180, dry_run=True)
                self.assertEqual(dry["removed_count"], 1)
                self.assertTrue(os.path.exists(old_f))

                res = prune_expired_snapshots(td, retention_days=180, dry_run=False)
                self.assertEqual(res["removed_count"], 1)
                self.assertFalse(os.path.exists(old_f))
                self.assertTrue(os.path.exists(new_f))
                self.assertTrue(os.path.exists(prot_f))

    def test_scheduler_postclose_maintenance_syncs_journal_and_prunes_cache(self):
        with tempfile.TemporaryDirectory() as td:
            sub = os.path.join(td, "market_report")
            os.makedirs(sub, exist_ok=True)
            old_rep = os.path.join(sub, "review_2025-01-05.json")
            with open(old_rep, "w", encoding="utf-8") as fh:
                fh.write("{}")

            journal = SignalJournal(db_path=os.path.join(td, "sig.db"))
            atlas = MagicMock()
            atlas._get_cached_base.return_value = {
                "target_date": "2026-12-07",
                "pool": [
                    {
                        "code": "300308",
                        "name": "中际旭创",
                        "primary_pattern": "BREAKOUT",
                        "score": 88.0,
                        "price": 120.0,
                        "board_name": "算力",
                    }
                ],
            }
            scanner = MagicMock()
            scanner.last_results = {"ALL": []}
            fetcher = MagicMock()
            fetcher.get_kline.return_value = []

            sched = RefreshScheduler(
                fetcher, scanner, MagicMock(), MagicMock(),
                atlas_picker_engine=atlas,
                signal_journal=journal,
                cache_root=td,
            )
            with patch("core.cache_maintenance.now_cn", return_value=datetime(2026, 12, 7, 16, 0, 0)):
                out = sched._run_postclose_maintenance(date(2026, 12, 7))
            self.assertEqual(out["recorded"], 1)
            self.assertEqual(out["prune"]["removed_count"], 1)
            self.assertFalse(os.path.exists(old_rep))
            sigs = journal.list_signals()
            self.assertEqual(len(sigs), 1)
            self.assertEqual(sigs[0]["code"], "300308")


if __name__ == "__main__":
    unittest.main()
