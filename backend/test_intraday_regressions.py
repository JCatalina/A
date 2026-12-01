"""盘中数据分析与情绪监控引擎 — 完全离线纯函数与风控闸门回归测试"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from intraday_engine import (
    _parse_qq_boards,
    analyze_board_history_and_excess,
    build_board_leadership_roles,
    qq_multiday_to_trends,
    compute_turnover_comparison,
    parse_zdfenbu,
    summarize_limit_pools,
    compare_zt_themes,
    identify_main_attack,
    compute_sentiment_score,
    evaluate_participation_decision,
)


class TestTurnoverComparison(unittest.TestCase):
    def test_turnover_same_time_and_estimate(self):
        # 昨日 3 个时间点: 09:30(1000亿), 10:30(3000亿), 15:00(10000亿)
        # 今日 2 个时间点: 09:30(1200亿), 10:30(3600亿) -> 同刻+20%, 预计全天=12000亿
        sh = [
            "2026-11-26 09:30,0,0,0,0,0,50000000000,0",
            "2026-11-26 10:30,0,0,0,0,0,100000000000,0",
            "2026-11-26 15:00,0,0,0,0,0,350000000000,0",
            "2026-11-27 09:30,0,0,0,0,0,60000000000,0",
            "2026-11-27 10:30,0,0,0,0,0,120000000000,0",
        ]
        sz = [
            "2026-11-26 09:30,0,0,0,0,0,50000000000,0",
            "2026-11-26 10:30,0,0,0,0,0,100000000000,0",
            "2026-11-26 15:00,0,0,0,0,0,350000000000,0",
            "2026-11-27 09:30,0,0,0,0,0,60000000000,0",
            "2026-11-27 10:30,0,0,0,0,0,120000000000,0",
        ]
        res = compute_turnover_comparison(sh, sz, "2026-11-27", "2026-11-26", ma5_yi=11000.0)
        self.assertTrue(res["available"])
        self.assertAlmostEqual(res["today_cum_yi"], 3600.0)
        self.assertAlmostEqual(res["prev_same_time_yi"], 3000.0)
        self.assertAlmostEqual(res["same_time_diff_yi"], 600.0)
        self.assertAlmostEqual(res["same_time_diff_pct"], 20.0)
        self.assertAlmostEqual(res["prev_full_yi"], 10000.0)
        self.assertAlmostEqual(res["estimated_full_yi"], 12000.0)
        self.assertFalse(res["is_final"])
        self.assertFalse(res["early_estimate"])
        self.assertEqual(res["volume_label"], "明显放量")

    def test_early_estimate_flag(self):
        sh = ["2026-11-27 09:32,0,0,0,0,0,50000000000,0"]
        res = compute_turnover_comparison(sh, [], "2026-11-27", "2026-11-26")
        self.assertTrue(res["available"])
        self.assertTrue(res["early_estimate"])

    def test_empty_returns_unavailable(self):
        res = compute_turnover_comparison([], [], "2026-11-27", "2026-11-26")
        self.assertFalse(res["available"])


class TestZDFenBu(unittest.TestCase):
    def test_parse_zdfenbu(self):
        fb = [{"-10": 10}, {"-6": 40}, {"-2": 100}, {"0": 50}, {"2": 300}, {"7": 90}, {"10": 10}]
        res = parse_zdfenbu(fb)
        self.assertTrue(res["available"])
        self.assertEqual(res["total"], 600)
        self.assertEqual(res["up"], 400)
        self.assertEqual(res["down"], 150)
        self.assertEqual(res["flat"], 50)
        self.assertEqual(res["gt5"], 100)
        self.assertEqual(res["lt5"], 50)
        self.assertEqual(res["gt5_lt5_diff"], 50)
        self.assertTrue(res["median_estimated"])
        self.assertAlmostEqual(res["up_ratio"], 66.7, places=1)


class TestLimitPoolsAndThemes(unittest.TestCase):
    def test_summarize_limit_pools_and_theme_compare(self):
        zt = [
            {"c": "300001", "n": "创业涨停", "hybk": "电子", "zdp": 20.0, "fbt": 93500, "fund": 2e8, "lbc": 3, "zbc": 0},
            {"c": "600001", "n": "主板首板", "hybk": "电子", "zdp": 10.0, "fbt": 101500, "fund": 1e8, "lbc": 1, "zbc": 1},
            {"c": "000002", "n": "二板股", "hybk": "软件", "zdp": 10.0, "fbt": 92500, "fund": 3e8, "lbc": 2, "zbc": 0},
        ]
        zb = [{"c": "000003", "n": "炸板股", "hybk": "电子", "zdp": 6.5, "fbt": 94000, "zbc": 2}]
        dt = [{"c": "000004", "n": "跌停股", "hybk": "地产", "zdp": -10.0, "fund": 5e7, "days": 2}]
        yzt = [
            {"c": "600010", "n": "大肉", "hybk": "电子", "zdp": 8.0, "ylbc": 2, "amount": 5e8, "hs": 10.0},
            {"c": "600011", "n": "小肉", "hybk": "电子", "zdp": 2.0, "ylbc": 1, "amount": 2e8, "hs": 5.0},
            {"c": "600012", "n": "核按钮", "hybk": "地产", "zdp": -8.0, "ylbc": 2, "amount": 3e8, "hs": 8.0},
            {"c": "600013", "n": "大面", "hybk": "地产", "zdp": -5.5, "ylbc": 1, "amount": 2e8, "hs": 6.0},
        ]
        qs = [{"c": "300001", "nh": 1}]
        res = summarize_limit_pools(3, zt, 1, zb, 1, dt, 4, yzt, 1, qs)
        self.assertTrue(res["available"])
        self.assertEqual(res["limit_up"], 3)
        self.assertEqual(res["limit_up_20cm"], 1)
        self.assertEqual(res["max_board"], 3)
        self.assertEqual(res["continuous"], 2)
        self.assertAlmostEqual(res["seal_rate"], 75.0)
        self.assertAlmostEqual(res["promotion_rate"], 50.0)
        self.assertEqual(res["big_loss_count"], 2)
        self.assertEqual(res["nuke_count"], 1)
        self.assertAlmostEqual(res["big_loss_rate"], 50.0)
        self.assertAlmostEqual(res["prev_zt_up_ratio"], 50.0)
        self.assertEqual(res["new_high_count"], 1)

        cmp_rows = compare_zt_themes(res["industries"], [{"name": "电子", "count": 4}, {"name": "医药", "count": 3}])
        by_name = {r["name"]: r for r in cmp_rows}
        self.assertEqual(by_name["电子"]["status"], "主线延续")
        self.assertEqual(by_name["医药"]["status"], "昨日退潮")

    def test_main_attack_and_continuity(self):
        c_in = [
            {"kind": "概念", "name": "华为海思", "pct": 4.2, "net_yi": 45.0, "net_ratio_pct": 12.0, "leader_name": "A", "leader_pct": 10.0},
            {"kind": "概念", "name": "低空经济", "pct": 2.1, "net_yi": 18.0, "net_ratio_pct": 5.0, "leader_name": "B", "leader_pct": 5.0},
        ]
        prev_arc = {
            "themes": {
                "concept_inflow": [{"name": "华为海思", "pct": 3.0, "net_yi": 30.0}, {"name": "旧热点", "pct": 2.5, "net_yi": 20.0}],
                "concept_hot": [],
            }
        }
        res = identify_main_attack(c_in, [], [], [], [{"name": "华为海思", "count": 4}], prev_archive=prev_arc)
        self.assertTrue(res["prev_theme_archive_available"])
        self.assertEqual(res["main_attack"][0]["name"], "华为海思")
        self.assertEqual(res["main_attack"][0]["continuity_tag"], "主线延续")
        self.assertEqual(res["main_attack"][1]["continuity_tag"], "今日新发酵")
        self.assertTrue(any(x["name"] == "旧热点" for x in res["prev_hot_tracking"]))

        res_no_arc = identify_main_attack(c_in, [], [], [], [{"name": "华为海思", "count": 4}], prev_archive=None)
        self.assertFalse(res_no_arc["prev_theme_archive_available"])

    def test_noise_concept_filtered_and_synonym_zt_matched(self):
        c_in = [
            {"kind": "概念", "name": "股权激励", "pct": 3.0, "net_yi": 200.0, "net_ratio_pct": 15.0, "leader_name": "X", "leader_pct": 10.0},
            {"kind": "概念", "name": "融资融券", "pct": 1.0, "net_yi": 190.0, "net_ratio_pct": 10.0, "leader_name": "Y", "leader_pct": 10.0},
            {"kind": "概念", "name": "华为海思", "pct": 7.5, "net_yi": 80.0, "net_ratio_pct": 25.0, "leader_name": "诚迈科技", "leader_pct": 20.0},
            {"kind": "概念", "name": "光伏", "pct": 4.0, "net_yi": 60.0, "net_ratio_pct": 15.0, "leader_name": "A", "leader_pct": 10.0},
            {"kind": "概念", "name": "光伏概念", "pct": 5.5, "net_yi": 70.0, "net_ratio_pct": 18.0, "leader_name": "B", "leader_pct": 20.0},
        ]
        zt_ind = [{"name": "半导体", "count": 6}, {"name": "光伏设备", "count": 4}]
        res = identify_main_attack(c_in, [], [], [], zt_ind, prev_archive=None)
        names_in = [x["name"] for x in res["concept_inflow"]]
        self.assertNotIn("股权激励", names_in)
        self.assertNotIn("融资融券", names_in)
        hisi = next(x for x in res["concept_inflow"] if x["name"] == "华为海思")
        self.assertEqual(hisi["zt_count"], 6)
        atk_names = [x["name"] for x in res["main_attack"]]
        # 光伏与光伏概念近义去重只保留一个
        self.assertEqual(sum(1 for n in atk_names if "光伏" in n), 1)

    def test_qq_boards_unit_and_family_dedup(self):
        qq_raw = [
            {"code": "pt01801081", "name": "半导体", "stock_type": "BK-HY-2", "zdf": "15.23", "zljlr": "2329900", "turnover": "10000000", "lzg": {"code": "sh688", "name": "龙一", "zdf": "20.0"}},
            {"code": "pt02021291", "name": "华为概念", "stock_type": "BK-GN", "zdf": "9.53", "zljlr": "4573200", "turnover": "20000000"},
            {"code": "pt02031390", "name": "国家大基金持股", "stock_type": "BK-GN-FG", "zdf": "14.88", "zljlr": "999999", "turnover": "500000"},
        ]
        hy = _parse_qq_boards([qq_raw[0]], "行业")
        self.assertAlmostEqual(hy[0]["net_yi"], 232.99)
        self.assertAlmostEqual(hy[0]["net_ratio_pct"], 23.3)
        gn = _parse_qq_boards(qq_raw[1:], "概念")
        self.assertEqual([g["name"] for g in gn], ["华为概念"])  # BK-GN-FG 风格指数被剔除
        c_in = [
            {"kind": "概念", "name": "华为海思", "pct": 11.0, "net_yi": 120.0, "leader_pct": 20.0},
            {"kind": "概念", "name": "华为概念", "pct": 9.5, "net_yi": 160.0, "leader_pct": 10.0},
        ]
        res = identify_main_attack(c_in, [], hy, [], [{"name": "半导体", "count": 10}])
        atk = [x["name"] for x in res["main_attack"]]
        self.assertEqual(atk[0], "半导体")
        self.assertLessEqual(sum(1 for n in atk if "华为" in n), 1)


class TestSentimentAndRiskGates(unittest.TestCase):
    @staticmethod
    def _healthy_inputs():
        turnover = {"available": True, "same_time_ratio": 1.15, "estimated_full_yi": 13500.0, "prev_full_yi": 12000.0}
        lim_today = {
            "available": True, "limit_up": 85, "limit_down": 1, "broken": 10, "seal_rate": 89.5,
            "max_board": 6, "promotion_rate": 28.0, "prev_zt_avg_pct": 2.8, "prev_zt_up_ratio": 75.0,
            "prev_lianban_avg_pct": 3.2, "big_loss_rate": 4.0, "nuke_count": 0, "top3_theme_share_pct": 42.0,
        }
        lim_prev = {"available": True, "limit_down": 3, "seal_rate": 78.0, "prev_zt_avg_pct": 1.4}
        breadth = {"available": True, "up": 3800, "down": 1100, "up_ratio": 74.0, "gt5": 280, "lt5": 20, "prev_up_ratio": 58.0}
        cf = {"available": True, "main_yi": 180.0, "small_yi": -90.0, "prev_main_yi": 40.0}
        style = {"sh_pct": 0.9, "small_vs_large": 0.8, "growth_vs_def": 1.1}
        themes = {"main_attack": [{"name": "半导体", "net_yi": 60.0, "pct": 4.5}]}
        return turnover, lim_today, lim_prev, breadth, cf, style, themes

    def test_all_green_returns_active(self):
        tv, lt, lp, br, cf, st, th = self._healthy_inputs()
        sc_t = compute_sentiment_score(lt, br, tv, cf, th, is_prev=False)
        sc_p = compute_sentiment_score(lp, br, tv, cf, th, is_prev=True)
        dec = evaluate_participation_decision(tv, lt, lp, br, cf, st, th, sc_t, sc_p, [{"time": "10:00", "score": 76.0}, {"time": "10:30", "score": 78.0}])
        self.assertEqual(dec["level"], "active")
        self.assertEqual(dec["block_count"], 0)
        self.assertTrue(all(g.get("rule_text") for g in dec["gates"]))
        self.assertIn("四档判定口径", dec["rule_summary"])

    def test_block_gates_force_no_go(self):
        # 逐项检验 6 大红灯熔断场景均必须强制判为 no_go (不参与)
        scenarios = [
            ("跌停>=15", lambda tv, lt, br: lt.update({"limit_down": 18})),
            ("昨涨停均跌<-1%", lambda tv, lt, br: lt.update({"prev_zt_avg_pct": -1.6})),
            ("封板率<60%", lambda tv, lt, br: lt.update({"seal_rate": 52.0, "broken": 65})),
            ("上涨占比<30%", lambda tv, lt, br: br.update({"up_ratio": 24.0})),
            ("放量派发", lambda tv, lt, br: (tv.update({"same_time_ratio": 1.35}), br.update({"up_ratio": 32.0}))),
        ]
        for label, mutator in scenarios:
            tv, lt, lp, br, cf, st, th = self._healthy_inputs()
            mutator(tv, lt, br)
            sc_t = compute_sentiment_score(lt, br, tv, cf, th, is_prev=False)
            sc_p = compute_sentiment_score(lp, br, tv, cf, th, is_prev=True)
            dec = evaluate_participation_decision(tv, lt, lp, br, cf, st, th, sc_t, sc_p, [])
            self.assertEqual(dec["level"], "no_go", f"场景 {label} 必须触发禁手观望")
            self.assertGreaterEqual(dec["block_count"], 1, f"场景 {label} 必须至少有1个红灯闸门")

    def test_intraday_drawdown_triggers_no_go(self):
        tv, lt, lp, br, cf, st, th = self._healthy_inputs()
        sc_t = compute_sentiment_score(lt, br, tv, cf, th, is_prev=False)
        sc_p = compute_sentiment_score(lp, br, tv, cf, th, is_prev=True)
        # 盘中曾冲高到 95 分, 当前回落超过 12 分 -> 稳定性熔断
        timeline = [{"time": "09:45", "score": 95.0}, {"time": "10:30", "score": 92.0}]
        dec = evaluate_participation_decision(tv, lt, lp, br, cf, st, th, sc_t, sc_p, timeline)
        self.assertEqual(dec["level"], "no_go")
        stab = next(g for g in dec["gates"] if g["key"] == "stability_gate")
        self.assertEqual(stab["status"], "block")

    def test_missing_dimensions_renormalize(self):
        sc = compute_sentiment_score(
            {"limit_up": 50, "seal_rate": 75.0, "max_board": 4, "promotion_rate": 20.0},
            {"available": False},
            {"available": False},
            {"available": False},
            {},
            is_prev=False,
        )
        self.assertTrue(sc["available"])
        self.assertGreater(sc["score"], 0.0)
        self.assertLessEqual(sc["score"], 100.0)
        self.assertEqual(sc["used_dims"], 1)

    def test_qq_multiday_to_trends_and_turnover_comparison(self):
        # 构造昨日+今日两日腾讯 day/query 累计成交额(元), 测试差分还原与同刻对比
        sh_days = [
            {"date": "20261126", "data": [
                "0930 3490.00 1000 50000000000.0",
                "1030 3480.00 3000 150000000000.0",
                "1500 3476.88 9000 500000000000.0",
            ]},
            {"date": "20261127", "data": [
                "0930 3482.00 1200 60000000000.0",
                "1030 3510.00 3600 180000000000.0",
            ]},
        ]
        sz_days = [
            {"date": "20261126", "data": [
                "0930 10100.00 1000 50000000000.0",
                "1030 10120.00 3000 150000000000.0",
                "1500 10084.04 9000 500000000000.0",
            ]},
            {"date": "20261127", "data": [
                "0930 10121.00 1200 60000000000.0",
                "1030 10300.00 3600 180000000000.0",
            ]},
        ]
        sh_tr = qq_multiday_to_trends(sh_days)
        sz_tr = qq_multiday_to_trends(sz_days)
        self.assertEqual(len(sh_tr), 5)
        res = compute_turnover_comparison(sh_tr, sz_tr, "2026-11-27", "2026-11-26")
        self.assertTrue(res["available"])
        self.assertEqual(res["latest_time"], "10:30")
        self.assertEqual(res["today_cum_yi"], 3600.0)
        self.assertEqual(res["prev_same_time_yi"], 3000.0)
        self.assertEqual(res["same_time_diff_yi"], 600.0)
        self.assertGreater(len(res["series"]), 0)

    def test_board_history_excess_and_noise_filter_roles(self):
        # 1. 测试近 5 日板块超额与放量倍数
        bk = [
            ["2026-11-20", "100", "100", "101", "99", "100", {}, "1.0", "1000000"],
            ["2026-11-23", "100", "104", "105", "100", "100", {}, "1.2", "1100000"],
            ["2026-11-24", "104", "105", "106", "103", "100", {}, "1.1", "1050000"],
            ["2026-11-25", "105", "101", "105", "100", "100", {}, "1.0", "980000"],
            ["2026-11-26", "101", "103", "104", "100", "100", {}, "1.1", "1000000"],
            ["2026-11-27", "103", "115", "116", "103", "100", {}, "1.8", "1800000"],
        ]
        bench = [
            ["2026-11-20", "100", "100", "100", "100", "100"],
            ["2026-11-23", "100", "101", "101", "100", "100"],
            ["2026-11-24", "101", "100.5", "101", "100", "100"],
            ["2026-11-25", "100.5", "98", "100.5", "97.5", "100"],  # 深跌日 -2.49%
            ["2026-11-26", "98", "97.5", "98", "97", "100"],
            ["2026-11-27", "97.5", "101", "101", "97.5", "100"],    # 反弹日 +3.59%
        ]
        stats = analyze_board_history_and_excess(
            bk, bench,
            {"pct": 11.65, "net_yi": 150.0, "net_d5_yi": 200.0, "amount_yi": 180.0, "zt_count": 10, "attack_score": 85.0, "stock_count": 101},
            market_turnover_yi=2000.0, total_zt_count=100, early_zt_count=2, first_seal_time="09:37",
        )
        self.assertEqual(len(stats["days_5"]), 5)
        self.assertTrue(any(d["is_deep_drop"] for d in stats["days_5"]))
        self.assertGreater(stats["amt_ratio_prev"], 1.5)
        self.assertEqual(stats["market_share_pct"], 9.0)
        self.assertEqual(stats["zt_share_pct"], 10.0)

        # 2. 测试成分股屏蔽小微盘(<35亿)/低成交(<3亿)并识别资金/权重/先手/连板/弹性龙头
        raw_stocks = [
            {"code": "sz001111", "name": "小微垃圾跟风", "zxj": "12.0", "zdf": "10.0", "turnover": "12000", "ltsz": "14.0", "hsl": "12.0"},
            {"code": "sz001112", "name": "低成交僵尸", "zxj": "10.0", "zdf": "10.0", "turnover": "8000", "ltsz": "50.0", "hsl": "1.2"},
            {"code": "sz002229", "name": "中贝通信", "zxj": "25.0", "zdf": "10.03", "turnover": "120000", "ltsz": "82.0", "hsl": "5.0"},
            {"code": "sz002999", "name": "快克智能", "zxj": "30.0", "zdf": "10.02", "turnover": "90000", "ltsz": "111.0", "hsl": "4.0"},
            {"code": "sz300308", "name": "中际旭创", "zxj": "516.0", "zdf": "19.25", "turnover": "3130000", "ltsz": "5694.0", "hsl": "6.0"},
            {"code": "sh601138", "name": "工业富联", "zxj": "25.0", "zdf": "9.15", "turnover": "860000", "ltsz": "8880.0", "hsl": "1.0"},
            {"code": "sz300999", "name": "蘅东光", "zxj": "80.0", "zdf": "20.5", "turnover": "150000", "ltsz": "138.0", "hsl": "12.1"},
        ]
        zt_map = {
            "002229": {"seal_time": "09:37", "fbt_raw": 93700, "fund_yi": 0.9, "open_times": 2, "board": 1},
            "002999": {"seal_time": "13:29", "fbt_raw": 132900, "fund_yi": 0.2, "open_times": 0, "board": 2},
        }
        roles = build_board_leadership_roles(raw_stocks, zt_stock_map=zt_map)
        self.assertEqual(roles["filtered_small_cap"], 1)
        self.assertEqual(roles["filtered_low_amt"], 1)
        names = [c["name"] for c in roles["role_cards"]]
        self.assertNotIn("小微垃圾跟风", names)
        self.assertNotIn("低成交僵尸", names)
        badges = {c["name"]: c["badge"] for c in roles["role_cards"]}
        self.assertIn("09:37先手封板", badges["中贝通信"])
        self.assertEqual(badges["快克智能"], "2连板")
        self.assertEqual(badges["中际旭创"], "资金龙头")
        self.assertEqual(badges["工业富联"], "权重龙头")
        self.assertEqual(badges["蘅东光"], "弹性前排")

    def test_intraday_historical_replay_archive_and_reconstruct(self):
        import json
        import tempfile
        from engines.intraday.engine import IntradaySentimentEngine

        with tempfile.TemporaryDirectory() as tmpdir:
            eng = IntradaySentimentEngine(cache_dir=tmpdir)
            eng._index_daily_kline = lambda secid, count=30: [
                {"date": "2026-11-24", "close": 3480.0, "amount": 6000e8, "pct": 0.2},
                {"date": "2026-11-25", "close": 3476.0, "amount": 6500e8, "pct": -0.1},
                {"date": "2026-11-26", "close": 3477.0, "amount": 6100e8, "pct": 0.03},
                {"date": "2026-11-27", "close": 3606.0, "amount": 9200e8, "pct": 3.71},
            ]
            # 1. 命中全量收盘存档 full_{date}.json 时直接读盘返回并标记 replay
            full_path = os.path.join(tmpdir, "full_2026-11-26.json")
            with open(full_path, "w", encoding="utf-8") as f:
                json.dump({
                    "date": "2026-11-26", "prev_date": "2026-11-25", "phase": "closed",
                    "sentiment": {"score": 71.5, "label": "偏强"},
                }, f, ensure_ascii=False)
            archived_list = eng.archived_intraday_dates()
            self.assertIn("2026-11-26", archived_list["full"])
            hit = eng.build_intraday(target_date="2026-11-26")
            self.assertTrue(hit["is_replay"])
            self.assertEqual(hit["phase"], "replay")
            self.assertEqual(hit["replay_coverage"]["source"], "full_archive")
            self.assertNotIn("intraday", eng._mem)

            # 2. 无 full_{date}.json 时基于点时间历史重算，缺分时维度时动态降级且不污染实时缓存键
            eng.fetch_turnover_comparison = lambda *a, **kw: {
                "available": True, "is_final": True, "early_estimate": False,
                "today_cum_yi": 16000.0, "estimated_full_yi": 16000.0, "prev_full_yi": 14000.0,
                "same_time_diff_pct": 14.3, "volume_label": "放量", "series": [],
            }
            eng.fetch_limit_comparison = lambda *a, **kw: {
                "today": {"available": False}, "prev": {"available": False},
            }
            eng.fetch_breadth = lambda *a, **kw: {"available": True, "up": 3500, "down": 1500, "up_ratio": 70.0, "median_pct": 1.2}
            eng.fetch_capital_flow = lambda *a, **kw: {"available": True, "main_net_yi": 120.0, "series": []}
            eng.fetch_themes_and_main_attack = lambda *a, **kw: {"available": False, "top_concepts": [], "main_attack": []}
            eng.fetch_indices_and_style = lambda *a, **kw: {"available": True, "indices": [], "style": {}}
            rec = eng.build_intraday(target_date="2026-11-25")
            self.assertTrue(rec["is_replay"])
            self.assertEqual(rec["phase"], "replay")
            self.assertEqual(rec["replay_coverage"]["source"], "reconstructed")
            self.assertIsNotNone(rec["sentiment"]["score"])
            self.assertNotIn("intraday", eng._mem)


if __name__ == "__main__":
    unittest.main()

