"""
盘中两市同刻成交额对比计算（纯函数，无网络 IO）
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from engines.intraday.utils import _f, _pct, _r


def qq_multiday_to_trends(days_list: Any) -> List[str]:
    """
    将腾讯 proxy day/query 返回的多日 1 分钟累计成交额序列转为兼容东财 trends 的逐分钟差值列表。
    每个原始点为 'HHMM price cum_vol cum_amt_yuan', 对 cum_amt 做相邻差分还原单分钟成交额(元)。
    """
    if not isinstance(days_list, list) or not days_list:
        return []
    parsed_days: List[Tuple[str, List[str]]] = []
    for item in days_list:
        if not isinstance(item, dict):
            continue
        raw_date = "".join(ch for ch in str(item.get("date") or "") if ch.isdigit())
        rows = item.get("data")
        if len(raw_date) != 8 or not isinstance(rows, list) or not rows:
            continue
        iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        parsed_days.append((iso_date, rows))
    if not parsed_days:
        return []

    parsed_days.sort(key=lambda x: x[0])
    out: List[str] = []
    for iso_date, rows in parsed_days[-5:]:
        prev_cum_amt: Optional[float] = None
        for line in rows:
            parts = str(line).strip().split()
            if len(parts) < 4:
                continue
            hhmm = "".join(ch for ch in parts[0] if ch.isdigit())
            if len(hhmm) < 4:
                continue
            hm4 = hhmm[:4]
            if not (("0930" <= hm4 <= "1130") or ("1300" <= hm4 <= "1500")):
                continue
            p = _f(parts[1])
            cum_amt = _f(parts[3])
            if p is None or cum_amt is None or cum_amt < 0:
                continue
            bar_amt = cum_amt if prev_cum_amt is None else max(0.0, cum_amt - prev_cum_amt)
            prev_cum_amt = cum_amt
            hm_str = f"{hm4[:2]}:{hm4[2:4]}"
            out.append(f"{iso_date} {hm_str},{p:.2f},{p:.2f},{p:.2f},{p:.2f},0,{bar_amt:.2f},{p:.2f}")
    return out


def compute_turnover_comparison(
    sh_trends: List[str],
    sz_trends: List[str],
    today: str,
    prev: Optional[str],
    ma5_yi: Optional[float] = None,
) -> Dict[str, Any]:
    """
    解析沪深两市 2 日分钟分时成交额, 按 HH:MM 对齐今日与昨日同刻累计成交额,
    并按昨日同时刻占昨日全天成交进度校正全天预计成交额。
    """
    by_date_time: Dict[str, Dict[str, float]] = {}
    for line in (sh_trends or []) + (sz_trends or []):
        parts = str(line).split(",")
        if len(parts) < 7:
            continue
        dt_part = parts[0].strip()
        if " " not in dt_part:
            continue
        d_str, hm = dt_part.split(" ", 1)
        hm = hm[:5]
        amt = _f(parts[6])
        if amt is None or amt < 0:
            continue
        bucket = by_date_time.setdefault(d_str, {})
        bucket[hm] = bucket.get(hm, 0.0) + amt / 1e8

    today_map = by_date_time.get(today) or {}
    if not today_map:
        return {"available": False, "reason": "两市分时成交额暂不可用"}

    prev_map = by_date_time.get(prev or "") or {}
    if not prev_map:
        earlier = sorted(d for d in by_date_time if d < today)
        if earlier:
            prev = earlier[-1]
            prev_map = by_date_time[prev]

    all_times = sorted(set(today_map) | set(prev_map))
    today_times = sorted(today_map)
    latest_time = today_times[-1]

    today_cum: Dict[str, float] = {}
    running = 0.0
    for hm in today_times:
        running += today_map[hm]
        today_cum[hm] = running

    prev_cum: Dict[str, float] = {}
    running_p = 0.0
    for hm in sorted(prev_map):
        running_p += prev_map[hm]
        prev_cum[hm] = running_p

    today_cum_yi = _r(today_cum[latest_time], 1)
    prev_full_yi = _r(prev_cum[sorted(prev_map)[-1]], 1) if prev_map else None

    prev_same_time_yi: Optional[float] = None
    if prev_cum:
        le_times = [hm for hm in sorted(prev_cum) if hm <= latest_time]
        if le_times:
            prev_same_time_yi = _r(prev_cum[le_times[-1]], 1)

    same_diff_yi = _r(today_cum_yi - prev_same_time_yi, 1) if (today_cum_yi is not None and prev_same_time_yi is not None) else None
    same_diff_pct = _pct(today_cum_yi, prev_same_time_yi)
    same_ratio = _r(today_cum_yi / prev_same_time_yi, 3) if (today_cum_yi is not None and prev_same_time_yi and prev_same_time_yi > 0) else None

    is_final = latest_time >= "14:58" or len(today_times) >= 240
    early_estimate = latest_time < "09:35" and not is_final
    if is_final:
        estimated_full_yi = today_cum_yi
    elif today_cum_yi is not None and prev_same_time_yi and prev_same_time_yi > 0 and prev_full_yi:
        estimated_full_yi = _r(today_cum_yi * (prev_full_yi / prev_same_time_yi), 1)
    else:
        estimated_full_yi = None

    est_vs_prev_pct = _pct(estimated_full_yi, prev_full_yi)
    est_vs_ma5_pct = _pct(estimated_full_yi, ma5_yi)

    ref_pct = est_vs_prev_pct if est_vs_prev_pct is not None else same_diff_pct
    if ref_pct is None:
        volume_label = "量能待确认"
    elif ref_pct >= 12:
        volume_label = "明显放量"
    elif ref_pct >= 3:
        volume_label = "温和放量"
    elif ref_pct <= -12:
        volume_label = "明显缩量"
    elif ref_pct <= -3:
        volume_label = "温和缩量"
    else:
        volume_label = "基本持平"

    series: List[Dict[str, Any]] = []
    last_p_val = 0.0
    for idx, hm in enumerate(all_times):
        if hm > latest_time and hm not in prev_cum:
            continue
        if hm in prev_cum:
            last_p_val = prev_cum[hm]
        is_5m = hm.endswith(("0", "5")) or hm in ("09:30", "11:30", "13:00", "15:00", latest_time)
        if not is_5m and idx != len(all_times) - 1:
            continue
        t_val = _r(today_cum[hm], 1) if hm in today_cum else None
        p_val = _r(last_p_val, 1) if prev_cum else None
        d_val = _r(t_val - p_val, 1) if (t_val is not None and p_val is not None) else None
        series.append({"time": hm, "today_yi": t_val, "prev_yi": p_val, "diff_yi": d_val})

    return {
        "available": True,
        "today": today,
        "prev": prev,
        "latest_time": latest_time,
        "is_final": is_final,
        "early_estimate": early_estimate,
        "today_cum_yi": today_cum_yi,
        "prev_same_time_yi": prev_same_time_yi,
        "same_time_diff_yi": same_diff_yi,
        "same_time_diff_pct": same_diff_pct,
        "same_time_ratio": same_ratio,
        "prev_full_yi": prev_full_yi,
        "estimated_full_yi": estimated_full_yi,
        "est_vs_prev_pct": est_vs_prev_pct,
        "ma5_yi": _r(ma5_yi, 1) if ma5_yi else None,
        "est_vs_ma5_pct": est_vs_ma5_pct,
        "volume_label": volume_label,
        "series": series,
    }

