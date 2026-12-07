"""
艾略特波浪结构识别与 ABC 点位测算引擎 (WaveEngine)

核心特性:
1. 纯因果自适应 ATR 转向点提取 (Adaptive ZigZag):
   仅依赖截至当根 K 线的真实波幅中位数与高低价序列，无任何前视泄漏；
   最后一根 K 线若尚未确认转向，显式标记 confirmed=False (在途演化浪)。
2. 双模态波浪结构识别:
   - 推动浪 (1-2-3-4-5): 校验 2浪不破0点、3浪不为1/3/5中最短、4浪不大幅侵入1浪领地；
     处于上升五浪末端时，主动附带潜在后续 A-B-C 回撤参考位；
   - 调整浪 (A-B-C): 支持下跌 A-B-C 与下跌趋势中的反弹 A-B-C，精确计算 B 浪回撤比例与
     C = 0.618×A / 1.000×A / 1.618×A 斐波那契目标及 B 浪颈线反转位。
3. Y 轴防压缩保护: key_levels 标注 show_on_chart 标记，偏离主图可视极值范围 >18% 的极端点位
   仅在卡片中展示数值，不在 ECharts 主图画线，避免 K 线被压缩成一条直线。

合规口径: 所有结构划分与斐波那契比例均为客观历史价格几何测算，不构成未来涨跌概率承诺。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

DEFAULT_DISCLAIMER = (
    "波浪划分基于当前视窗 K 线的自适应 ATR 转向极值与斐波那契几何比例自动拟合；"
    "末端标注「?」的浪形处于演化在途状态，随新 K 线生成可能动态重估，仅供参考而非收益承诺。"
)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _safe_float(val: Any) -> Optional[float]:
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _normalize_bars(kline_rows_or_df: Union[List[Dict[str, Any]], pd.DataFrame]) -> List[Dict[str, Any]]:
    """统一将 DataFrame 或 dict 列表规整为按顺序排列的 OHLC 字典列表。"""
    if isinstance(kline_rows_or_df, pd.DataFrame):
        if kline_rows_or_df.empty:
            return []
        rows = kline_rows_or_df.to_dict("records")
    elif isinstance(kline_rows_or_df, (list, tuple)):
        rows = list(kline_rows_or_df)
    else:
        return []

    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(rows):
        if not isinstance(item, dict):
            continue
        o = _safe_float(item.get("open"))
        c = _safe_float(item.get("close"))
        h = _safe_float(item.get("high"))
        l = _safe_float(item.get("low"))
        d = str(item.get("date") or idx).strip()
        if c is None or h is None or l is None:
            continue
        if o is None:
            o = c
        hi = max(h, o, c)
        lo = min(l, o, c)
        if lo <= 0 or hi <= 0:
            continue
        out.append({
            "index": len(out),
            "date": d,
            "open": o,
            "close": c,
            "high": hi,
            "low": lo,
        })
    return out


def _scale_thresholds(scale_hint: str) -> Tuple[float, float]:
    s = str(scale_hint or "daily").strip().lower()
    if s in ("15", "30", "60", "15m", "30m", "60m"):
        return 0.007, 0.025
    if s in ("index_daily", "index_weekly", "240", "1200", "day", "week", "month"):
        return 0.018, 0.065
    return 0.036, 0.120


def _median_tr_pct(bars: List[Dict[str, Any]]) -> float:
    if len(bars) < 2:
        return 0.02
    trs: List[float] = []
    for i in range(1, len(bars)):
        prev_c = bars[i - 1]["close"]
        if prev_c <= 0:
            continue
        tr = max(
            bars[i]["high"] - bars[i]["low"],
            abs(bars[i]["high"] - prev_c),
            abs(bars[i]["low"] - prev_c),
        )
        trs.append(tr / prev_c)
    if not trs:
        return 0.02
    med = float(np.median(np.asarray(trs, dtype=float)))
    return med if math.isfinite(med) and med > 0 else 0.02


def _extract_zigzag_pivots(bars: List[Dict[str, Any]], rev_pct: float) -> List[Dict[str, Any]]:
    """
    严格因果的百分比转向 ZigZag 算法。
    始终产生严格交替的高点('H')与低点('L')，并在末尾附上当前在途终点(confirmed=False)。
    """
    n = len(bars)
    if n < 5:
        return []

    first_h_idx = 0
    first_l_idx = 0
    first_h = bars[0]["high"]
    first_l = bars[0]["low"]
    direction = 0  # 1: 寻找更高高点, -1: 寻找更低低点

    for i in range(1, n):
        hi = bars[i]["high"]
        lo = bars[i]["low"]
        if hi > first_h:
            first_h = hi
            first_h_idx = i
        if lo < first_l:
            first_l = lo
            first_l_idx = i

        up_move = (hi - first_l) / first_l if first_l > 0 else 0.0
        dn_move = (first_h - lo) / first_h if first_h > 0 else 0.0
        if up_move >= rev_pct and dn_move < rev_pct:
            # 禁止同根 K 线既写确认拐点又写候选拐点导致垂直重绘
            if first_l_idx == i:
                continue
            direction = 1
            pivots = [{
                "index": first_l_idx,
                "date": bars[first_l_idx]["date"],
                "price": first_l,
                "kind": "L",
                "confirmed": True,
            }]
            cand_idx, cand_price = i, hi
            break
        if dn_move >= rev_pct and up_move < rev_pct:
            if first_h_idx == i:
                continue
            direction = -1
            pivots = [{
                "index": first_h_idx,
                "date": bars[first_h_idx]["date"],
                "price": first_h,
                "kind": "H",
                "confirmed": True,
            }]
            cand_idx, cand_price = i, lo
            break
        if up_move >= rev_pct and dn_move >= rev_pct:
            # 同根双边同时达标时，按实体方向/索引先后只确认较早一端，避免同一 index 写入多个拐点
            bullish_bar = bars[i]["close"] >= bars[i]["open"]
            if first_l_idx < first_h_idx:
                direction = -1
                pivots = [{
                    "index": first_l_idx,
                    "date": bars[first_l_idx]["date"],
                    "price": first_l,
                    "kind": "L",
                    "confirmed": True,
                }]
                if first_h_idx < i:
                    pivots.append({
                        "index": first_h_idx,
                        "date": bars[first_h_idx]["date"],
                        "price": first_h,
                        "kind": "H",
                        "confirmed": True,
                    })
                    cand_idx, cand_price = i, lo
                else:
                    direction = 1
                    cand_idx, cand_price = i, hi
            elif first_h_idx < first_l_idx:
                direction = 1
                pivots = [{
                    "index": first_h_idx,
                    "date": bars[first_h_idx]["date"],
                    "price": first_h,
                    "kind": "H",
                    "confirmed": True,
                }]
                if first_l_idx < i:
                    pivots.append({
                        "index": first_l_idx,
                        "date": bars[first_l_idx]["date"],
                        "price": first_l,
                        "kind": "L",
                        "confirmed": True,
                    })
                    cand_idx, cand_price = i, hi
                else:
                    direction = -1
                    cand_idx, cand_price = i, lo
            else:
                # first_l_idx == first_h_idx (同根宽幅初始化)：按收盘方向确立初始单边
                if bullish_bar:
                    direction = 1
                    pivots = [{"index": first_l_idx, "date": bars[first_l_idx]["date"], "price": first_l, "kind": "L", "confirmed": True}]
                    cand_idx, cand_price = (i, hi) if i > first_l_idx else (i, hi)
                else:
                    direction = -1
                    pivots = [{"index": first_h_idx, "date": bars[first_h_idx]["date"], "price": first_h, "kind": "H", "confirmed": True}]
                    cand_idx, cand_price = (i, lo) if i > first_h_idx else (i, lo)
            break
    else:
        return []

    start_pos = max(cand_idx + 1, pivots[-1]["index"] + 1)
    for i in range(start_pos, n):
        hi = bars[i]["high"]
        lo = bars[i]["low"]
        if direction == 1:
            if hi >= cand_price:
                cand_price = hi
                cand_idx = i
            elif cand_price > 0 and (cand_price - lo) / cand_price >= rev_pct:
                pivots.append({
                    "index": cand_idx,
                    "date": bars[cand_idx]["date"],
                    "price": cand_price,
                    "kind": "H",
                    "confirmed": True,
                })
                direction = -1
                cand_idx = i
                cand_price = lo
        else:
            if lo <= cand_price:
                cand_price = lo
                cand_idx = i
            elif cand_price > 0 and (hi - cand_price) / cand_price >= rev_pct:
                pivots.append({
                    "index": cand_idx,
                    "date": bars[cand_idx]["date"],
                    "price": cand_price,
                    "kind": "L",
                    "confirmed": True,
                })
                direction = 1
                cand_idx = i
                cand_price = hi

    # 追加当前尚未完全反转确认的末端极值/最新价 (在途演化点，严格保证高低价方向不倒挂)
    last_confirmed = pivots[-1]
    last_confirmed_idx = last_confirmed["index"]
    if cand_idx > last_confirmed_idx:
        end_kind = "H" if direction == 1 else "L"
        valid_dir = (end_kind == "H" and cand_price > last_confirmed["price"]) or (
            end_kind == "L" and cand_price < last_confirmed["price"]
        )
        if valid_dir:
            pivots.append({
                "index": cand_idx,
                "date": bars[cand_idx]["date"],
                "price": cand_price,
                "kind": end_kind,
                "confirmed": False,
            })
    elif last_confirmed_idx < n - 1:
        last_bar = bars[-1]
        next_kind = "H" if last_confirmed["kind"] == "L" else "L"
        if next_kind == "H" and last_bar["high"] > last_confirmed["price"]:
            pivots.append({
                "index": n - 1,
                "date": last_bar["date"],
                "price": last_bar["close"] if last_bar["close"] > last_confirmed["price"] else last_bar["high"],
                "kind": "H",
                "confirmed": False,
            })
        elif next_kind == "L" and last_bar["low"] < last_confirmed["price"]:
            pivots.append({
                "index": n - 1,
                "date": last_bar["date"],
                "price": last_bar["close"] if last_bar["close"] < last_confirmed["price"] else last_bar["low"],
                "kind": "L",
                "confirmed": False,
            })

    return pivots


def _check_impulse_up(pts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """校验 6 个拐点 (L-H-L-H-L-H) 是否构成有效上升五浪 0-1-2-3-4-5。"""
    if len(pts) != 6:
        return None
    if [p["kind"] for p in pts] != ["L", "H", "L", "H", "L", "H"]:
        return None
    p0, p1, p2, p3, p4, p5 = [p["price"] for p in pts]
    w1 = p1 - p0
    w3 = p3 - p2
    w5 = p5 - p4
    if w1 <= 0 or w3 <= 0 or w5 <= 0:
        return None
    # 铁律 1: 2浪不能跌破0点
    if p2 <= p0:
        return None
    # 铁律 2: 3浪不能是1、3、5中最短一浪，且需突破1浪高点
    if w3 < min(w1, w5) or p3 <= p1:
        return None
    # 铁律 3: 4浪低点原则上不跌破1浪高点 (允许 1% 毛刺容差并标记斜纹楔形)
    diagonal = p4 < p1
    if p4 < p1 * 0.99:
        return None
    score = 3.0 + (0.6 if p5 > p3 else 0.1) + (0.4 if not diagonal else 0.0)
    return {
        "valid": True,
        "diagonal": diagonal,
        "score": score,
        "w1": w1,
        "w3": w3,
        "w5": w5,
    }


def _check_impulse_down(pts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """校验 6 个拐点 (H-L-H-L-H-L) 是否构成有效下跌五浪 0-1-2-3-4-5。"""
    if len(pts) != 6:
        return None
    if [p["kind"] for p in pts] != ["H", "L", "H", "L", "H", "L"]:
        return None
    p0, p1, p2, p3, p4, p5 = [p["price"] for p in pts]
    w1 = p0 - p1
    w3 = p2 - p3
    w5 = p4 - p5
    if w1 <= 0 or w3 <= 0 or w5 <= 0:
        return None
    if p2 >= p0:
        return None
    if w3 < min(w1, w5) or p3 >= p1:
        return None
    diagonal = p4 > p1
    if p4 > p1 * 1.01:
        return None
    score = 3.0 + (0.6 if p5 < p3 else 0.1) + (0.4 if not diagonal else 0.0)
    return {
        "valid": True,
        "diagonal": diagonal,
        "score": score,
        "w1": w1,
        "w3": w3,
        "w5": w5,
    }


def _check_abc_down(pts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """校验 4 个拐点 (H-L-H-L) 是否构成下跌 A-B-C 调整结构。"""
    if len(pts) != 4:
        return None
    if [p["kind"] for p in pts] != ["H", "L", "H", "L"]:
        return None
    p0, pa, pb, pc = [p["price"] for p in pts]
    a_span = p0 - pa
    if a_span <= 0 or pb <= pa:
        return None
    b_retrace = (pb - pa) / a_span
    # B浪反弹允许微幅超A起点(1.05倍以内的平台型)
    if b_retrace > 1.05 or pb <= pa:
        return None
    if pc >= pb:
        return None
    c_span = pb - pc
    c_ratio = c_span / a_span
    # 得分偏置: 常见 B 回撤 0.23~0.95、C 延伸 0.35~1.85 给更高结构分
    score = 2.6
    if 0.23 <= b_retrace <= 0.90:
        score += 0.6
    if 0.35 <= c_ratio <= 1.85:
        score += 0.6
    if pc < pa:
        score += 0.2
    return {
        "valid": True,
        "score": score,
        "p0": p0,
        "pa": pa,
        "pb": pb,
        "pc": pc,
        "a_span": a_span,
        "b_retrace_ratio": b_retrace,
        "c_vs_a_ratio": c_ratio,
    }


def _check_abc_up(pts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """校验 4 个拐点 (L-H-L-H) 是否构成反弹 A-B-C 三浪结构。"""
    if len(pts) != 4:
        return None
    if [p["kind"] for p in pts] != ["L", "H", "L", "H"]:
        return None
    p0, pa, pb, pc = [p["price"] for p in pts]
    a_span = pa - p0
    if a_span <= 0 or pb >= pa:
        return None
    b_retrace = (pa - pb) / a_span
    if b_retrace > 1.05:
        return None
    if pc <= pb:
        return None
    c_span = pc - pb
    c_ratio = c_span / a_span
    score = 2.6
    if 0.23 <= b_retrace <= 0.90:
        score += 0.6
    if 0.35 <= c_ratio <= 1.85:
        score += 0.6
    if pc > pa:
        score += 0.2
    return {
        "valid": True,
        "score": score,
        "p0": p0,
        "pa": pa,
        "pb": pb,
        "pc": pc,
        "a_span": a_span,
        "b_retrace_ratio": b_retrace,
        "c_vs_a_ratio": c_ratio,
    }


class WaveEngine:
    """艾略特波浪（推动浪 1-5 + 调整浪 A-B-C）识别引擎。"""

    @staticmethod
    def analyze_waves(
        kline_rows_or_df: Union[List[Dict[str, Any]], pd.DataFrame],
        price_decimals: int = 2,
        scale_hint: str = "daily",
    ) -> Dict[str, Any]:
        bars = _normalize_bars(kline_rows_or_df)
        if len(bars) < 20:
            return {
                "available": False,
                "reason": "K线样本不足 (<20根)，暂无法划分波浪结构",
                "disclaimer": DEFAULT_DISCLAIMER,
            }

        min_thr, max_thr = _scale_thresholds(scale_hint)
        med_tr = _median_tr_pct(bars)
        thr_primary = _clamp(2.4 * med_tr, min_thr, max_thr)
        thr_fallback = _clamp(1.5 * med_tr, min_thr * 0.6, max_thr * 0.8)

        pivots = _extract_zigzag_pivots(bars, thr_primary)
        used_thr = thr_primary
        if len(pivots) < 4:
            pivots_fb = _extract_zigzag_pivots(bars, thr_fallback)
            if len(pivots_fb) > len(pivots):
                pivots = pivots_fb
                used_thr = thr_fallback
        if len(pivots) < 3:
            return {
                "available": False,
                "reason": "当前视窗波动收敛，尚未形成足够交替拐点",
                "disclaimer": DEFAULT_DISCLAIMER,
            }

        vis_low = min(b["low"] for b in bars)
        vis_high = max(b["high"] for b in bars)
        current_close = bars[-1]["close"]

        def _fmt_price(v: float) -> float:
            return round(float(v), price_decimals)

        def _on_chart(v: float) -> bool:
            if vis_low <= 0 or vis_high <= 0:
                return False
            return (vis_low * 0.82) <= v <= (vis_high * 1.18)

        def _make_level(name: str, price: float, role: str, desc: str) -> Dict[str, Any]:
            p = _fmt_price(price)
            return {
                "name": name,
                "price": p,
                "role": role,  # support | resistance | confirm | reference
                "desc": desc,
                "show_on_chart": _on_chart(p),
            }

        # ------------------------------------------------------------------
        # 候选模式打分优选:
        # 1) 复合模式: 上升5浪 + 下跌ABC (9点) 或 下跌5浪 + 反弹ABC (9点)
        # 2) 独立 ABC 调整/反弹 (4点)
        # 3) 独立 5 浪推动 (6点)
        # 4) 在途 3 点 ABC 推演 (3点)
        # ------------------------------------------------------------------
        best_candidate: Optional[Dict[str, Any]] = None

        # 1) 复合: 末尾 9 个点 -> 前 6 点为 5 浪，后 4 点(共用第5浪终点作为 A 起点)为 A-B-C
        if len(pivots) >= 9:
            seg9 = pivots[-9:]
            imp_up = _check_impulse_up(seg9[:6])
            abc_dn = _check_abc_down(seg9[5:9])
            if imp_up and abc_dn:
                best_candidate = {
                    "mode": "composite_up_abc_down",
                    "score": imp_up["score"] + abc_dn["score"] + 1.2,
                    "pts": seg9,
                    "imp": imp_up,
                    "abc": abc_dn,
                }
            imp_dn = _check_impulse_down(seg9[:6])
            abc_up = _check_abc_up(seg9[5:9])
            if imp_dn and abc_up:
                cand_score = imp_dn["score"] + abc_up["score"] + 1.2
                if best_candidate is None or cand_score > best_candidate["score"]:
                    best_candidate = {
                        "mode": "composite_down_abc_up",
                        "score": cand_score,
                        "pts": seg9,
                        "imp": imp_dn,
                        "abc": abc_up,
                    }

        # 2) 独立 5 浪 (末尾 6 点，满足艾略特三大铁律结构更严密，赋予高于 4 点 ABC 的优先权重)
        if len(pivots) >= 6:
            seg6 = pivots[-6:]
            imp_up = _check_impulse_up(seg6)
            if imp_up and (best_candidate is None or (imp_up["score"] + 1.2) > best_candidate["score"]):
                best_candidate = {
                    "mode": "impulse_up",
                    "score": imp_up["score"] + 1.2,
                    "pts": seg6,
                    "imp": imp_up,
                }
            imp_dn = _check_impulse_down(seg6)
            if imp_dn and (best_candidate is None or (imp_dn["score"] + 1.2) > best_candidate["score"]):
                best_candidate = {
                    "mode": "impulse_down",
                    "score": imp_dn["score"] + 1.2,
                    "pts": seg6,
                    "imp": imp_dn,
                }

        # 3) 独立 ABC (末尾 4 点，不再叠加人为 +0.4 偏置覆盖完整 5 浪推动)
        if len(pivots) >= 4:
            seg4 = pivots[-4:]
            abc_dn = _check_abc_down(seg4)
            if abc_dn and (best_candidate is None or abc_dn["score"] > best_candidate["score"]):
                best_candidate = {
                    "mode": "correction_abc_down",
                    "score": abc_dn["score"],
                    "pts": seg4,
                    "abc": abc_dn,
                }
            abc_up = _check_abc_up(seg4)
            if abc_up and (best_candidate is None or abc_up["score"] > best_candidate["score"]):
                best_candidate = {
                    "mode": "bounce_abc_up",
                    "score": abc_up["score"],
                    "pts": seg4,
                    "abc": abc_up,
                }

        # 4) 兜底: 若连 4 点 ABC 都未严格满足 (例如刚走出 0-A-B 三点或最后一段形态不规整), 取末尾 3~4 点构造在途参考
        if best_candidate is None:
            tail = pivots[-4:] if len(pivots) >= 4 else pivots[-3:]
            if len(tail) == 4:
                if tail[0]["kind"] == "H":
                    best_candidate = {"mode": "fallback_abc_down", "score": 1.0, "pts": tail}
                else:
                    best_candidate = {"mode": "fallback_abc_up", "score": 1.0, "pts": tail}
            else:
                if tail[0]["kind"] == "H":
                    best_candidate = {"mode": "developing_abc_down", "score": 0.8, "pts": tail}
                else:
                    best_candidate = {"mode": "developing_abc_up", "score": 0.8, "pts": tail}

        mode = best_candidate["mode"]
        pts = [dict(p) for p in best_candidate["pts"]]
        key_levels: List[Dict[str, Any]] = []
        abc_summary: Optional[Dict[str, Any]] = None
        impulse_summary: Optional[Dict[str, Any]] = None

        def _attach_labels(labels: List[str], groups: List[str]) -> List[Dict[str, Any]]:
            labeled: List[Dict[str, Any]] = []
            for p, lb, grp in zip(pts, labels, groups):
                item = dict(p)
                item["price"] = _fmt_price(item["price"])
                item["base_label"] = lb
                item["label"] = f"{lb}?" if (not item["confirmed"] and lb not in ("0", "起")) else lb
                item["wave_group"] = grp
                labeled.append(item)
            return labeled

        if mode in ("composite_up_abc_down", "composite_down_abc_up"):
            is_up_imp = mode == "composite_up_abc_down"
            labels = ["0", "1", "2", "3", "4", "5/0'", "A", "B", "C"]
            groups = ["impulse", "impulse", "impulse", "impulse", "impulse", "bridge", "abc", "abc", "abc"]
            labeled_pivots = _attach_labels(labels, groups)
            abc = best_candidate["abc"]
            imp = best_candidate["imp"]
            impulse_summary = {
                "direction": "up" if is_up_imp else "down",
                "diagonal": imp["diagonal"],
                "w1": _fmt_price(imp["w1"]),
                "w3": _fmt_price(imp["w3"]),
                "w5": _fmt_price(imp["w5"]),
            }
            if is_up_imp:
                c0618 = abc["pb"] - 0.618 * abc["a_span"]
                c1000 = abc["pb"] - 1.000 * abc["a_span"]
                c1618 = abc["pb"] - 1.618 * abc["a_span"]
                abc_summary = {
                    "direction": "down",
                    "a_start": _fmt_price(abc["p0"]),
                    "a_end": _fmt_price(abc["pa"]),
                    "b_end": _fmt_price(abc["pb"]),
                    "c_current": _fmt_price(abc["pc"]),
                    "b_retrace_ratio": round(abc["b_retrace_ratio"], 3),
                    "c_vs_a_ratio": round(abc["c_vs_a_ratio"], 3),
                    "c_0618_target": _fmt_price(c0618),
                    "c_1000_target": _fmt_price(c1000),
                    "c_1618_target": _fmt_price(c1618),
                }
                key_levels = [
                    _make_level("C=0.618×A 缩量止跌位", c0618, "support", "C浪温和调整目标位 (0.618倍A浪)"),
                    _make_level("C=1.000×A 等长核心位", c1000, "support", "标准ABC调整等长测算位 (1.0倍A浪)"),
                    _make_level("B浪颈线反转位", abc["pb"], "confirm", "放量站上此位确认C浪结束并转入新主升"),
                    _make_level("A浪前低观察锚", abc["pa"], "reference", "破底翻与底背离重点观测参考线"),
                ]
                if abc["c_vs_a_ratio"] >= 0.85 and c1618 > 0:
                    key_levels.append(_make_level("C=1.618×A 延伸极限位", c1618, "support", "弱势延伸极端测算位"))
                structure_type = "impulse_then_abc_down"
                structure_label = "五浪推动后 A-B-C 回调结构"
                current_wave = f"C浪{'演化中' if not labeled_pivots[-1]['confirmed'] else '阶段低点'} (C≈{abc['c_vs_a_ratio']:.2f}×A)"
                summary = (
                    f"已完成 1-5 上升推动浪（最高点 {abc['p0']:.2f}），当前处于 A-B-C 回调的 {current_wave}；"
                    f"B浪反弹回撤 A 浪 {abc['b_retrace_ratio']*100:.1f}%，C浪等长测算位 {_fmt_price(c1000):.{price_decimals}f}，"
                    f"右侧反转确认位在 B 浪高点 {_fmt_price(abc['pb']):.{price_decimals}f}。"
                )
            else:
                c0618 = abc["pb"] + 0.618 * abc["a_span"]
                c1000 = abc["pb"] + 1.000 * abc["a_span"]
                abc_summary = {
                    "direction": "up",
                    "a_start": _fmt_price(abc["p0"]),
                    "a_end": _fmt_price(abc["pa"]),
                    "b_end": _fmt_price(abc["pb"]),
                    "c_current": _fmt_price(abc["pc"]),
                    "b_retrace_ratio": round(abc["b_retrace_ratio"], 3),
                    "c_vs_a_ratio": round(abc["c_vs_a_ratio"], 3),
                    "c_0618_target": _fmt_price(c0618),
                    "c_1000_target": _fmt_price(c1000),
                }
                key_levels = [
                    _make_level("C=0.618×A 反弹阻力位", c0618, "resistance", "三浪反弹首道斐波那契阻力位"),
                    _make_level("C=1.000×A 等长目标位", c1000, "resistance", "三浪反弹等长主目标位"),
                    _make_level("B浪低点防守位", abc["pb"], "support", "破位则三浪反弹结构失效"),
                ]
                structure_type = "impulse_then_abc_up"
                structure_label = "五浪下跌后 A-B-C 反弹修复"
                current_wave = f"反弹 C 浪{'演化中' if not labeled_pivots[-1]['confirmed'] else '阶段高点'} (C≈{abc['c_vs_a_ratio']:.2f}×A)"
                summary = (
                    f"经历 5 浪下跌在 {abc['p0']:.2f} 见低后展开 A-B-C 三浪修复，当前处于 {current_wave}；"
                    f"B浪回踩 {abc['pb']:.2f}（回撤 A 浪 {abc['b_retrace_ratio']*100:.1f}%），"
                    f"C浪等长上方参考位 {_fmt_price(c1000):.{price_decimals}f}。"
                )

        elif mode in ("impulse_up", "impulse_down"):
            is_up = mode == "impulse_up"
            labeled_pivots = _attach_labels(["0", "1", "2", "3", "4", "5"], ["impulse"] * 6)
            imp = best_candidate["imp"]
            p0, p1, p2, p3, p4, p5 = [p["price"] for p in pts]
            impulse_summary = {
                "direction": "up" if is_up else "down",
                "diagonal": imp["diagonal"],
                "w1": _fmt_price(imp["w1"]),
                "w3": _fmt_price(imp["w3"]),
                "w5": _fmt_price(imp["w5"]),
            }
            if is_up:
                r382 = p5 - 0.382 * (p5 - p0)
                r500 = p5 - 0.500 * (p5 - p0)
                key_levels = [
                    _make_level("潜在A浪 0.382回撤支撑", r382, "support", "五浪末端若转入A-B-C调整的首道承接位"),
                    _make_level("4浪底结构防守线", p4, "support", "艾略特五浪经典回撤锚点，跌破警惕深幅调整"),
                    _make_level("0.500中轴参考位", r500, "reference", "五浪总升幅半分位"),
                ]
                structure_type = "impulse_up"
                structure_label = f"上升五浪推动结构{'(斜纹楔形)' if imp['diagonal'] else ''}"
                current_wave = "第 5 浪推进中" if not labeled_pivots[-1]["confirmed"] else "第 5 浪高点区域"
                summary = (
                    f"自 {p0:.2f} 起运行完整 1-2-3-4-5 上升推动浪（当前 {current_wave}，峰值 {p5:.2f}）；"
                    f"第 4 浪底 {_fmt_price(p4):.{price_decimals}f} 为结构防守底线，若见顶转入 A-B-C 调整，"
                    f"首道 0.382 回撤关注 {_fmt_price(r382):.{price_decimals}f}。"
                )
            else:
                r382 = p5 + 0.382 * (p0 - p5)
                key_levels = [
                    _make_level("潜在反弹A浪 0.382目标", r382, "resistance", "五浪下跌结束后的首道反抽目标"),
                    _make_level("4浪高点反转确认位", p4, "confirm", "站上4浪高点确认五浪下跌结构终结"),
                    _make_level("5浪新低参考锚", p5, "support", "当前5浪极值点"),
                ]
                structure_type = "impulse_down"
                structure_label = "下跌五浪推动结构"
                current_wave = "第 5 浪探底中" if not labeled_pivots[-1]["confirmed"] else "第 5 浪低点区域"
                summary = (
                    f"自 {p0:.2f} 起运行 1-2-3-4-5 下跌推动浪（当前 {current_wave}，低点 {p5:.2f}）；"
                    f"右侧转强需突破第 4 浪高点 {_fmt_price(p4):.{price_decimals}f}，潜在修复首目标 {_fmt_price(r382):.{price_decimals}f}。"
                )

        elif mode in ("correction_abc_down", "fallback_abc_down"):
            labeled_pivots = _attach_labels(["0", "A", "B", "C"], ["abc"] * 4)
            p0, pa, pb, pc = [p["price"] for p in pts]
            a_span = max(abs(p0 - pa), 1e-6)
            b_retrace = (pb - pa) / a_span
            c_ratio = max(0.0, (pb - pc) / a_span)
            c0618 = pb - 0.618 * a_span
            c1000 = pb - 1.000 * a_span
            c1618 = pb - 1.618 * a_span
            abc_summary = {
                "direction": "down",
                "a_start": _fmt_price(p0),
                "a_end": _fmt_price(pa),
                "b_end": _fmt_price(pb),
                "c_current": _fmt_price(pc),
                "b_retrace_ratio": round(b_retrace, 3),
                "c_vs_a_ratio": round(c_ratio, 3),
                "c_0618_target": _fmt_price(c0618),
                "c_1000_target": _fmt_price(c1000),
                "c_1618_target": _fmt_price(c1618),
            }
            key_levels = [
                _make_level("C=0.618×A 缩量止跌位", c0618, "support", "C浪温和调整目标位 (0.618倍A浪)"),
                _make_level("C=1.000×A 等长核心位", c1000, "support", "标准ABC调整等长测算位 (1.0倍A浪)"),
                _make_level("B浪颈线反转确认位", pb, "confirm", "突破B浪高点确认调整结束"),
                _make_level("A浪低点参考锚", pa, "reference", "前低结构对照位"),
            ]
            if c_ratio >= 0.85 and c1618 > 0:
                key_levels.append(_make_level("C=1.618×A 延伸极限位", c1618, "support", "强下跌延伸位"))
            structure_type = "correction_abc_down"
            structure_label = "调整浪 A-B-C 结构"
            current_wave = f"C浪{'在途演化' if not labeled_pivots[-1]['confirmed'] else '低点'} (C≈{c_ratio:.2f}×A)"
            summary = (
                f"高点 {p0:.2f} 见顶后走 A-B-C 三浪调整：A浪下探 {pa:.2f}，B浪反弹至 {pb:.2f}"
                f"（回撤 {b_retrace*100:.1f}%），当前 {current_wave}；"
                f"C浪关键测算位 0.618×A={_fmt_price(c0618):.{price_decimals}f} / 1.000×A={_fmt_price(c1000):.{price_decimals}f}。"
            )

        elif mode in ("bounce_abc_up", "fallback_abc_up"):
            labeled_pivots = _attach_labels(["0", "A", "B", "C"], ["abc"] * 4)
            p0, pa, pb, pc = [p["price"] for p in pts]
            a_span = max(abs(pa - p0), 1e-6)
            b_retrace = (pa - pb) / a_span
            c_ratio = max(0.0, (pc - pb) / a_span)
            c0618 = pb + 0.618 * a_span
            c1000 = pb + 1.000 * a_span
            c1618 = pb + 1.618 * a_span
            abc_summary = {
                "direction": "up",
                "a_start": _fmt_price(p0),
                "a_end": _fmt_price(pa),
                "b_end": _fmt_price(pb),
                "c_current": _fmt_price(pc),
                "b_retrace_ratio": round(b_retrace, 3),
                "c_vs_a_ratio": round(c_ratio, 3),
                "c_0618_target": _fmt_price(c0618),
                "c_1000_target": _fmt_price(c1000),
                "c_1618_target": _fmt_price(c1618),
            }
            key_levels = [
                _make_level("C=0.618×A 首目标位", c0618, "resistance", "三浪反弹 0.618 倍A浪参考位"),
                _make_level("C=1.000×A 等长目标位", c1000, "resistance", "三浪反弹等长核心目标位"),
                _make_level("B浪低点防守位", pb, "support", "跌破B浪回踩低点则上攻结构破坏"),
                _make_level("A浪前高突破锚", pa, "confirm", "放量站稳A浪高点确认C浪主升展开"),
            ]
            structure_type = "bounce_abc_up"
            structure_label = "三浪上攻 A-B-C 结构"
            current_wave = f"C浪{'推进中' if not labeled_pivots[-1]['confirmed'] else '高点'} (C≈{c_ratio:.2f}×A)"
            summary = (
                f"低点 {p0:.2f} 起走 A-B-C 三浪上攻：A浪冲高 {pa:.2f}，B浪回踩 {pb:.2f}"
                f"（回撤 {b_retrace*100:.1f}%），当前 {current_wave}；"
                f"上方 1.000×A 等长目标 {_fmt_price(c1000):.{price_decimals}f}，B浪防守线 {_fmt_price(pb):.{price_decimals}f}。"
            )

        elif mode == "developing_abc_down":
            labeled_pivots = _attach_labels(["0", "A", "B"], ["abc"] * 3)
            p0, pa, pb = [p["price"] for p in pts]
            a_span = max(p0 - pa, 1e-6)
            b_retrace = (pb - pa) / a_span
            c0618 = pb - 0.618 * a_span
            c1000 = pb - 1.000 * a_span
            abc_summary = {
                "direction": "down",
                "a_start": _fmt_price(p0),
                "a_end": _fmt_price(pa),
                "b_end": _fmt_price(pb),
                "c_current": _fmt_price(current_close),
                "b_retrace_ratio": round(b_retrace, 3),
                "c_vs_a_ratio": round(max(0.0, (pb - current_close) / a_span), 3),
                "c_0618_target": _fmt_price(c0618),
                "c_1000_target": _fmt_price(c1000),
            }
            key_levels = [
                _make_level("预演C=0.618×A 支撑位", c0618, "support", "若B浪见顶转C浪的温和目标"),
                _make_level("预演C=1.000×A 等长位", c1000, "support", "标准等长C浪测算位"),
                _make_level("A浪低点参考位", pa, "reference", "前低支撑参考"),
            ]
            structure_type = "developing_abc_down"
            structure_label = "在途 A-B-(C) 调整推演"
            current_wave = "B浪反弹末端 / 待转C浪"
            summary = f"已完成 0-A 下跌与 B 浪反弹（回撤 {b_retrace*100:.1f}%），若无法突破 {p0:.2f} 需留意潜在 C 浪展开。"

        else:
            labeled_pivots = _attach_labels(["0", "A", "B"], ["abc"] * 3)
            p0, pa, pb = [p["price"] for p in pts]
            a_span = max(pa - p0, 1e-6)
            b_retrace = (pa - pb) / a_span
            c0618 = pb + 0.618 * a_span
            c1000 = pb + 1.000 * a_span
            abc_summary = {
                "direction": "up",
                "a_start": _fmt_price(p0),
                "a_end": _fmt_price(pa),
                "b_end": _fmt_price(pb),
                "c_current": _fmt_price(current_close),
                "b_retrace_ratio": round(b_retrace, 3),
                "c_vs_a_ratio": round(max(0.0, (current_close - pb) / a_span), 3),
                "c_0618_target": _fmt_price(c0618),
                "c_1000_target": _fmt_price(c1000),
            }
            key_levels = [
                _make_level("预演C=0.618×A 阻力位", c0618, "resistance", "B浪企稳转C浪上攻首目标"),
                _make_level("预演C=1.000×A 等长位", c1000, "resistance", "等长C浪目标位"),
                _make_level("B浪低点防守线", pb, "support", "B浪回踩防守底线"),
            ]
            structure_type = "developing_abc_up"
            structure_label = "在途 A-B-(C) 上攻推演"
            current_wave = "B浪回踩企稳期 / 待转C浪"
            summary = f"已完成 0-A 上攻与 B 浪回踩（回撤 {b_retrace*100:.1f}%），守住 {_fmt_price(pb):.{price_decimals}f} 有望开启 C 浪推进。"

        return {
            "available": True,
            "structure_type": structure_type,
            "structure_label": structure_label,
            "current_wave": current_wave,
            "zigzag_pct": round(used_thr * 100, 2),
            "pivots": labeled_pivots,
            "abc_summary": abc_summary,
            "impulse_summary": impulse_summary,
            "key_levels": key_levels,
            "summary": summary,
            "disclaimer": DEFAULT_DISCLAIMER,
        }

