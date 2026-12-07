"""
艾略特波浪结构引擎 (WaveEngine) 与周期底部阶梯雷达 (BottomSignalEngine) 离线回归测试
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bottom_signal_engine import (
    BottomSignalEngine,
    _compute_single_day_features,
    _is_policy_anchor_news,
    run_point_in_time_backtest,
)
from wave_engine import WaveEngine


def _make_bars_from_closes(closes, vols=None, start_date="2026-01-05", spread=0.008):
    d0 = datetime.strptime(start_date, "%Y-%m-%d")
    rows = []
    cur = d0
    for i, c in enumerate(closes):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        prev_c = closes[i - 1] if i > 0 else c
        o = prev_c if i > 0 else c * 0.998
        hi = max(o, c) * (1.0 + spread)
        lo = min(o, c) * (1.0 - spread)
        v = vols[i] if vols is not None else 1_000_000.0
        rows.append({
            "date": cur.strftime("%Y-%m-%d"),
            "open": round(float(o), 2),
            "close": round(float(c), 2),
            "high": round(float(hi), 2),
            "low": round(float(lo), 2),
            "volume": float(v),
            "amount": float(c * v),
        })
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


def _interp_segment(p_start, p_end, steps):
    return list(np.linspace(p_start, p_end, steps + 1)[1:])


class TestWaveEngineRegressions(unittest.TestCase):
    def test_short_series_returns_unavailable(self):
        df = _make_bars_from_closes([100.0 + i * 0.2 for i in range(15)])
        res = WaveEngine.analyze_waves(df)
        self.assertFalse(res["available"])
        self.assertIn("样本不足", res["reason"])

    def test_composite_impulse_then_abc_down_and_fib_levels(self):
        # 构造清晰 0->1->2->3->4->5 上升推动浪 + A->B->C 调整浪
        closes = [100.0]
        closes += _interp_segment(100.0, 120.0, 8)   # 1浪 (+20%)
        closes += _interp_segment(120.0, 108.0, 6)   # 2浪 (不破100)
        closes += _interp_segment(108.0, 148.0, 12)  # 3浪 (最长主升 +37%)
        closes += _interp_segment(148.0, 132.0, 6)   # 4浪 (不破120)
        closes += _interp_segment(132.0, 165.0, 8)   # 5浪 (见顶165)
        closes += _interp_segment(165.0, 140.0, 7)   # A浪 (下跌25点)
        closes += _interp_segment(140.0, 155.0, 6)   # B浪 (反弹15点=0.60xA)
        closes += _interp_segment(155.0, 133.0, 7)   # C浪 (下探22点=0.88xA)

        df = _make_bars_from_closes(closes, spread=0.004)
        res = WaveEngine.analyze_waves(df, price_decimals=2, scale_hint="240")
        self.assertTrue(res["available"])
        labels = [p["base_label"] for p in res["pivots"]]
        self.assertIn("A", labels)
        self.assertIn("B", labels)
        self.assertIn("C", labels)
        abc = res["abc_summary"]
        self.assertIsNotNone(abc)
        self.assertEqual(abc["direction"], "down")
        self.assertGreater(abc["b_retrace_ratio"], 0.35)
        self.assertLess(abc["b_retrace_ratio"], 0.85)
        # 检查关键点位是否产出 C=0.618xA 和 C=1.000xA
        level_names = [lv["name"] for lv in res["key_levels"]]
        self.assertTrue(any("0.618" in nm for nm in level_names))
        self.assertTrue(any("1.000" in nm for nm in level_names))
        # 不得出现禁词
        txt = json.dumps(res, ensure_ascii=False)
        self.assertNotIn("高胜率", txt)
        self.assertNotIn("多头期望", txt)

    def test_causal_truncation_has_no_lookahead(self):
        # 截断到 B 浪高点时，不会提前看到未来 C 浪低点 (序列 >= 25 根)
        closes = [100.0] * 6
        closes += _interp_segment(100.0, 80.0, 12)   # A浪下跌
        closes += _interp_segment(80.0, 92.0, 9)     # B浪反弹
        closes_full = closes + _interp_segment(92.0, 70.0, 10)  # 未来C浪

        df_cut = _make_bars_from_closes(closes, spread=0.005)
        res_cut = WaveEngine.analyze_waves(df_cut, scale_hint="daily")
        self.assertTrue(res_cut["available"])
        last_date_cut = df_cut["date"].iloc[-1]
        for p in res_cut["pivots"]:
            self.assertLessEqual(p["date"], last_date_cut)
        if res_cut.get("abc_summary"):
            self.assertGreater(res_cut["abc_summary"]["c_current"], 75.0)

        df_full = _make_bars_from_closes(closes_full, spread=0.005)
        res_full = WaveEngine.analyze_waves(df_full, scale_hint="daily")
        self.assertTrue(res_full["available"])
        self.assertLess(res_full["pivots"][-1]["price"], 75.0)


class TestBottomSignalEngineRegressions(unittest.TestCase):
    def test_policy_anchor_news_filter(self):
        good = {
            "region": "china",
            "title": "政治局会议部署适度宽松货币政策与降准降息提振资本市场",
            "summary": "明确支持中长期资金入市",
            "published_at": "2026-11-20 18:30:00",
            "interp": {"importance": 85, "a_share_dir": "利好"},
        }
        parsed = _is_policy_anchor_news(good)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["date"], "2026-11-20")

        foreign = dict(good, region="foreign")
        self.assertIsNone(_is_policy_anchor_news(foreign))

        neg = dict(good, title="降准预期落空引发市场担忧")
        self.assertIsNone(_is_policy_anchor_news(neg))

    def test_market_bottom_eve_and_ignition_and_normal_states(self):
        # 1) 构造高位平稳 -> 回调 -> 政策脉冲 -> 缩量二次探底十字星 (MARKET_BOTTOM_EVE)
        closes = [3400.0] * 40
        vols = [1_000_000.0] * 40
        # 下跌至3100 (-8.8%)
        closes += _interp_segment(3400.0, 3100.0, 18)
        vols += [900_000.0] * 18
        # 政策底放量脉冲阳线 (+2.8%)
        closes.append(3188.0)
        vols.append(1_600_000.0)
        # 缩量回踩二次探底至3085 (微破3100制造底背离) 并收出极度缩量小阴/星线
        closes += _interp_segment(3188.0, 3088.0, 12)
        vols += [420_000.0] * 12
        # 最后一根: 极致缩量十字星 (实体极小，成交量仅38万)
        closes.append(3089.0)
        vols.append(380_000.0)

        df_sh = _make_bars_from_closes(closes, vols=vols, spread=0.002)
        # 构造最后一个交易日为超窄十字星
        df_sh.loc[df_sh.index[-1], "open"] = 3088.5
        df_sh.loc[df_sh.index[-1], "close"] = 3089.0
        df_sh.loc[df_sh.index[-1], "high"] = 3095.0
        df_sh.loc[df_sh.index[-1], "low"] = 3076.0

        # 构造抗跌的科创50与券商代理 (最后3日明显跑赢上证)
        kc_closes = [c * 0.35 for c in closes[:-3]] + [closes[-4] * 0.35 * 1.005, closes[-4] * 0.35 * 1.012, closes[-4] * 0.35 * 1.018]
        df_kc = _make_bars_from_closes(kc_closes, vols=vols, spread=0.004)
        df_kc["date"] = df_sh["date"]

        res_eve = _compute_single_day_features(
            df_sh,
            len(df_sh) - 1,
            df_kc=df_kc,
            extra_live={"cross_market": {"warm_count": 2, "summary": "恒科+1.2% A50+0.6%"}},
        )
        self.assertEqual(res_eve["stage"], "MARKET_BOTTOM_EVE")
        self.assertGreaterEqual(res_eve["left_hit_count"], 3)
        self.assertEqual(res_eve["target_pos"], "25% ~ 40%")

        # 2) 次日突发标志性放量中大阳吞没 (IGNITION_CONFIRM)
        closes_ign = closes + [3165.0]  # +2.46% 大阳吞没近4日高点
        vols_ign = vols + [1_150_000.0]  # 较前5日40万明显爆量 >2.5x
        df_sh_ign = _make_bars_from_closes(closes_ign, vols=vols_ign, spread=0.002)
        df_sh_ign.loc[df_sh_ign.index[-1], "open"] = 3091.0
        df_sh_ign.loc[df_sh_ign.index[-1], "close"] = 3165.0
        df_sh_ign.loc[df_sh_ign.index[-1], "high"] = 3168.0
        df_sh_ign.loc[df_sh_ign.index[-1], "low"] = 3090.0

        kc_ign = kc_closes + [kc_closes[-1] * 1.032]
        df_kc_ign = _make_bars_from_closes(kc_ign, vols=vols_ign, spread=0.004)
        df_kc_ign["date"] = df_sh_ign["date"]

        res_ign = _compute_single_day_features(
            df_sh_ign,
            len(df_sh_ign) - 1,
            df_kc=df_kc_ign,
            extra_live={"pulse_avg_vol_ratio": 1.85, "up_ratio_pct": 84.5, "limit_down": 2},
        )
        self.assertEqual(res_ign["stage"], "IGNITION_CONFIRM")
        self.assertGreaterEqual(res_ign["ignition_hit_count"], 3)
        self.assertEqual(res_ign["target_pos"], "50% ~ 70%")

        # 3) 高位上升常态 (NORMAL, 严禁误报抄底)
        bull_closes = [3000.0 + i * 5.0 for i in range(80)]
        df_bull = _make_bars_from_closes(bull_closes, spread=0.004)
        res_bull = _compute_single_day_features(df_bull, len(df_bull) - 1)
        self.assertEqual(res_bull["stage"], "NORMAL")

    def test_backtest_insufficient_and_build_with_temp_anchor_file(self):
        # 样本过短回测诚实返回 insufficient_data
        short_df = _make_bars_from_closes([3000.0 + i for i in range(100)])
        bt_short = run_point_in_time_backtest(short_df)
        self.assertEqual(bt_short["status"], "insufficient_data")

        # 带虚假新闻引擎与临时锚文件测试 BottomSignalEngine.build()
        with tempfile.TemporaryDirectory() as tmpdir:
            anchor_file = os.path.join(tmpdir, "policy_anchors.json")

            class _FakeNews:
                def get_snapshot(self):
                    return {
                        "items": [{
                            "region": "china",
                            "title": "央行宣布降准0.5个百分点支持资本市场",
                            "summary": "释放长期流动性",
                            "published_at": "2026-11-18 17:00:00",
                            "interp": {"importance": 88, "a_share_dir": "利好"},
                        }]
                    }

            class _FakeIce:
                def fetch_index_daily(self, symbol, count=1800):
                    closes = [3400.0] * 50 + _interp_segment(3400.0, 3120.0, 30)
                    vols = [1_000_000.0] * 50 + [400_000.0] * 30
                    return _make_bars_from_closes(closes, vols=vols, start_date="2026-08-01")

                def fetch_margin_history(self, count=2500):
                    return pd.DataFrame()

                def fetch_live_sentiment(self):
                    return {"up_count": 2200, "down_count": 2500, "flat_count": 100, "limit_down": 5}

            eng = BottomSignalEngine(
                ice_engine=_FakeIce(),
                news_engine=_FakeNews(),
                anchor_path=anchor_file,
            )
            out = eng.build()
            self.assertTrue(out["available"])
            self.assertTrue(os.path.exists(anchor_file))
            self.assertIsNotNone(out["policy_anchor"])
            self.assertEqual(len(out["ladder_plan"]), 4)
            txt = json.dumps(out, ensure_ascii=False)
            self.assertNotIn("高胜率", txt)
            self.assertNotIn("多头期望", txt)


if __name__ == "__main__":
    unittest.main()

