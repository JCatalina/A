"""新增技术指标 (BBI/SKDJ/DMI/OBV/MFI) 的确定性离线回归测试 — 合成数据, 禁止联网"""
import socket
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import requests

try:
    from .indicator_engine import IndicatorEngine
except ImportError:
    from indicator_engine import IndicatorEngine


def _make_df(closes, seed=7, vol_base=1_000_000.0, noise_pct=0.005):
    """由收盘价序列合成 OHLCV 日K; noise_pct=0 时高低价严格取开收极值(典型价≈收盘价)"""
    rng = np.random.default_rng(seed)
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    opens = np.concatenate([[closes[0] * (1.0 - noise_pct)], closes[:-1]])
    body_hi = np.maximum(opens, closes)
    body_lo = np.minimum(opens, closes)
    highs = body_hi * (1.0 + noise_pct)
    lows = body_lo * (1.0 - noise_pct)
    vols = (vol_base * rng.uniform(0.7, 1.3, n)).round(0)
    return pd.DataFrame({
        "date": pd.date_range("2025-01-01", periods=n).strftime("%Y-%m-%d"),
        "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols,
    })


class OfflineCase(unittest.TestCase):
    def setUp(self):
        for target in ("requests.sessions.Session.request", "socket.socket.connect",
                       "socket.create_connection"):
            guard = patch(target, side_effect=AssertionError("Network forbidden in offline tests"))
            guard.start()
            self.addCleanup(guard.stop)


class NewIndicatorRegressions(OfflineCase):
    """BBI/SKDJ/DMI/OBV/MFI 数值口径与行为回归"""

    def test_bbi_equals_mean_of_four_mas(self):
        df = _make_df(np.linspace(10.0, 20.0, 80))
        d = IndicatorEngine.calculate_all_indicators(df)["df"]
        self.assertIn("bbi", d.columns)
        expected = (d["close"].rolling(3).mean() + d["close"].rolling(6).mean()
                    + d["close"].rolling(12).mean() + d["close"].rolling(24).mean()) / 4.0
        self.assertAlmostEqual(float(d["bbi"].iloc[-1]), float(expected.iloc[-1]), places=6)
        # 窗口不足前必须为 NaN, 禁止 expanding 均值兜底伪造 (全系统口径)
        self.assertTrue(pd.isna(d["bbi"].iloc[20]))
        self.assertTrue(pd.notna(d["bbi"].iloc[23]))

    def test_skdj_forumula_and_uptrend(self):
        # 严格单边上涨(无噪声): RSV 恒 100 → K/D 收敛到高位
        up = _make_df(np.linspace(10.0, 25.0, 120), seed=2, noise_pct=0.0)
        d = IndicatorEngine.calculate_all_indicators(up)["df"]
        self.assertGreater(float(d["skdj_k"].iloc[-1]), 90.0)
        self.assertGreater(float(d["skdj_d"].iloc[-1]), 90.0)

        # 随机游走: K/D 数值域约束 + 公式一致性 D = MA(K, 3)
        rw = _make_df(10.0 + np.cumsum(np.random.default_rng(3).normal(0, 0.25, 120)), seed=4)
        d2 = IndicatorEngine.calculate_all_indicators(rw)["df"]
        self.assertTrue(((d2["skdj_k"] >= 0) & (d2["skdj_k"] <= 100)).all())
        self.assertTrue(((d2["skdj_d"].dropna() >= 0) & (d2["skdj_d"].dropna() <= 100)).all())
        self.assertTrue(np.allclose(d2["skdj_d"].iloc[10:].values,
                                    d2["skdj_k"].rolling(3).mean().iloc[10:].values))

    def test_dmi_adx_strong_uptrend_vs_range(self):
        # 强单边上涨: +DI 主导, ADX 高位 (趋势市)
        up = _make_df(np.linspace(10.0, 25.0, 120), seed=2)
        d_up = IndicatorEngine.calculate_all_indicators(up)["df"].iloc[-1]
        self.assertGreater(float(d_up["dmi_pdi"]), float(d_up["dmi_mdi"]))
        self.assertGreater(float(d_up["dmi_adx"]), 50.0)

        # 正弦震荡市: 方向线交替、ADX 显著低于趋势市 (震荡市)
        zig = _make_df(10.0 + 1.5 * np.sin(np.arange(120) / 4.0), seed=6)
        d_zig = IndicatorEngine.calculate_all_indicators(zig)["df"].iloc[-1]
        self.assertLess(float(d_zig["dmi_adx"]), float(d_up["dmi_adx"]) * 0.6)

        # 数值域约束 (PDI/MDI/ADX/ADXR 均为 0-100)
        for col in ("dmi_pdi", "dmi_mdi", "dmi_adx", "dmi_adxr"):
            self.assertTrue(0.0 <= float(d_up[col]) <= 100.0, col)
            self.assertTrue(0.0 <= float(d_zig[col]) <= 100.0, col)

    def test_obv_rises_on_monotonic_uptrend(self):
        df = _make_df(np.linspace(10.0, 20.0, 60), seed=9)
        d = IndicatorEngine.calculate_all_indicators(df)["df"]
        # 首根无方向, OBV 起点为 0; 收盘单调上涨 → 每根 K 线 OBV 严格递增
        self.assertEqual(float(d["obv"].iloc[0]), 0.0)
        self.assertTrue((d["obv"].diff().iloc[1:] > 0).all())

    def test_mfi_neutral_and_extremes(self):
        # 严格单边上涨(无噪声): TP 单调上升 → 负流恒 0 → MFI = 100 (满 14 根后)
        up = _make_df(np.linspace(10.0, 20.0, 60), seed=9, noise_pct=0.0)
        d = IndicatorEngine.calculate_all_indicators(up)["df"]
        self.assertEqual(float(d["mfi"].iloc[5]), 50.0)  # 窗口不足 → 中性 50
        self.assertEqual(float(d["mfi"].iloc[-1]), 100.0)

        # 严格单边下跌: 正流恒 0 → MFI = 0
        down = _make_df(np.linspace(20.0, 10.0, 60), seed=9, noise_pct=0.0)
        d2 = IndicatorEngine.calculate_all_indicators(down)["df"]
        self.assertEqual(float(d2["mfi"].iloc[-1]), 0.0)

        # 随机游走: 数值域 0-100
        rw = _make_df(10.0 + np.cumsum(np.random.default_rng(13).normal(0, 0.2, 120)), seed=14)
        d3 = IndicatorEngine.calculate_all_indicators(rw)["df"]
        self.assertTrue(((d3["mfi"] >= 0) & (d3["mfi"] <= 100)).all())


if __name__ == "__main__":
    unittest.main()