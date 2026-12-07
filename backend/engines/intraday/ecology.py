"""
全A实时涨跌分布与涨停/炸板/跌停/昨涨停连板生态解析（纯函数）
"""
from __future__ import annotations

import statistics
from collections import Counter
from typing import Any, Dict, List, Optional

from engines.intraday.utils import _FENBU_MID, _f, _fmt_hhmm, _is_20cm, _r


def parse_zdfenbu(fenbu_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """解析东财 getTopicZDFenBu 的 23 档互斥涨跌幅分布"""
    buckets: Dict[int, int] = {}
    for item in fenbu_list or []:
        if not isinstance(item, dict):
            continue
        for k, v in item.items():
            try:
                bk = int(k)
                cnt = int(v)
            except (TypeError, ValueError):
                continue
            buckets[bk] = max(0, cnt)

    total = sum(buckets.values())
    if total == 0:
        return {"available": False, "reason": "全A涨跌分布暂不可用"}

    up = sum(v for k, v in buckets.items() if k > 0)
    flat = buckets.get(0, 0)
    down = sum(v for k, v in buckets.items() if k < 0)
    gt5 = sum(v for k, v in buckets.items() if k >= 6)
    lt5 = sum(v for k, v in buckets.items() if k <= -6)

    half = total / 2.0
    acc = 0
    median_est = 0.0
    for k in sorted(buckets):
        cnt = buckets[k]
        acc += cnt
        if acc >= half:
            median_est = _FENBU_MID.get(k, float(k))
            break

    groups = [
        ("跌停/<-9%", (-11, -10)),
        ("-9~-7%", (-9, -8)),
        ("-7~-5%", (-7, -6)),
        ("-5~-3%", (-5, -4)),
        ("-3~0%", (-3, -1)),
        ("平", (0, 0)),
        ("0~3%", (1, 3)),
        ("3~5%", (4, 5)),
        ("5~7%", (6, 7)),
        ("7~9%", (8, 9)),
        (">9%/涨停", (10, 11)),
    ]
    dist = []
    for label, (lo, hi) in groups:
        cnt = sum(buckets.get(k, 0) for k in range(lo, hi + 1))
        dist.append({"range": label, "count": cnt})

    return {
        "available": True,
        "total": total,
        "up": up,
        "down": down,
        "flat": flat,
        "up_ratio": _r(up / total * 100, 1),
        "gt5": gt5,
        "lt5": lt5,
        "gt5_lt5_diff": gt5 - lt5,
        "gt5_lt5_ratio": _r(gt5 / max(lt5, 1), 2),
        "median_pct_est": _r(median_est, 2),
        "median_estimated": True,
        "distribution": dist,
    }


def summarize_limit_pools(
    zt_tc: Optional[int],
    zt_pool: List[Dict[str, Any]],
    zb_tc: Optional[int],
    zb_pool: List[Dict[str, Any]],
    dt_tc: Optional[int],
    dt_pool: List[Dict[str, Any]],
    yzt_tc: Optional[int],
    yzt_pool: List[Dict[str, Any]],
    qs_tc: Optional[int] = 0,
    qs_pool: Optional[List[Dict[str, Any]]] = None,
    detail: bool = True,
) -> Dict[str, Any]:
    """汇总单日涨跌停/炸板/昨涨停/强势股池统计（区分单池接口失败 None 与真实 0 家）"""
    zt_pool = zt_pool or []
    zb_pool = zb_pool or []
    dt_pool = dt_pool or []
    yzt_pool = yzt_pool or []
    qs_pool = qs_pool or []

    zt_ok = zt_tc is not None or bool(zt_pool)
    zb_ok = zb_tc is not None or bool(zb_pool)
    dt_ok = dt_tc is not None or bool(dt_pool)
    y_ok = yzt_tc is not None or bool(yzt_pool)
    qs_ok = qs_tc is not None or bool(qs_pool)

    zt_n: Optional[int] = int(zt_tc or len(zt_pool)) if zt_ok else None
    zb_n: Optional[int] = int(zb_tc or len(zb_pool)) if zb_ok else None
    dt_n: Optional[int] = int(dt_tc or len(dt_pool)) if dt_ok else None
    y_n: Optional[int] = int(yzt_tc or len(yzt_pool)) if y_ok else None
    qs_n: Optional[int] = int(qs_tc or len(qs_pool)) if qs_ok else None

    if not any(v for v in (zt_n, zb_n, dt_n, y_n)):
        return {"available": False}

    ladder: Dict[int, List[Dict[str, Any]]] = {}
    zt_20cm = 0
    for s in zt_pool:
        code = str(s.get("c") or "")
        if _is_20cm(code):
            zt_20cm += 1
        lb = int(s.get("lbc") or 1)
        ladder.setdefault(lb, []).append({
            "code": code,
            "name": s.get("n"),
            "industry": s.get("hybk") or "其他",
            "pct": _r(_f(s.get("zdp"))),
            "seal_time": _fmt_hhmm(s.get("fbt")),
            "fbt_raw": int(s.get("fbt") or 0),
            "fund_yi": _r((_f(s.get("fund")) or 0) / 1e8, 2),
            "open_times": int(s.get("zbc") or 0),
            "days": (s.get("zttj") or {}).get("days"),
            "board": lb,
        })

    cont = sum(len(v) for k, v in ladder.items() if k >= 2)
    max_board = max(ladder) if ladder else 0
    max_board_stocks = sorted(ladder.get(max_board, []), key=lambda x: -(x["fund_yi"] or 0))[:5] if max_board else []

    yzt_rows = []
    for s in yzt_pool:
        pct = _f(s.get("zdp"))
        if pct is None:
            continue
        ylbc = int(s.get("ylbc") or 1)
        yzt_rows.append({
            "code": str(s.get("c") or ""),
            "name": s.get("n"),
            "industry": s.get("hybk") or "其他",
            "pct": _r(pct, 2),
            "ylbc": ylbc,
            "amount_yi": _r((_f(s.get("amount")) or 0) / 1e8, 2),
            "hs": _r(_f(s.get("hs")), 2),
        })

    yz_all = [r["pct"] for r in yzt_rows]
    yz_lb = [r["pct"] for r in yzt_rows if r["ylbc"] >= 2]
    yz_first = [r["pct"] for r in yzt_rows if r["ylbc"] == 1]
    big_loss_cnt = sum(1 for v in yz_all if v <= -5.0)
    nuke_cnt = sum(1 for v in yz_all if v <= -7.0)

    seal_rate = (
        _r(zt_n / (zt_n + zb_n) * 100, 1)
        if (zt_n is not None and zb_n is not None and (zt_n + zb_n) > 0)
        else None
    )
    promotion_rate = (
        _r(cont / y_n * 100, 2)
        if (zt_n is not None and y_n is not None and y_n > 0)
        else None
    )
    new_high_cnt = sum(1 for s in qs_pool if int(s.get("nh") or 0) == 1)

    ind_counts = Counter(s.get("hybk") for s in zt_pool if s.get("hybk"))
    industries = [{"name": n, "count": c} for n, c in ind_counts.most_common(12)]
    top3_share = (
        _r(sum(c for _, c in ind_counts.most_common(3)) / max(zt_n, 1) * 100, 1)
        if (zt_n is not None and zt_n > 0)
        else None
    )

    out: Dict[str, Any] = {
        "available": True,
        "limit_up": zt_n,
        "limit_up_20cm": zt_20cm if zt_n is not None else None,
        "limit_down": dt_n,
        "broken": zb_n,
        "seal_rate": seal_rate,
        "max_board": max_board if zt_n is not None else None,
        "max_board_stocks": [{"code": x["code"], "name": x["name"], "industry": x["industry"]} for x in max_board_stocks],
        "continuous": cont if zt_n is not None else None,
        "first_board": len(ladder.get(1, [])) if zt_n is not None else None,
        "prev_limit_up": y_n,
        "promotion_rate": promotion_rate,
        "prev_zt_avg_pct": _r(statistics.mean(yz_all), 2) if yz_all else None,
        "prev_zt_median_pct": _r(statistics.median(yz_all), 2) if yz_all else None,
        "prev_zt_up_ratio": _r(sum(1 for v in yz_all if v > 0) / len(yz_all) * 100, 1) if yz_all else None,
        "prev_lianban_avg_pct": _r(statistics.mean(yz_lb), 2) if yz_lb else None,
        "prev_first_board_avg_pct": _r(statistics.mean(yz_first), 2) if yz_first else None,
        "big_loss_count": big_loss_cnt if y_n is not None else None,
        "big_loss_rate": _r(big_loss_cnt / len(yz_all) * 100, 1) if yz_all else None,
        "nuke_count": nuke_cnt if y_n is not None else None,
        "early_seal": sum(1 for s in zt_pool if 0 < int(s.get("fbt") or 0) <= 100000) if zt_n is not None else None,
        "auction_seal": sum(1 for s in zt_pool if 0 < int(s.get("fbt") or 0) <= 92500) if zt_n is not None else None,
        "seal_fund_yi": _r(sum((_f(s.get("fund")) or 0) for s in zt_pool) / 1e8, 2) if zt_n is not None else None,
        "dt_fund_yi": _r(sum(abs(_f(s.get("fund")) or 0) for s in dt_pool) / 1e8, 2) if dt_n is not None else None,
        "zt_dt_ratio": _r(zt_n / max(dt_n, 1), 2) if (zt_n is not None and dt_n is not None) else None,
        "strong_count": qs_n,
        "new_high_count": new_high_cnt if qs_n is not None else None,
        "top3_theme_share_pct": top3_share,
        "industries": industries,
    }

    if detail:
        out["ladder"] = [
            {"board": k, "count": len(v), "stocks": sorted(v, key=lambda x: -(x["fund_yi"] or 0))[:12]}
            for k, v in sorted(ladder.items(), reverse=True)
        ]
        out["zt_stock_map"] = {
            str(s.get("c") or ""): {
                "code": str(s.get("c") or ""),
                "name": s.get("n") or "",
                "industry": s.get("hybk") or "其他",
                "pct": _r(_f(s.get("zdp")), 2),
                "seal_time": _fmt_hhmm(s.get("fbt")),
                "fbt_raw": int(s.get("fbt") or 0),
                "fund_yi": _r((_f(s.get("fund")) or 0) / 1e8, 2),
                "open_times": int(s.get("zbc") or 0),
                "days": (s.get("zttj") or {}).get("days"),
                "board": int(s.get("lbc") or 1),
            }
            for s in zt_pool
            if s.get("c")
        }
        out["yzt_winners"] = sorted(yzt_rows, key=lambda x: -x["pct"])[:8]
        out["yzt_losers"] = sorted(yzt_rows, key=lambda x: x["pct"])[:8]
        out["dt_list"] = [
            {
                "code": s.get("c"), "name": s.get("n"), "industry": s.get("hybk") or "其他",
                "pct": _r(_f(s.get("zdp")), 2),
                "fund_yi": _r(abs(_f(s.get("fund")) or 0) / 1e8, 2),
                "days": s.get("days"),
            }
            for s in dt_pool[:15]
        ]
        out["zb_list"] = [
            {
                "code": s.get("c"), "name": s.get("n"), "industry": s.get("hybk") or "其他",
                "pct": _r(_f(s.get("zdp")), 2),
                "open_times": int(s.get("zbc") or 0),
                "first_seal": _fmt_hhmm(s.get("fbt")),
            }
            for s in zb_pool[:12]
        ]
    return out


def compare_zt_themes(
    today_ind: List[Dict[str, Any]],
    prev_ind: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """对比今日涨停行业与昨日涨停行业, 区分 主线延续 / 今日新发酵 / 昨日退潮"""
    t_map = {x["name"]: int(x["count"]) for x in (today_ind or []) if x.get("name")}
    p_map = {x["name"]: int(x["count"]) for x in (prev_ind or []) if x.get("name")}
    names = sorted(set(t_map) | set(p_map), key=lambda n: (-(t_map.get(n, 0)), -(p_map.get(n, 0))))
    rows = []
    for n in names[:16]:
        tc = t_map.get(n, 0)
        pc = p_map.get(n, 0)
        delta = tc - pc
        if tc >= 2 and pc >= 2:
            status = "主线延续"
        elif tc >= 2 and pc <= 1:
            status = "今日新发酵"
        elif tc == 0 and pc >= 2:
            status = "昨日退潮"
        elif tc > pc:
            status = "热度升温"
        elif tc < pc:
            status = "热度降温"
        else:
            status = "小幅轮动"
        rows.append({"name": n, "today_zt": tc, "prev_zt": pc, "delta": delta, "status": status})
    return rows

