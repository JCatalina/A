import unittest

from intraday_t_engine import (
    compute_intraday_t_signals,
    parse_sina_5m_for_date,
    parse_tencent_minute_rows,
    resolve_benchmark_index,
)


def _make_bars_from_prices(prices, start_hh=9, start_mm=30, pc=100.0, vols=None):
    bars = []
    cum_pv = 0.0
    cum_v = 0.0
    h, m = start_hh, start_mm
    for idx, px in enumerate(prices):
        if h == 11 and m > 30:
            h, m = 13, 0
        t_str = f"{h:02d}:{m:02d}"
        v = float(vols[idx]) if vols is not None else 1000.0
        cum_pv += float(px) * v
        cum_v += v
        vwap = cum_pv / cum_v if cum_v > 0 else float(px)
        bars.append({
            "time": t_str,
            "price": round(float(px), 4),
            "vwap": round(float(vwap), 4),
            "pct": round((float(px) / pc - 1.0) * 100.0, 3),
            "vwap_pct": round((float(vwap) / pc - 1.0) * 100.0, 3),
            "vol": v,
        })
        m += 1
        if m >= 60:
            h += 1
            m -= 60
    return bars


class IntradayTRegressionsTest(unittest.TestCase):
    def test_benchmark_mapping_covers_major_boards(self):
        self.assertEqual(resolve_benchmark_index("300394")[0], "sz399006")
        self.assertEqual(resolve_benchmark_index("688981")[0], "sh000688")
        self.assertEqual(resolve_benchmark_index("002475")[0], "sz399001")
        self.assertEqual(resolve_benchmark_index("600519")[0], "sh000001")

    def test_parse_tencent_minute_rows_vwap_and_inc_vol(self):
        rows = [
            "0930 10.00 100 100000.00",
            "0931 10.50 300 310000.00",
        ]
        bars, pc = parse_tencent_minute_rows(rows, prev_close=10.0)
        self.assertEqual(pc, 10.0)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0]["vol"], 100.0)
        self.assertEqual(bars[1]["vol"], 200.0)
        # 310000 / (300 * 100) = 10.3333
        self.assertAlmostEqual(bars[1]["vwap"], 10.3333, places=3)

    def test_parse_sina_5m_for_date_extracts_prev_close(self):
        klines = [
            {"day": "2026-11-25 14:55:00", "high": "10.2", "low": "10.0", "close": "10.10", "volume": "10000"},
            {"day": "2026-11-26 09:35:00", "high": "10.3", "low": "10.1", "close": "10.25", "volume": "20000"},
            {"day": "2026-11-26 09:40:00", "high": "10.5", "low": "10.2", "close": "10.40", "volume": "15000"},
        ]
        bars, pc, dt = parse_sina_5m_for_date(klines, target_date="2026-11-26")
        self.assertEqual(dt, "2026-11-26")
        self.assertEqual(pc, 10.1)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0]["time"], "09:35")

    def test_strict_causality_no_lookahead(self):
        # 构造均线走平震荡分时: 先放量围绕100.0上下震荡构建走平 VWAP(占比~50%), 再急跌偏离(-2.2%)拐头触发低吸, 后冲高偏离(+2.5%)拐头触发高抛
        p1 = [100.5 if (k // 3) % 2 == 0 else 99.6 for k in range(30)]
        p2 = [100.0 - 0.32 * k for k in range(1, 9)]  # 跌到 97.44
        p3 = [97.70, 98.10, 98.60, 99.20, 99.80, 100.40, 101.00, 101.60, 102.10, 102.60, 103.00, 103.20, 102.70, 102.00]
        p4 = [100.2] * 25
        all_p = p1 + p2 + p3 + p4
        vols = [8000.0] * len(p1) + [300.0] * (len(all_p) - len(p1))
        bars = _make_bars_from_prices(all_p, pc=100.0, vols=vols)
        idx_p = [100.0] * len(p1) + [100.0 - 0.16 * k for k in range(1, 9)] + [98.9, 99.1, 99.4, 99.7, 100.0, 100.3, 100.6, 100.9, 101.2, 101.4, 101.6, 101.7, 101.4, 101.0] + [100.1] * 25
        idx_bars = _make_bars_from_prices(idx_p, pc=100.0)

        full_res = compute_intraday_t_signals(bars, idx_bars, 100.0, code="600519", atr_pct=4.0)
        self.assertTrue(full_res["available"])
        self.assertEqual(full_res["environment"]["model_version"], "v2-vwap-trend")
        self.assertTrue(any(s["kind"] == "T-BUY" and s["label"] == "震荡超跌低吸" for s in full_res["signals"]), full_res["signals"])
        self.assertTrue(any(s["kind"] == "T-SELL" and s["label"] == "震荡冲高高抛" for s in full_res["signals"]), full_res["signals"])

        # 截断至第 41 分钟重算，0..41 区间内的所有信号必须与全量结果 100% 相同
        cut = 41
        prefix_res = compute_intraday_t_signals(bars[:cut + 1], idx_bars[:cut + 1], 100.0, code="600519", atr_pct=4.0)
        expected_prefix_sigs = [s for s in full_res["signals"] if s["idx"] <= cut]
        self.assertEqual(prefix_res["signals"], expected_prefix_sigs)

    def test_forbid_narrow_amplitude_and_late_buy_block(self):
        # 10:00 后振幅 < 1.2% 应触发 FORBID 且不输出买卖信号
        flat_p = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(60)]
        bars = _make_bars_from_prices(flat_p, pc=100.0)
        res = compute_intraday_t_signals(bars, bars, 100.0, code="600519", atr_pct=4.0)
        self.assertEqual(res["environment"]["code"], "FORBID")
        self.assertEqual(res["signals"], [])

        # 14:40 之后不再发新 T-BUY 信号
        late_p = [100.0] * 10 + [97.0, 96.5, 96.8, 97.2, 97.5]
        late_bars = _make_bars_from_prices(late_p, start_hh=14, start_mm=35, pc=100.0)
        late_res = compute_intraday_t_signals(late_bars, late_bars, 100.0, code="600519", atr_pct=4.0)
        self.assertFalse(any(s["kind"] == "T-BUY" and s["time"] >= "14:40" for s in late_res["signals"]))

    def test_weak_downtrend_emits_sell_and_suppresses_buy_spam(self):
        # 构造 VWAP 持续向下、价格长期在均线下方且反抽均线下方压制区后回落的弱势分时
        p = (
            [99.6 - 0.14 * k for k in range(25)]  # 09:30~09:54 跌至 ~96.24，VWAP 持续下行
            + [96.0, 95.8, 95.6, 95.9, 96.3, 96.8, 97.2, 97.5, 97.1, 96.6, 96.1]  # 反抽 >=1% 到均线下方受阻回落
            + [95.7, 95.3, 95.0, 94.8, 94.6, 94.4]
        )
        bars = _make_bars_from_prices(p, pc=100.0)
        idx_bars = _make_bars_from_prices([100.0] * len(p), pc=100.0)
        res = compute_intraday_t_signals(bars, idx_bars, 100.0, code="300394", atr_pct=6.0)
        self.assertEqual(res["environment"]["code"], "PREFER_SHORT_T")
        self.assertLessEqual(res["environment"]["vwap_slope_pct"], -0.10)
        sells = [s for s in res["signals"] if s["kind"] == "T-SELL"]
        self.assertTrue(len(sells) >= 1 and sells[0]["label"] == "顺势反抽均线抛", f"expected trend rebound T-SELL, got {res['signals']}")
        first_sell_idx = sells[0]["idx"]
        buys_before_sell = [s for s in res["signals"] if s["kind"] == "T-BUY" and s["idx"] <= first_sell_idx]
        self.assertEqual(buys_before_sell, [], f"must not catch falling knife before first T-SELL: {res['signals']}")

    def test_downtrend_allows_caution_buyback_only_after_sell(self):
        # 空头趋势已发过顺势反抽均线抛后，继续缩量下跌偏离 >=1.5% 再右侧拐头，应允许发出 caution 级反T接回观察
        p = (
            [99.6 - 0.14 * k for k in range(25)]
            + [96.0, 95.8, 95.6, 95.9, 96.3, 96.8, 97.2, 97.5, 97.1, 96.6, 96.1]
            + [95.5, 94.9, 94.3, 93.8, 93.4, 93.1, 92.8, 92.6, 92.8, 93.1]
        )
        vols = [2000.0] * (len(p) - 6) + [600.0] * 6  # 尾部急杀缩量
        bars = _make_bars_from_prices(p, pc=100.0, vols=vols)
        idx_bars = _make_bars_from_prices([100.0] * len(p), pc=100.0)
        res = compute_intraday_t_signals(bars, idx_bars, 100.0, code="300394", atr_pct=6.0)
        sells = [s for s in res["signals"] if s["kind"] == "T-SELL"]
        buys = [s for s in res["signals"] if s["kind"] == "T-BUY"]
        self.assertTrue(len(sells) >= 1, res["signals"])
        self.assertTrue(any(b["strength"] == "caution" and b["label"] == "反T接回观察" and b["idx"] > sells[0]["idx"] for b in buys), res["signals"])

    def test_strong_uptrend_retest_vwap_emits_long_buy(self):
        # 构造 VWAP 持续向上的强势分时: 冲高 +4.5% 后缩量回踩均价线企稳再起，且纯拉升段不误发摸顶 T-SELL
        p1 = [100.5 + 0.18 * k for k in range(25)]  # 涨到 ~105.0
        p2 = [104.5, 103.9, 103.3, 102.9, 102.7, 103.0, 103.4]  # 回踩VWAP附近拐头
        all_p = p1 + p2
        bars = _make_bars_from_prices(all_p, pc=100.0)
        idx_bars = _make_bars_from_prices([100.0] * len(all_p), pc=100.0)
        res = compute_intraday_t_signals(bars, idx_bars, 100.0, code="300394", atr_pct=6.0)
        self.assertEqual(res["environment"]["code"], "PREFER_LONG_T")
        self.assertTrue(any(s["kind"] == "T-BUY" and s["label"] == "顺势回踩均线买" for s in res["signals"]), res["signals"])
        self.assertFalse(any(s["kind"] == "T-SELL" and s["idx"] < len(p1) for s in res["signals"]), res["signals"])


if __name__ == "__main__":
    unittest.main()

