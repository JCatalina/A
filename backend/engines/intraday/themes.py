"""
盘中板块解析、5日超额/抗跌分析、大资金角色分层与主攻方向三因子识别（纯函数）
"""
from __future__ import annotations

import statistics
from typing import Any, Dict, List, Optional, Tuple

from core.market_rules import is_limit_up_pct
from engines.intraday.utils import _THEME_SYNONYM_CLUSTERS, _f, _is_noise_concept, _r, _same_theme_family


def _parse_sina_boards(rows: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    out = []
    for x in rows or []:
        if not isinstance(x, dict) or not x.get("name"):
            continue
        net_raw = _f(x.get("netamount"))
        in_raw = _f(x.get("inamount"))
        out_raw = _f(x.get("outamount"))
        pct_raw = _f(x.get("avg_changeratio"))
        ratio_raw = _f(x.get("ratioamount"))
        ts_pct_raw = _f(x.get("ts_changeratio"))
        out.append({
            "kind": kind,
            "code": x.get("category") or "",
            "name": str(x.get("name") or ""),
            "pct": _r(pct_raw * 100, 2) if pct_raw is not None else None,
            "net_yi": _r(net_raw / 1e8, 2) if net_raw is not None else None,
            "in_yi": _r(in_raw / 1e8, 2) if in_raw is not None else None,
            "out_yi": _r(out_raw / 1e8, 2) if out_raw is not None else None,
            "net_ratio_pct": _r(ratio_raw * 100, 2) if ratio_raw is not None else None,
            "turnover": _r(_f(x.get("turnover")), 2),
            "leader_code": x.get("ts_symbol") or "",
            "leader_name": x.get("ts_name") or "",
            "leader_pct": _r(ts_pct_raw * 100, 2) if ts_pct_raw is not None else None,
        })
    return out


def _parse_qq_boards(rows: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    """解析腾讯自选股板块接口 (hy2 申万二级 / gn 概念); zljlr 与 turnover 单位均为万元 -> 亿元"""
    out = []
    for x in rows or []:
        if not isinstance(x, dict) or not x.get("name"):
            continue
        if kind == "概念" and x.get("stock_type") != "BK-GN":
            continue
        net_wan = _f(x.get("zljlr"))
        net_d5_wan = _f(x.get("zljlr_d5"))
        net_d20_wan = _f(x.get("zljlr_d20"))
        in_wan = _f(x.get("zllr"))
        out_wan = _f(x.get("zllc"))
        turn_wan = _f(x.get("turnover"))
        net_yi = _r(net_wan / 10000.0, 2) if net_wan is not None else None
        net_d5_yi = _r(net_d5_wan / 10000.0, 2) if net_d5_wan is not None else None
        net_d20_yi = _r(net_d20_wan / 10000.0, 2) if net_d20_wan is not None else None
        turn_yi = (turn_wan / 10000.0) if (turn_wan is not None and turn_wan > 0) else None
        net_ratio = _r((net_yi / turn_yi) * 100.0, 2) if (net_yi is not None and turn_yi) else None
        zgb = str(x.get("zgb") or "")
        up_cnt, total_cnt = None, None
        if "/" in zgb:
            p_a, p_b = zgb.split("/", 1)
            up_cnt = int(_f(p_a) or 0)
            total_cnt = int(_f(p_b) or 0)
        lzg = x.get("lzg") if isinstance(x.get("lzg"), dict) else {}
        out.append({
            "kind": kind,
            "code": str(x.get("code") or ""),
            "name": str(x.get("name") or ""),
            "pct": _r(_f(x.get("zdf")), 2),
            "pct_d5": _r(_f(x.get("zdf_d5")), 2),
            "pct_d20": _r(_f(x.get("zdf_d20")), 2),
            "net_yi": net_yi,
            "net_d5_yi": net_d5_yi,
            "net_d20_yi": net_d20_yi,
            "in_yi": _r(in_wan / 10000.0, 2) if in_wan is not None else None,
            "out_yi": _r(out_wan / 10000.0, 2) if out_wan is not None else None,
            "amount_yi": _r(turn_yi, 2) if turn_yi is not None else None,
            "float_cap_yi": _r(_f(x.get("ltsz")), 1),
            "net_ratio_pct": net_ratio,
            "turnover": _r(_f(x.get("hsl")), 2),
            "up_down_str": zgb,
            "up_count": up_cnt,
            "stock_count": total_cnt,
            "leader_code": str(lzg.get("code") or ""),
            "leader_name": str(lzg.get("name") or ""),
            "leader_pct": _r(_f(lzg.get("zdf")), 2),
            "source": "qq",
        })
    return out


def analyze_board_history_and_excess(
    board_klines: List[List[Any]],
    bench_klines: List[List[Any]],
    board_meta: Dict[str, Any],
    market_turnover_yi: Optional[float] = None,
    total_zt_count: int = 0,
    early_zt_count: int = 0,
    first_seal_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    基于板块 65 日K线与基准指数日K线计算:
    - 近 5 日逐日实涨/相对基准超额/环境标签 (涨/跌/深跌/反弹)
    - 带盘凭证 / 抗跌与承接 / 主线定级
    """
    def _parse_klines(raw: List[List[Any]]) -> Dict[str, Dict[str, float]]:
        mp: Dict[str, Dict[str, float]] = {}
        prev_c: Optional[float] = None
        for r in raw or []:
            if not isinstance(r, list) or len(r) < 3:
                continue
            d = str(r[0])[:10]
            o = _f(r[1])
            c = _f(r[2])
            amt_w = _f(r[8]) if len(r) > 8 else None
            if c is None or c <= 0:
                continue
            pct = ((c / prev_c - 1.0) * 100.0) if (prev_c and prev_c > 0) else 0.0
            intraday = ((c / o - 1.0) * 100.0) if (o and o > 0) else pct
            mp[d] = {
                "open": o or c,
                "close": c,
                "pct": pct,
                "intraday": intraday,
                "amt_yi": (amt_w / 10000.0) if (amt_w is not None and amt_w >= 0) else None,
            }
            prev_c = c
        return mp

    b_map = _parse_klines(board_klines)
    idx_map = _parse_klines(bench_klines)
    common_dates = sorted(set(b_map) & set(idx_map))

    days_5: List[Dict[str, Any]] = []
    pct_5d = board_meta.get("pct_d5")
    excess_5d = None
    excess_20d = None
    outperform_6 = 0
    rounds_6 = 0
    deep_drop_day = None
    prev_round_excess = None
    pre_drop_excess = None
    pre_drop_hits = 0
    pre_drop_total = 0
    amt_ratio_prev = None
    amt_ratio_ma60 = None
    intraday_pct = board_meta.get("pct")
    excess_today = None

    if len(common_dates) >= 2:
        last_d = common_dates[-1]
        today_bar = b_map[last_d]
        today_bench = idx_map[last_d]
        intraday_pct = _r(today_bar["intraday"], 2)
        excess_today = _r(today_bar["pct"] - today_bench["pct"], 2)

        cur_amt = board_meta.get("amount_yi") or today_bar.get("amt_yi")
        hist_amts = [b_map[d]["amt_yi"] for d in common_dates[:-1] if b_map[d].get("amt_yi") and b_map[d]["amt_yi"] > 0]
        if cur_amt and hist_amts:
            amt_ratio_prev = _r(cur_amt / hist_amts[-1], 2)
            base_60 = statistics.mean(hist_amts[-60:])
            if base_60 > 0:
                amt_ratio_ma60 = _r(cur_amt / base_60, 2)

        recent6 = common_dates[-6:]
        recent5 = common_dates[-5:]
        prev_b_pct = None
        for d in recent6:
            bp = b_map[d]["pct"]
            ip = idx_map[d]["pct"]
            ex = bp - ip
            if ip <= -1.2:
                env = "深跌"
            elif ip < -0.25:
                env = "跌"
            elif ip >= 1.5 or (prev_b_pct is not None and prev_b_pct <= -0.8 and ip >= 0.4):
                env = "反弹"
            elif ip > 0.25:
                env = "涨"
            else:
                env = "平"
            prev_b_pct = ip
            if d in recent5:
                days_5.append({
                    "date": d,
                    "md": d[5:],
                    "env": env,
                    "is_deep_drop": env == "深跌",
                    "pct": _r(bp, 2),
                    "bench_pct": _r(ip, 2),
                    "excess_pct": _r(ex, 1),
                })

        rounds_6 = len(recent6)
        outperform_6 = sum(1 for d in recent6 if (b_map[d]["pct"] - idx_map[d]["pct"]) > 0)
        for pos in range(len(recent6) - 2, -1, -1):
            d = recent6[pos]
            ip = idx_map[d]["pct"]
            ex = b_map[d]["pct"] - ip
            if ip <= -1.2 and deep_drop_day is None:
                deep_drop_day = {"md": d[5:], "excess_pct": _r(ex, 2)}
                pre_slice = recent6[:pos]
                if pre_slice:
                    pre_drop_total = len(pre_slice)
                    pre_drop_hits = sum(1 for pd_ in pre_slice if b_map[pd_]["pct"] > idx_map[pd_]["pct"])
                    pre_drop_excess = _r(statistics.mean(b_map[pd_]["pct"] - idx_map[pd_]["pct"] for pd_ in pre_slice), 2)
                if pos > 0:
                    prev_round_excess = _r(b_map[recent6[pos - 1]]["pct"] - idx_map[recent6[pos - 1]]["pct"], 2)
                break
        if prev_round_excess is None and len(recent6) >= 2:
            d_prev = recent6[-2]
            prev_round_excess = _r(b_map[d_prev]["pct"] - idx_map[d_prev]["pct"], 2)

        if len(common_dates) >= 6:
            c0 = b_map[common_dates[-6]]["close"]
            i0 = idx_map[common_dates[-6]]["close"]
            c1 = today_bar["close"]
            i1 = today_bench["close"]
            if c0 > 0 and i0 > 0:
                p5 = (c1 / c0 - 1.0) * 100.0
                ip5 = (i1 / i0 - 1.0) * 100.0
                pct_5d = _r(p5, 2)
                excess_5d = _r(p5 - ip5, 2)

        idx20 = max(0, len(common_dates) - 21)
        c20_0 = b_map[common_dates[idx20]]["close"]
        i20_0 = idx_map[common_dates[idx20]]["close"]
        if c20_0 > 0 and i20_0 > 0:
            excess_20d = _r(((today_bar["close"] / c20_0 - 1.0) - (today_bench["close"] / i20_0 - 1.0)) * 100.0, 2)

    cur_amt_yi = board_meta.get("amount_yi")
    market_share_pct = _r((cur_amt_yi / market_turnover_yi) * 100.0, 1) if (cur_amt_yi and market_turnover_yi and market_turnover_yi > 0) else None
    zt_cnt = int(board_meta.get("zt_count") or 0)
    zt_share_pct = _r((zt_cnt / total_zt_count) * 100.0, 1) if (total_zt_count > 0 and zt_cnt > 0) else None

    net_today = board_meta.get("net_yi") or 0.0
    net_d5 = board_meta.get("net_d5_yi")
    net_ratio = board_meta.get("net_ratio_pct") or 0.0
    score_val = float(board_meta.get("attack_score") or 50.0)
    bonus = 0.0
    if net_d5 is not None and net_d5 > 0:
        bonus += 6.0
    elif net_today > 0 and (net_d5 is None or net_today > abs(net_d5) * 0.4):
        bonus += 3.0
    if amt_ratio_prev and amt_ratio_prev >= 1.35:
        bonus += 4.0
    if outperform_6 >= 4:
        bonus += 5.0
    if excess_today is not None and excess_today >= 2.0:
        bonus += 4.0
    mainline_score = min(99, max(40, int(round(score_val * 0.80 + bonus))))

    tier_label = f"核心主线 {mainline_score}" if mainline_score >= 76 else (f"主攻轮动 {mainline_score}" if mainline_score >= 62 else f"资金异动 {mainline_score}")
    tags: List[str] = []
    if outperform_6 >= 4 and (excess_today or 0) > 0:
        tags.append("全程抗跌共振")
    elif excess_today is not None and excess_today >= 1.5:
        tags.append("今日主动领涨")
    if net_d5 is not None and net_d5 > 0 and net_today > 0:
        tags.append("5日主力净流入")
    elif net_today >= 15.0 and net_ratio >= 3.0:
        tags.append("大资金扭转介入")
    if amt_ratio_prev and amt_ratio_prev >= 1.4:
        tags.append(f"放量{amt_ratio_prev:.1f}x")
    if early_zt_count > 0:
        tags.append(f"早盘{early_zt_count}板")
    if board_meta.get("stock_count"):
        tags.append(f"{board_meta['stock_count']}只")

    return {
        "mainline_score": mainline_score,
        "tier_label": tier_label,
        "tags": tags,
        "pct_5d": pct_5d,
        "excess_5d_pct": excess_5d,
        "excess_20d_pct": excess_20d,
        "excess_today_pct": excess_today,
        "intraday_pct": intraday_pct,
        "amt_ratio_prev": amt_ratio_prev,
        "amt_ratio_ma60": amt_ratio_ma60,
        "market_share_pct": market_share_pct,
        "zt_share_pct": zt_share_pct,
        "early_zt_count": early_zt_count,
        "first_seal_time": first_seal_time,
        "days_5": days_5,
        "outperform_6": outperform_6,
        "rounds_6": rounds_6,
        "deep_drop_day": deep_drop_day,
        "pre_drop_excess": pre_drop_excess,
        "pre_drop_hits": pre_drop_hits,
        "pre_drop_total": pre_drop_total,
        "prev_round_excess": prev_round_excess,
    }


def build_board_leadership_roles(
    raw_stocks: List[Dict[str, Any]],
    zt_stock_map: Optional[Dict[str, Dict[str, Any]]] = None,
    min_float_yi: float = 35.0,
    min_amt_yi: float = 3.0,
) -> Dict[str, Any]:
    """
    参考机构主线生态分解, 从板块成分股中严格屏蔽小微盘(<35亿)与低成交跟风(<3亿)杂毛,
    按大资金真实角色分级筛选 (绝非仅按涨幅排序)
    """
    zt_stock_map = zt_stock_map or {}
    filtered_small_cap = 0
    filtered_low_amt = 0
    filtered_weak = 0
    clean: List[Dict[str, Any]] = []
    seen = set()

    for row in raw_stocks or []:
        if not isinstance(row, dict):
            continue
        raw_code = str(row.get("code") or row.get("symbol") or "").strip()
        code = raw_code[2:] if raw_code[:2].lower() in ("sh", "sz", "bj") else raw_code
        if not code or len(code) != 6 or not code.isdigit() or code in seen:
            continue
        name = str(row.get("name") or "").strip()
        if not name or "ST" in name.upper() or "退" in name:
            continue
        seen.add(code)

        price = _f(row.get("zxj")) or _f(row.get("trade")) or _f(row.get("price"))
        pct = _f(row.get("zdf")) if row.get("zdf") is not None else _f(row.get("changepercent"))
        turn_wan = _f(row.get("turnover"))
        amt_yi = round(turn_wan / 10000.0, 2) if turn_wan is not None else _f(row.get("amount_yi"))
        float_yi = _f(row.get("ltsz"))
        hsl = _f(row.get("hsl"))
        if price is None or price <= 0:
            continue

        zt_info = zt_stock_map.get(code) or {}
        board_cnt = int(zt_info.get("board") or 0)
        fbt_raw = int(zt_info.get("fbt_raw") or 0)
        seal_time = zt_info.get("seal_time")
        fund_yi = zt_info.get("fund_yi")
        open_times = int(zt_info.get("open_times") or 0)
        is_20cm = code.startswith(("30", "68"))
        is_zt = bool(zt_info) or is_limit_up_pct(pct, code, name)

        req_float = 25.0 if board_cnt >= 2 else min_float_yi
        if float_yi is not None and float_yi < req_float:
            filtered_small_cap += 1
            continue
        is_early_yizi = is_zt and 0 < fbt_raw <= 100000 and (fund_yi or 0) >= 0.5
        req_amt = 1.0 if is_early_yizi else min_amt_yi
        if amt_yi is not None and amt_yi < req_amt:
            filtered_low_amt += 1
            continue
        if pct is None or pct < 1.5:
            filtered_weak += 1
            continue

        clean.append({
            "code": code,
            "name": name,
            "price": round(price, 2),
            "pct": _r(pct, 2),
            "float_yi": int(round(float_yi)) if float_yi is not None else None,
            "amount_yi": round(amt_yi, 1) if amt_yi is not None else None,
            "hsl": _r(hsl, 1),
            "is_20cm": is_20cm,
            "is_zt": is_zt,
            "board": board_cnt,
            "fbt_raw": fbt_raw,
            "seal_time": seal_time if seal_time and seal_time != "--" else None,
            "fund_yi": fund_yi,
            "open_times": open_times,
        })

    def _fmt_meta(st: Dict[str, Any], prefer_seal: bool = True) -> str:
        parts: List[str] = []
        if st.get("float_yi") is not None:
            parts.append(f"流{st['float_yi']}亿")
        if prefer_seal and st.get("seal_time"):
            parts.append(f"{st['seal_time']}封")
            if st.get("fund_yi") is not None:
                parts.append(f"封{st['fund_yi']:.1f}亿")
            if st.get("open_times", 0) > 0:
                parts.append(f"{st['open_times']}炸")
        else:
            if st.get("amount_yi") is not None:
                parts.append(f"额{st['amount_yi']:.0f}亿" if st["amount_yi"] >= 10 else f"额{st['amount_yi']:.1f}亿")
            if st.get("hsl") is not None:
                parts.append(f"换{st['hsl']:.1f}%")
        return " · ".join(parts)

    def _make_card(st: Dict[str, Any], badge: str, tone: str, prefer_seal: bool = True) -> Dict[str, Any]:
        return {
            "code": st["code"],
            "name": st["name"],
            "badge": badge,
            "tone": tone,
            "pct": st["pct"],
            "float_yi": st["float_yi"],
            "amount_yi": st["amount_yi"],
            "hsl": st["hsl"],
            "seal_time": st.get("seal_time"),
            "fund_yi": st.get("fund_yi"),
            "open_times": st.get("open_times"),
            "board": st.get("board"),
            "is_zt": st["is_zt"],
            "meta": _fmt_meta(st, prefer_seal=prefer_seal),
        }

    role_cards: List[Dict[str, Any]] = []
    more_cards: List[Dict[str, Any]] = []
    used = set()

    early_cands = sorted(
        [s for s in clean if s["is_zt"] and 0 < s["fbt_raw"] <= 103000],
        key=lambda x: (x["fbt_raw"], x["open_times"], -(x["fund_yi"] or 0.0)),
    )
    for st in early_cands[:2]:
        used.add(st["code"])
        role_cards.append(_make_card(st, f"{st['seal_time']}先手封板", "seal", prefer_seal=True))

    lb_cands = sorted(
        [s for s in clean if s["code"] not in used and s["board"] >= 2],
        key=lambda x: (-x["board"], -(x["fund_yi"] or 0.0), x["fbt_raw"] or 999999),
    )
    for st in lb_cands[:1]:
        used.add(st["code"])
        role_cards.append(_make_card(st, f"{st['board']}连板", "seal", prefer_seal=True))

    cap_cands = sorted(
        [s for s in clean if s["code"] not in used and (s["float_yi"] is None or s["float_yi"] >= 100) and (s["pct"] or 0) >= 2.0],
        key=lambda x: (-(x["amount_yi"] or 0.0), -(x["pct"] or 0.0)),
    )
    if not cap_cands:
        cap_cands = sorted([s for s in clean if s["code"] not in used], key=lambda x: -(x["amount_yi"] or 0.0))
    if cap_cands:
        st = cap_cands[0]
        used.add(st["code"])
        role_cards.append(_make_card(st, "资金龙头", "gold", prefer_seal=False))

    wt_cands = sorted(
        [s for s in clean if s["code"] not in used and (s["amount_yi"] or 0.0) >= 15.0 and (s["float_yi"] or 0) >= 200],
        key=lambda x: (-(x["float_yi"] or 0), -(x["amount_yi"] or 0.0)),
    )
    if wt_cands:
        st = wt_cands[0]
        used.add(st["code"])
        role_cards.append(_make_card(st, "权重龙头", "blue", prefer_seal=False))

    el_cands = sorted(
        [s for s in clean if s["code"] not in used and s["is_20cm"] and (s["amount_yi"] or 0.0) >= 8.0 and (s["float_yi"] is None or s["float_yi"] >= 50)],
        key=lambda x: (-(x["pct"] or 0.0), -(x["amount_yi"] or 0.0)),
    )
    if el_cands:
        st = el_cands[0]
        used.add(st["code"])
        role_cards.append(_make_card(st, "弹性前排", "elastic", prefer_seal=False))

    rest = [s for s in clean if s["code"] not in used]
    rest.sort(key=lambda x: (
        0 if (x["float_yi"] or 0) >= 300 and (x["amount_yi"] or 0) >= 20 else (1 if x["is_zt"] else 2),
        -(x["amount_yi"] or 0.0),
        -(x["pct"] or 0.0),
    ))
    for st in rest:
        is_zhongjun = (st["float_yi"] or 0) >= 300 and (st["amount_yi"] or 0) >= 15.0
        if st["is_zt"] and st.get("seal_time"):
            if st["fbt_raw"] <= 103000:
                badge, tone = f"{st['seal_time']}先手封板", "seal"
            elif is_zhongjun:
                badge, tone = "容量中军·封板", "midcap"
            elif st["is_20cm"]:
                badge, tone = "20cm封板", "midcap"
            else:
                badge, tone = "盘中封板", "seal"
            prefer_seal = True
        elif is_zhongjun:
            badge, tone = "容量中军", "midcap"
            prefer_seal = False
        elif st["is_zt"]:
            badge, tone = ("20cm封板" if st["is_20cm"] else "涨停核心"), ("midcap" if st["is_20cm"] else "seal")
            prefer_seal = bool(st.get("seal_time"))
        elif (st["amount_yi"] or 0) >= 10.0 and (st["pct"] or 0) >= 5.0:
            badge, tone = "大资金活跃", "elastic"
            prefer_seal = False
        else:
            continue

        card = _make_card(st, badge, tone, prefer_seal=prefer_seal)
        if len(role_cards) < 6:
            used.add(st["code"])
            role_cards.append(card)
        else:
            more_cards.append(card)
            if len(more_cards) >= 12:
                break

    zt_in_clean = [s for s in clean if s["is_zt"]]
    early_zt_cnt = sum(1 for s in zt_in_clean if 0 < s["fbt_raw"] <= 103000)
    first_seal_t = min((s["seal_time"] for s in zt_in_clean if s.get("seal_time")), default=None)

    return {
        "role_cards": role_cards,
        "more_cards": more_cards,
        "more_zt_count": sum(1 for c in more_cards if c.get("is_zt")),
        "more_midcap_count": sum(1 for c in more_cards if "中军" in (c.get("badge") or "")),
        "early_zt_count": early_zt_cnt,
        "first_seal_time": first_seal_t,
        "filtered_noise_count": filtered_small_cap + filtered_low_amt,
        "filtered_small_cap": filtered_small_cap,
        "filtered_low_amt": filtered_low_amt,
        "core_pool_count": len(clean),
    }


def identify_main_attack(
    concept_inflow: List[Dict[str, Any]],
    concept_hot: List[Dict[str, Any]],
    industry_inflow: List[Dict[str, Any]],
    industry_hot: List[Dict[str, Any]],
    zt_ind_today: List[Dict[str, Any]],
    prev_archive: Optional[Dict[str, Any]] = None,
    zt_stocks_today: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    三因子共振识别「主力主攻方向」并叠加昨日热点/资金存档做持续性标注
    """
    c_in_clean = [x for x in (concept_inflow or []) if not _is_noise_concept(x.get("name", ""))]
    c_hot_clean = [x for x in (concept_hot or []) if not _is_noise_concept(x.get("name", ""))]
    i_in_clean = list(industry_inflow or [])
    i_hot_clean = list(industry_hot or [])

    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in c_in_clean + c_hot_clean + i_in_clean + i_hot_clean:
        key = (item.get("kind", "概念"), item.get("name", ""))
        if key[1] and key not in merged:
            merged[key] = dict(item)

    zt_map = {x["name"]: int(x["count"]) for x in (zt_ind_today or []) if x.get("name")}
    zt_stock_set = set(zt_stocks_today or [])
    prev_themes = (prev_archive or {}).get("themes") or {}
    prev_all: Dict[str, Dict[str, Any]] = {}
    prev_top_names = set()
    for grp in ("concept_inflow", "concept_hot", "industry_inflow", "industry_hot"):
        lst = prev_themes.get(grp) or []
        for idx, row in enumerate(lst):
            nm = row.get("name")
            if nm and nm not in prev_all:
                prev_all[nm] = row
            if nm and idx < 10:
                prev_top_names.add(nm)
    has_prev_archive = bool(prev_all)

    def _clusters_for(nm: str) -> List[Tuple[str, ...]]:
        return [cl for cl in _THEME_SYNONYM_CLUSTERS if any(k in nm or nm in k for k in cl)]

    def _match_zt(board_name: str, leader_name: str = "") -> int:
        if board_name in zt_map:
            return zt_map[board_name]
        best = 0
        for zn, zc in zt_map.items():
            if len(zn) >= 2 and (zn in board_name or board_name in zn):
                best = max(best, zc)
        if best == 0:
            b_clusters = _clusters_for(board_name)
            if b_clusters:
                matched_total = 0
                for zn, zc in zt_map.items():
                    if any(any(k in zn or zn in k for k in cl) for cl in b_clusters):
                        matched_total += zc
                best = matched_total
        if best == 0 and leader_name and leader_name in zt_stock_set:
            best = 1
        return best

    def _enrich(lst: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        res = []
        for item in lst:
            row = dict(item)
            nm = row["name"]
            row["zt_count"] = _match_zt(nm, str(row.get("leader_name") or ""))
            pr = prev_all.get(nm)
            row["prev_net_yi"] = pr.get("net_yi") if pr else None
            row["prev_pct"] = pr.get("pct") if pr else None
            if has_prev_archive:
                row["continuity_tag"] = "主线延续" if nm in prev_top_names else "今日新发酵"
            elif row["zt_count"] >= 3:
                row["continuity_tag"] = "涨停共振"
            else:
                row["continuity_tag"] = "盘中活跃"
            res.append(row)
        return res

    c_in = _enrich(c_in_clean)
    c_hot = _enrich(c_hot_clean)
    i_in = _enrich(i_in_clean)
    i_hot = _enrich(i_hot_clean)

    candidates = []
    for v in merged.values():
        net_v = v.get("net_yi")
        pct_v = v.get("pct")
        amt_v = v.get("amount_yi")
        sc_cnt = v.get("stock_count")
        if net_v is None or net_v <= 0 or pct_v is None or pct_v <= 0:
            continue
        if sc_cnt is not None and (sc_cnt < 8 or sc_cnt > 350):
            continue
        if amt_v is not None and amt_v < 40.0:
            continue
        candidates.append(_enrich([v])[0])

    if not candidates:
        candidates = [
            _enrich([v])[0]
            for v in merged.values()
            if (v.get("net_yi") or 0) > 0 and (v.get("pct") or 0) > 0
        ]
    if not candidates:
        return {
            "main_attack": [],
            "concept_inflow": c_in,
            "concept_hot": c_hot,
            "industry_inflow": i_in,
            "industry_hot": i_hot,
            "prev_hot_tracking": [],
            "prev_theme_archive_available": has_prev_archive,
        }

    nets_all = sorted(x["net_yi"] for x in candidates if x["net_yi"] is not None)
    nets_ind = sorted(x["net_yi"] for x in candidates if x.get("kind") == "行业" and x["net_yi"] is not None)
    nets_con = sorted(x["net_yi"] for x in candidates if x.get("kind") != "行业" and x["net_yi"] is not None)
    pcts = sorted(x["pct"] for x in candidates if x["pct"] is not None)

    def _pctile(sorted_vals: List[float], v: Optional[float]) -> float:
        if not sorted_vals or v is None:
            return 0.0
        return sum(1 for x in sorted_vals if x <= v) / len(sorted_vals)

    for c in candidates:
        if c.get("kind") == "行业" and len(nets_ind) >= 3:
            p_net = _pctile(nets_ind, c["net_yi"])
        elif c.get("kind") != "行业" and len(nets_con) >= 3:
            p_net = _pctile(nets_con, c["net_yi"])
        else:
            p_net = _pctile(nets_all, c["net_yi"])
        p_pct = _pctile(pcts, c["pct"])
        zt_bonus = min(1.0, c["zt_count"] / 5.0)
        if (c.get("leader_pct") or 0) >= 9.5:
            zt_bonus = max(zt_bonus, 0.5)
        cont_bonus = 0.08 if c["continuity_tag"] == "主线延续" else 0.0
        d5_net = c.get("net_d5_yi")
        d5_bonus = 0.08 if (d5_net is not None and d5_net > 0) else (0.04 if (d5_net is not None and c["net_yi"] > abs(d5_net) * 0.4) else 0.0)
        kind_bonus = 0.08 if c.get("kind") == "行业" else 0.0
        c["attack_score"] = round((0.42 * p_net + 0.28 * p_pct + 0.22 * zt_bonus + cont_bonus + d5_bonus + kind_bonus) * 100, 1)

    candidates.sort(key=lambda x: (-x["attack_score"], -(x["net_yi"] or 0)))

    main_attack: List[Dict[str, Any]] = []
    for c in candidates:
        if any(_same_theme_family(c["name"], chosen["name"]) for chosen in main_attack):
            continue
        main_attack.append(c)
        if len(main_attack) >= 6:
            break

    cur_by_name = {x["name"]: x for x in _enrich(list(merged.values()))}
    prev_hot_tracking: List[Dict[str, Any]] = []
    if has_prev_archive:
        prev_focus = (prev_themes.get("concept_inflow") or [])[:5] + (prev_themes.get("concept_hot") or [])[:5]
        seen_p = set()
        for pr in prev_focus:
            nm = pr.get("name")
            if not nm or nm in seen_p:
                continue
            seen_p.add(nm)
            cur = cur_by_name.get(nm)
            cur_pct = cur.get("pct") if cur else None
            cur_net = cur.get("net_yi") if cur else None
            if cur is None:
                track_tag = "今日退出前列"
            elif (cur_pct or 0) > 0.5 and (cur_net or 0) > 0:
                track_tag = "延续走强"
            elif (cur_pct or 0) < -0.5 or (cur_net or 0) < -3:
                track_tag = "热点退潮"
            else:
                track_tag = "震荡分化"
            prev_hot_tracking.append({
                "name": nm,
                "prev_pct": pr.get("pct"),
                "prev_net_yi": pr.get("net_yi"),
                "today_pct": cur_pct,
                "today_net_yi": cur_net,
                "status": track_tag,
            })

    return {
        "main_attack": main_attack,
        "concept_inflow": c_in,
        "concept_hot": c_hot,
        "industry_inflow": i_in,
        "industry_hot": i_hot,
        "prev_hot_tracking": prev_hot_tracking[:8],
        "prev_theme_archive_available": has_prev_archive,
    }

