"""
启动性能优化与全站 Tab 切换秒开回归测试：
1. DiskSWRCache 单飞合并（Single-Flight）与磁盘快照冷启动 SWR 秒返；
2. IndexEngine.warm_all 优先预热默认首屏 sh000001 日K与实时快照；
3. IceEngine 校准日期滞后时异步刷新校准表，不阻塞首屏 HTTP 请求；
4. runtime.start_prewarm_threads 错峰优先级（demo-prewarm 降级至 Tier 3 + 新增 volume-surge-prewarm）；
5. Resonance / ReboundPicks / VolumePulse / BottomSignal / Intraday / MarketReport 磁盘 SWR 秒开验证。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from core.swr_cache import DiskSWRCache
from index_engine import IndexEngine
from ice_engine import IceEngine
from resonance_engine import ResonanceEngine
from rebound_picks_engine import ReboundPicksEngine
from volume_pulse_engine import VolumePulseEngine
from bottom_signal_engine import BottomSignalEngine
from engines.intraday.engine import IntradaySentimentEngine
from market_report import MarketReportEngine


class StartupPerfRegressionTests(unittest.TestCase):
    def test_disk_swr_singleflight_and_cold_hydration(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_path = os.path.join(tmp, "demo_live.json")
            calls = {"n": 0}
            gate = threading.Event()

            def compute():
                calls["n"] += 1
                gate.wait(timeout=2.0)
                return {"version": calls["n"], "items": [1, 2, 3]}

            swr1 = DiskSWRCache(
                name="unit_demo",
                snapshot_path=snap_path,
                ttl_fn=lambda: 60.0,
                compute_fn=compute,
            )

            results = []
            threads = [
                threading.Thread(target=lambda: results.append(swr1.get(force=False)))
                for _ in range(5)
            ]
            for t in threads:
                t.start()
            time.sleep(0.08)
            gate.set()
            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(calls["n"], 1, "并发冷启动应通过单飞合并为 1 次计算")
            self.assertEqual(len(results), 5)
            self.assertTrue(os.path.exists(snap_path))

            # 模拟进程重启：新建实例从磁盘水合，应毫秒级返回旧快照并后台刷新
            bg_done = threading.Event()

            def compute_v2():
                calls["n"] += 1
                time.sleep(0.05)
                bg_done.set()
                return {"version": calls["n"], "items": [4, 5, 6]}

            swr2 = DiskSWRCache(
                name="unit_demo",
                snapshot_path=snap_path,
                ttl_fn=lambda: 60.0,
                compute_fn=compute_v2,
            )
            t0 = time.monotonic()
            out = swr2.get(force=False)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.2)
            self.assertTrue(out.get("stale_refreshing"))
            self.assertEqual(out["version"], 1)

            self.assertTrue(bg_done.wait(timeout=2.0))
            time.sleep(0.05)
            fresh = swr2.get(force=False)
            self.assertEqual(fresh["version"], 2)
            self.assertFalse(fresh.get("stale_refreshing", False))

    def test_index_warm_all_prioritizes_default_symbol_and_daily(self):
        eng = IndexEngine()
        order = []

        def fake_rt(sym):
            order.append(("rt", sym))
            return {"close": 3000.0}

        def fake_kline(sym, scale="240", count=250):
            order.append(("kline", sym, str(scale)))
            return MagicMock()

        with patch.object(eng, "fetch_index_realtime", side_effect=fake_rt), \
                patch.object(eng, "fetch_index_kline", side_effect=fake_kline), \
                patch.object(eng, "analyze_index_macro", return_value={"ok": True}) as mock_ana:
            eng.warm_all()

        self.assertEqual(order[0], ("rt", "sh000001"))
        self.assertEqual(order[1], ("kline", "sh000001", "240"))
        mock_ana.assert_called_once_with("sh000001", scale="240")

    def test_ice_predict_triggers_async_calibration_instead_of_blocking(self):
        import pandas as pd

        eng = IceEngine()
        fake_calib = {
            "symbol": "sh000001",
            "asof_date": "2026-12-17",
            "vol_model": {"validation": {}},
        }
        fake_frame = pd.DataFrame([{
            "date": "2026-12-18",
            "close": 3400.0,
            "sigma10_pct": 4.5,
            "band_q16": -4.0,
            "band_q84": 4.2,
            "band_q05": -7.5,
            "band_q95": 7.8,
            "ret20": -2.0,
            "dev_ma20": -1.5,
            "ret60": 1.0,
            "consec_down": 2,
            "vol_ratio20": 0.85,
            "vol_ratio60": 0.90,
            "dd20": -2.5,
            "vol_shrink": 0.80,
            "margin_chg20": -1.0,
            "margin5d_pct": -0.5,
            "ret5": -1.0,
            "amp_pct": 1.2,
        }])

        with patch.object(eng, "_load_calibration", return_value=fake_calib), \
                patch.object(eng, "build_frame", return_value=fake_frame), \
                patch.object(eng, "fetch_live_sentiment", return_value={"status": "ok"}), \
                patch.object(eng, "_trigger_async_calibrate") as mock_async_cal, \
                patch.object(eng, "calibrate") as mock_sync_cal:
            res = eng.predict("sh000001")

        self.assertEqual(res.get("status"), "success")
        self.assertTrue(res.get("calibration_refreshing"))
        mock_async_cal.assert_called_once_with("sh000001")
        mock_sync_cal.assert_not_called()

    def test_runtime_prewarm_tiers_demote_demo_and_include_volume_surge(self):
        import core.runtime as rt

        launched = []
        fake_container = MagicMock()

        class FakeThread:
            def __init__(self, target=None, args=(), daemon=True, name=""):
                self._target = target
                self._args = args
                self.name = name

            def start(self):
                if self.name == "prewarm-orchestrator":
                    self._target(*self._args)
                else:
                    launched.append(self.name)

        with patch.object(rt.threading, "Thread", FakeThread):
            rt.start_prewarm_threads(container=fake_container, stagger_delays=(0.0, 0.0, 0.0))

        self.assertIn("index-prewarm", launched[:3])
        self.assertNotIn("demo-prewarm", launched[:3], "demo-prewarm 不应在 Tier 1 抢占首屏资源")
        self.assertIn("demo-prewarm", launched)
        self.assertIn("volume-surge-prewarm", launched)

    def test_heavy_engines_hydrate_disk_snapshot_for_instant_swr(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) ResonanceEngine
            Path(tmp, "resonance_live.json").write_text(
                json.dumps({"indices": [{"symbol": "sh000001"}], "summary": {}}), encoding="utf-8"
            )
            res_eng = ResonanceEngine(index_engine=MagicMock(), cache_dir=tmp)
            with patch.object(res_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = res_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 2) ReboundPicksEngine
            Path(tmp, "rebound_picks_live.json").write_text(
                json.dumps({"boards": [], "picks": []}), encoding="utf-8"
            )
            reb_eng = ReboundPicksEngine(intraday_engine=MagicMock(), cache_dir=tmp)
            with patch.object(reb_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = reb_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 3) VolumePulseEngine
            Path(tmp, "volume_pulse_live.json").write_text(
                json.dumps({"indices": {"sh000001": {"status": "ok"}}}), encoding="utf-8"
            )
            vp_eng = VolumePulseEngine(cache_dir=tmp)
            with patch.object(vp_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = vp_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 4) BottomSignalEngine
            Path(tmp, "bottom_signal_live.json").write_text(
                json.dumps({"available": True, "stage": "NORMAL"}), encoding="utf-8"
            )
            bs_eng = BottomSignalEngine(cache_dir=tmp, anchor_path=os.path.join(tmp, "anchors.json"))
            with patch.object(bs_eng._swr, "_trigger_bg_refresh") as mock_bg:
                out = bs_eng.build(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 5) IntradaySentimentEngine
            Path(tmp, "live_latest.json").write_text(
                json.dumps({"type": "intraday", "date": "2026-12-18"}), encoding="utf-8"
            )
            intra_eng = IntradaySentimentEngine(cache_dir=tmp)
            with patch.object(intra_eng, "resolve_dates", return_value={"today": "2026-12-18", "prev": "2026-12-17", "phase": "closed"}), \
                    patch.object(intra_eng, "_trigger_live_swr_refresh") as mock_bg:
                out = intra_eng.build_intraday(force=False)
                self.assertTrue(out.get("stale_refreshing"))
                mock_bg.assert_called_once()

            # 6) MarketReportEngine (today review & focus SWR)
            Path(tmp, "review_2026-12-18.json").write_text(
                json.dumps({"date": "2026-12-18", "headline": {}}), encoding="utf-8"
            )
            Path(tmp, "focus_2026-12-18.json").write_text(
                json.dumps({"base_date": "2026-12-18", "focus_date": "2026-12-21"}), encoding="utf-8"
            )
            rep_eng = MarketReportEngine(report_dir=tmp)
            cal = {"base": "2026-12-18", "focus": "2026-12-21", "trading_dates": ["2026-12-17", "2026-12-18"]}
            with patch.object(rep_eng, "resolve_dates", return_value=cal), \
                    patch.object(rep_eng, "_trigger_report_swr") as mock_bg:
                rev = rep_eng.build_review()
                foc = rep_eng.build_focus()
                self.assertTrue(rev.get("stale_refreshing"))
                self.assertTrue(foc.get("stale_refreshing"))
                self.assertEqual(mock_bg.call_count, 2)


if __name__ == "__main__":
    unittest.main()
