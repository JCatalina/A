"""
个股「⚡ 分时做T（T+0）」买卖点标记与大盘联动诊断引擎

核心原则:
1. 100% 严格因果(零未来函数): 第 i 根分时只允许使用 0..i 已发生的数据，绝不事后回填高低点;
2. 先判大盘联动与做T环境闸门(双向T / 仅正T防卖飞 / 仅反T防深套 / 禁T), 再基于精确 VWAP 乖离通道
   + 右侧止跌/滞涨拐头 + 量价背离 + 日线S1/R1/图谱防守位输出低吸(T-BUY)与高抛(T-SELL)观察点;
3. 实时模式取腾讯 1m 分时(新浪 5m 回退), 历史回放支持近5日腾讯1m精准分时与近6~22日新浪5m历史分时。
"""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests
from requests.adapters import HTTPAdapter

from core.cn_calendar import is_cn_trading_day, now_cn
from core.http_client import throttled_request
from core.market_rules import get_limit_pct

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
    _SH_TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    _SH_TZ = timezone(timedelta(hours=8))

EST_ROUND_TRIP_COST_PCT = 0.18
MIN_COOLDOWN_MINUTES = 20
REVERSE_COOLDOWN_MINUTES = 10


def _norm_code(code: str) -> str:
    s = str(code or "").strip().lower()
    for p in ("sh", "sz", "bj"):
        if s.startswith(p) and len(s) >= 8:
            s = s[2:]
    return s[:6]


def _full_symbol(code: str) -> str:
    s = str(code or "").strip().lower()
    if s.startswith(("sh", "sz", "bj")) and len(s) >= 8:
        return s
    c = _norm_code(s)
    if c.startswith(("4", "8", "92")):
        return f"bj{c}"
    if c.startswith(("6", "9", "5")):
        return f"sh{c}"
    return f"sz{c}"


def _prev_cn_trading_date(ref_date_str: str) -> str:
    """返回严格早于 ref_date_str 的最近一个 A 股已完成交易日 (YYYY-MM-DD)，杜绝当日收盘日线前视。"""
    try:
        d = datetime.strptime(str(ref_date_str)[:10], "%Y-%m-%d").date() - timedelta(days=1)
    except ValueError:
        d = now_cn().date() - timedelta(days=1)
    for _ in range(25):
        if is_cn_trading_day(d):
            return d.isoformat()
        d -= timedelta(days=1)
    return d.isoformat()


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _hhmm_to_minutes(t_str: str) -> int:
    s = str(t_str or "").replace(":", "").strip()
    if len(s) < 4:
        return -1
    try:
        return int(s[:2]) * 60 + int(s[2:4])
    except ValueError:
        return -1


def _trading_minutes(t_str: str) -> int:
    """扣除 11:30~13:00 的 90 分钟午休，返回连续交易分钟序号，防止跨午盘瞬间绕过冷却。"""
    m = _hhmm_to_minutes(t_str)
    if m < 0:
        return -1
    if m >= 13 * 60:
        return max(0, m - 9 * 60 - 30 - 90)
    if m > 11 * 60 + 30:
        return 120
    return max(0, m - 9 * 60 - 30)


def resolve_benchmark_index(code: str) -> Tuple[str, str]:
    """按个股板块前缀精准匹配对应大盘基准指数"""
    c = _norm_code(code)
    if c.startswith(("300", "301")):
        return "sz399006", "创业板指"
    if c.startswith(("688", "689")):
        return "sh000688", "科创50"
    if c.startswith(("000", "001", "002", "003")):
        return "sz399001", "深证成指"
    return "sh000001", "上证指数"


def parse_tencent_minute_rows(
    rows: List[str],
    prev_close: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], Optional[float]]:
    """
    解析腾讯 1 分钟分时序列 ("HHMM price cum_vol_hands cum_amount_yuan"):
    精确计算每分钟增量成交量及官方同步均价线 VWAP = cum_amount / (cum_vol * 100)。
    """
    if not rows:
        return [], prev_close

    parsed_raw: List[Tuple[str, float, float, float]] = []
    for line in rows:
        parts = str(line or "").strip().split()
        if len(parts) < 2:
            continue
        hhmm = parts[0]
        if len(hhmm) < 4 or not hhmm[:4].isdigit():
            continue
        px = _f(parts[1])
        if px is None or px <= 0:
            continue
        cum_vol = _f(parts[2]) or 0.0
        cum_amt = _f(parts[3]) if len(parts) > 3 else 0.0
        t_fmt = f"{hhmm[:2]}:{hhmm[2:4]}"
        parsed_raw.append((t_fmt, float(px), max(0.0, float(cum_vol)), max(0.0, float(cum_amt or 0.0))))

    if not parsed_raw:
        return [], prev_close

    pc = _f(prev_close)
    if pc is None or pc <= 0:
        pc = parsed_raw[0][1]

    bars: List[Dict[str, Any]] = []
    prev_cum_v = 0.0
    fallback_pv = 0.0
    fallback_v = 0.0

    for t_fmt, px, cum_v, cum_amt in parsed_raw:
        inc_v = max(0.0, cum_v - prev_cum_v)
        prev_cum_v = max(prev_cum_v, cum_v)

        fallback_pv += px * inc_v
        fallback_v += inc_v

        vwap = None
        if cum_v > 0 and cum_amt > 0:
            cand_vwap = cum_amt / (cum_v * 100.0)
            if px * 0.6 <= cand_vwap <= px * 1.4:
                vwap = cand_vwap
        if vwap is None:
            vwap = (fallback_pv / fallback_v) if fallback_v > 0 else px

        bars.append({
            "time": t_fmt,
            "price": round(px, 4),
            "vwap": round(float(vwap), 4),
            "pct": round((px / pc - 1.0) * 100.0, 3),
            "vwap_pct": round((float(vwap) / pc - 1.0) * 100.0, 3),
            "vol": round(inc_v, 1),
        })

    return bars, round(float(pc), 4)


def parse_sina_5m_for_date(
    klines: List[Dict[str, Any]],
    target_date: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[float], Optional[str]]:
    """
    从新浪 5 分钟 K 线列表提取指定交易日(默认最新一日)的 5 分钟分时序列及前收盘价。
    """
    if not isinstance(klines, list) or not klines:
        return [], None, None

    norm_rows: List[Tuple[str, str, float, float, float]] = []
    for k in klines:
        if not isinstance(k, dict):
            continue
        day_str = str(k.get("day") or "").strip()
        if len(day_str) < 16:
            continue
        d_part = day_str[:10]
        t_part = day_str[11:16]
        h = _f(k.get("high"))
        l = _f(k.get("low"))
        c = _f(k.get("close"))
        v = _f(k.get("volume")) or 0.0
        if c is None or c <= 0:
            continue
        typ = ((h + l + c) / 3.0) if (h is not None and l is not None) else c
        norm_rows.append((d_part, t_part, float(c), float(typ), max(0.0, float(v))))

    if not norm_rows:
        return [], None, None

    use_date = str(target_date).strip()[:10] if target_date else norm_rows[-1][0]
    day_items = [r for r in norm_rows if r[0] == use_date]
    if not day_items:
        return [], None, use_date

    prev_items = [r for r in norm_rows if r[0] < use_date]
    pc = prev_items[-1][2] if prev_items else day_items[0][2]

    bars: List[Dict[str, Any]] = []
    cum_pv = 0.0
    cum_v = 0.0
    for _, t_part, c_px, typ_px, vol_shares in day_items:
        vol_hands = vol_shares / 100.0
        cum_pv += typ_px * max(vol_shares, 1.0)
        cum_v += max(vol_shares, 1.0)
        vwap = cum_pv / cum_v if cum_v > 0 else c_px
        bars.append({
            "time": t_part,
            "price": round(c_px, 4),
            "vwap": round(float(vwap), 4),
            "pct": round((c_px / pc - 1.0) * 100.0, 3),
            "vwap_pct": round((float(vwap) / pc - 1.0) * 100.0, 3),
            "vol": round(vol_hands, 1),
        })
    return bars, round(float(pc), 4), use_date


def _rolling_corr(xs: List[float], ys: List[float]) -> Optional[float]:
    if len(xs) < 8 or len(xs) != len(ys):
        return None
    ax = np.asarray(xs, dtype=float)
    ay = np.asarray(ys, dtype=float)
    sx = float(np.std(ax))
    sy = float(np.std(ay))
    if sx <= 1e-9 or sy <= 1e-9:
        return None
    c = float(np.corrcoef(ax, ay)[0, 1])
    return round(c, 3) if math.isfinite(c) else None


def compute_intraday_t_signals(
    stock_bars: List[Dict[str, Any]],
    index_bars: List[Dict[str, Any]],
    prev_close: float,
    index_prev_close: Optional[float] = None,
    *,
    code: str = "",
    name: str = "",
    asof_date: Optional[str] = None,
    is_replay: bool = False,
    granularity: str = "1m",
    atr_pct: Optional[float] = None,
    daily_levels: Optional[Dict[str, Any]] = None,
    atlas_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    严格因果逐分钟扫描分时做T信号、大盘同步性与做T环境闸门 (zero lookahead)。
    """
    norm = _norm_code(code)
    bench_sym, bench_name = resolve_benchmark_index(norm)
    limit_pct = get_limit_pct(norm, name)
    is_30cm = limit_pct >= 29.0
    is_20cm = 19.0 <= limit_pct < 29.0
    is_5cm = limit_pct <= 6.0

    if not stock_bars or prev_close is None or prev_close <= 0:
        return {
            "available": False,
            "code": norm,
            "name": name or norm,
            "asof_date": asof_date,
            "is_replay": is_replay,
            "granularity": granularity,
            "message": "暂无可用的分时序列数据。",
        }

    # 自适应均价乖离阈值 (%): 按 30cm(北交所) / 20cm(双创) / 10cm(主板) / 5cm(ST) 分别映射并设上下限
    default_atr = 8.5 if is_30cm else (6.2 if is_20cm else (2.4 if is_5cm else 3.8))
    atr_val = float(atr_pct) if (atr_pct is not None and math.isfinite(float(atr_pct)) and float(atr_pct) > 0) else default_atr
    min_thr = 2.0 if is_30cm else (1.6 if is_20cm else (0.8 if is_5cm else 1.2))
    max_thr = 5.5 if is_30cm else (4.2 if is_20cm else (2.0 if is_5cm else 3.2))
    bias_thr = round(max(min_thr, min(max_thr, 0.32 * atr_val)), 2)

    # 整理日线关键结构位 (仅保留落在当日合理视窗内的参考线)
    s1_px = None
    r1_px = None
    if isinstance(daily_levels, dict):
        sups = daily_levels.get("supports") or []
        ress = daily_levels.get("resistances") or []
        if sups and isinstance(sups[0], dict):
            s1_px = _f(sups[0].get("center_price"))
        if ress and isinstance(ress[0], dict):
            r1_px = _f(ress[0].get("center_price"))
    if s1_px is not None and not (prev_close * 0.80 <= s1_px <= prev_close * 1.15):
        s1_px = None
    if r1_px is not None and not (prev_close * 0.85 <= r1_px <= prev_close * 1.22):
        r1_px = None

    dip_zone = None
    def_px = None
    if isinstance(atlas_context, dict):
        dz = atlas_context.get("dip_zone")
        if isinstance(dz, (list, tuple)) and len(dz) >= 2:
            d0, d1 = _f(dz[0]), _f(dz[1])
            if d0 and d1 and prev_close * 0.80 <= d0 <= prev_close * 1.15:
                dip_zone = [round(min(d0, d1), 2), round(max(d0, d1), 2)]
        dp = _f(atlas_context.get("defense_price"))
        if dp and prev_close * 0.80 <= dp <= prev_close * 1.15:
            def_px = round(dp, 2)

    # 按时间对齐大盘基准分时
    idx_map: Dict[str, float] = {}
    for ib in (index_bars or []):
        if ib.get("time") and ib.get("pct") is not None:
            idx_map[str(ib["time"])] = float(ib["pct"])
    sorted_idx_times = sorted(idx_map.keys())

    def _lookup_idx_pct(t_str: str, fallback: float = 0.0) -> float:
        if t_str in idx_map:
            return idx_map[t_str]
        best = fallback
        for kt in sorted_idx_times:
            if kt <= t_str:
                best = idx_map[kt]
            else:
                break
        return best

    corr_win = 30 if granularity == "1m" else 10
    peak_win = 15 if granularity == "1m" else 5
    slope_win = 20 if granularity == "1m" else 5
    rebound_low_win = 20 if granularity == "1m" else 6
    rebound_hi_win = 5 if granularity == "1m" else 2

    prices: List[float] = []
    vwaps_seen: List[float] = []
    vols: List[float] = []
    st_rets: List[float] = []
    idx_rets: List[float] = []
    aligned_idx_pcts: List[float] = []
    upper_band: List[float] = []
    lower_band: List[float] = []
    bias_series: List[float] = []
    signals: List[Dict[str, Any]] = []

    run_high = -1.0
    run_low = 1e18
    above_vwap_cnt = 0
    last_buy_min = -999
    last_sell_min = -999
    last_buy_px: Optional[float] = None
    last_sell_px: Optional[float] = None
    last_vwap_sup_min = -999
    last_vwap_res_min = -999
    last_idx_pct = 0.0
    last_env_code = "BOTH_OK"
    last_corr: Optional[float] = None
    last_vw_slope = 0.0

    for i, bar in enumerate(stock_bars):
        t_str = str(bar["time"])
        mins = _hhmm_to_minutes(t_str)
        t_mins = _trading_minutes(t_str)
        px = float(bar["price"])
        vwap = float(bar["vwap"])
        vol = float(bar.get("vol") or 0.0)
        pct = float(bar["pct"])

        run_high = max(run_high, px)
        run_low = min(run_low, px)
        if px >= vwap:
            above_vwap_cnt += 1

        idx_pct = _lookup_idx_pct(t_str, last_idx_pct)
        aligned_idx_pcts.append(round(idx_pct, 3))
        if i > 0:
            st_rets.append((px / prices[-1] - 1.0) * 100.0 if prices[-1] > 0 else 0.0)
            idx_rets.append(idx_pct - last_idx_pct)
        last_idx_pct = idx_pct

        prices.append(px)
        vwaps_seen.append(vwap)
        vols.append(vol)

        if i >= slope_win and vwaps_seen[i - slope_win] > 0:
            vw_slope = (vwap / vwaps_seen[i - slope_win] - 1.0) * 100.0
        else:
            vw_slope = 0.0
        last_vw_slope = vw_slope

        bias_i = ((px - vwap) / vwap * 100.0) if vwap > 0 else 0.0
        bias_series.append(round(bias_i, 2))
        upper_band.append(round(vwap * (1.0 + bias_thr / 100.0), 3))
        lower_band.append(round(vwap * (1.0 - bias_thr / 100.0), 3))

        amp_i = ((run_high - run_low) / prev_close * 100.0) if prev_close > 0 else 0.0
        above_ratio = above_vwap_cnt / (i + 1)
        rs_i = pct - idx_pct

        if len(st_rets) >= 8:
            last_corr = _rolling_corr(st_rets[-corr_win:], idx_rets[-corr_win:])

        # 实时判定做T环境闸门 (严格因果 VWAP 斜率三态顺势)
        near_limit = abs(pct) >= (limit_pct - 1.0)
        low_amp = (mins >= 10 * 60) and (amp_i < 1.2)
        if near_limit or low_amp:
            env_i = "FORBID"
        elif (vw_slope >= 0.10 and above_ratio >= 0.62 and pct >= 0.3) or (rs_i >= 1.5 and vw_slope >= 0.05 and above_ratio >= 0.60):
            env_i = "PREFER_LONG_T"
        elif (vw_slope <= -0.10 and above_ratio <= 0.38 and pct <= -0.3) or (rs_i <= -1.5 and vw_slope <= -0.05 and above_ratio <= 0.40):
            env_i = "PREFER_SHORT_T"
        else:
            env_i = "BOTH_OK"
        last_env_code = env_i

        is_flat_range = (env_i == "BOTH_OK") and (abs(vw_slope) <= 0.10)
        rg_floor = 2.2 if is_30cm else (1.8 if is_20cm else 1.4)
        rg_thr = round(max(rg_floor, bias_thr * 0.85), 2)

        # 09:40 前噪点过大不发信号
        if mins < 9 * 60 + 40 or i < 2 or env_i == "FORBID":
            continue

        # 判断量能特征: 最近3根均量 vs 前序波段峰值
        recent_vol = float(np.mean(vols[max(0, i - 2):i + 1]))
        prev_peak_vol = float(np.max(vols[max(0, i - peak_win):max(1, i - 2)])) if i >= 4 else recent_vol
        vol_shrink = prev_peak_vol > 0 and recent_vol <= prev_peak_vol * 0.75

        # 大盘同步急杀企稳 / 冲高回落辅助判断
        idx_turn_up = len(idx_rets) >= 3 and idx_rets[-1] > 0 and min(idx_rets[-3:-1]) < -0.05
        idx_turn_dn = len(idx_rets) >= 3 and idx_rets[-1] < 0 and max(idx_rets[-3:-1]) > 0.05

        # 右侧拐头标记
        p_prev = prices[i - 1]
        p_min3 = min(prices[i - 2], prices[i - 1], px)
        p_max3 = max(prices[i - 2], prices[i - 1], px)
        right_turn_up = (px > p_prev) and (px >= p_min3 * 1.001)
        right_turn_dn = (px < p_prev) and (px <= p_max3 * 0.999)

        # 1. 做T买点 (T-BUY): 09:40 ~ 14:35 (14:40后防T+1锁仓不发新买点，使用扣除午休的连续交易分钟冷却)
        if mins <= 14 * 60 + 35 and (t_mins - last_buy_min) >= MIN_COOLDOWN_MINUTES and (t_mins - last_sell_min) >= REVERSE_COOLDOWN_MINUTES and right_turn_up:
            near_s1 = (s1_px is not None and abs(px - s1_px) / s1_px <= 0.0045)
            near_dip = (dip_zone is not None and dip_zone[0] * 0.996 <= px <= dip_zone[1] * 1.004)
            pullback_from_high = ((run_high - px) / run_high * 100.0) if run_high > 0 else 0.0

            long_retest_buy = bool(
                env_i == "PREFER_LONG_T"
                and pullback_from_high >= 0.6
                and ((-0.4 <= bias_i <= 0.8) or near_s1 or near_dip)
                and rs_i >= 0.0
            )
            flat_range_buy = bool(
                is_flat_range
                and (bias_i <= -rg_thr or ((near_s1 or near_dip) and bias_i <= -0.7 * rg_thr))
            )
            short_buyback = bool(
                env_i == "PREFER_SHORT_T"
                and last_sell_min >= 0
                and last_sell_px is not None
                and px <= last_sell_px * 0.992
                and bias_i <= -max(1.5, bias_thr * 0.85)
                and vol_shrink
            )

            if long_retest_buy or flat_range_buy or short_buyback:
                is_strong = bool(vol_shrink or (last_corr is not None and last_corr >= 0.45 and idx_turn_up) or near_s1 or near_dip)
                if short_buyback:
                    lbl = "反T接回观察"
                    strength = "caution"
                    reasons = [
                        f"偏离均价线 {bias_i:+.2f}%",
                        "相对前序反T抛点回落且缩量企稳，仅限平仓接回降本，严禁盲目加仓",
                    ]
                elif long_retest_buy:
                    lbl = "顺势回踩均线买"
                    strength = "strong" if is_strong else "normal"
                    reasons = [f"偏离均价线 {bias_i:+.2f}%", f"均线斜率向上({vw_slope:+.2f}%)，顺势回踩VWAP企稳"]
                else:
                    lbl = "震荡超跌低吸"
                    strength = "strong" if is_strong else "normal"
                    reasons = [f"偏离均价线 {bias_i:+.2f}%", f"均线走平({vw_slope:+.2f}%)触发震荡超跌低吸"]

                if not short_buyback:
                    if near_s1:
                        reasons.append(f"回踩日线S1({s1_px:.2f})")
                    if near_dip:
                        reasons.append("落入图谱低吸区")
                    if vol_shrink:
                        reasons.append("杀跌缩量止跌")
                    if last_corr is not None and last_corr >= 0.45 and idx_turn_up:
                        reasons.append(f"{bench_name}同步企稳")

                signals.append({
                    "kind": "T-BUY",
                    "idx": i,
                    "time": t_str,
                    "price": round(px, 2),
                    "vwap": round(vwap, 2),
                    "bias_pct": round(bias_i, 2),
                    "strength": strength,
                    "label": lbl,
                    "reason": "，".join(reasons),
                    "env_code": env_i,
                })
                last_buy_min = t_mins
                last_buy_px = px

        # 2. 做T卖点 (T-SELL): 09:40 ~ 14:50
        if mins <= 14 * 60 + 50 and (t_mins - last_sell_min) >= MIN_COOLDOWN_MINUTES and (t_mins - last_buy_min) >= REVERSE_COOLDOWN_MINUTES and right_turn_dn:
            near_r1 = (r1_px is not None and abs(px - r1_px) / r1_px <= 0.0045)
            near_prev_close = abs(px - prev_close) / prev_close <= 0.005
            low_ref = min(prices[max(0, i - rebound_low_win):max(1, i - 1)])
            hi_ref = max(prices[max(0, i - rebound_hi_win):i + 1])
            rebound_ok = (i >= 4) and (low_ref > 0) and (hi_ref >= low_ref * 1.008)

            short_rebound_sell = bool(
                env_i == "PREFER_SHORT_T"
                and rebound_ok
                and ((-1.8 <= bias_i <= 0.4) or near_prev_close or near_r1)
                and rs_i <= 0.0
            )
            flat_range_sell = bool(
                is_flat_range
                and (bias_i >= rg_thr or (near_r1 and bias_i >= 0.7 * rg_thr))
            )
            long_take_profit_sell = bool(
                env_i == "PREFER_LONG_T"
                and last_buy_min >= 0
                and last_buy_px is not None
                and px >= last_buy_px * 1.008
                and bias_i >= max(bias_thr * 1.45, 2.8)
            )

            if short_rebound_sell or flat_range_sell or long_take_profit_sell:
                is_strong = bool(vol_shrink or (last_corr is not None and last_corr >= 0.45 and idx_turn_dn) or near_r1)
                if short_rebound_sell:
                    lbl = "顺势反抽均线抛"
                    strength = "strong" if is_strong else "normal"
                    reasons = [f"偏离均价线 {bias_i:+.2f}%", f"均线斜率向下({vw_slope:+.2f}%)，反抽均线受阻拐头"]
                    if near_r1:
                        reasons.append(f"受压日线R1({r1_px:.2f})")
                    elif near_prev_close:
                        reasons.append("反抽昨收位受阻")
                    reasons.append("弱势先抛降本（若放量站上均价线+0.6%及时回补防卖飞）")
                elif flat_range_sell:
                    lbl = "震荡冲高高抛"
                    strength = "strong" if is_strong else "normal"
                    reasons = [f"正偏离均价线 {bias_i:+.2f}%", f"均线走平({vw_slope:+.2f}%)触发震荡冲高高抛"]
                    if near_r1:
                        reasons.append(f"触及日线R1压力({r1_px:.2f})")
                    if vol_shrink:
                        reasons.append("冲高量能衰减")
                    if last_corr is not None and last_corr >= 0.45 and idx_turn_dn:
                        reasons.append(f"{bench_name}同步滞涨")
                else:
                    lbl = "正T止盈卖"
                    strength = "normal"
                    reasons = [f"正偏离均价线 {bias_i:+.2f}%", "已有正T买点且脉冲大幅乖离，分批兑现正T差价"]

                signals.append({
                    "kind": "T-SELL",
                    "idx": i,
                    "time": t_str,
                    "price": round(px, 2),
                    "vwap": round(vwap, 2),
                    "bias_pct": round(bias_i, 2),
                    "strength": strength,
                    "label": lbl,
                    "reason": "，".join(reasons),
                    "env_code": env_i,
                })
                last_sell_min = t_mins
                last_sell_px = px

        # 3. 均价线回踩/受压轻提示 (仅作结构参照, 扣除午休冷却 30 分钟; 修复原 0.05% 窄缝矛盾)
        if env_i == "PREFER_LONG_T" and i >= 3 and (t_mins - last_vwap_sup_min) >= 30 and (mins <= 14 * 60 + 30):
            prev_vwap = vwaps_seen[i - 1]
            was_above = max(prices[max(0, i - 5):i - 1]) > prev_vwap * 1.003 if i >= 3 and prev_vwap > 0 else False
            prev_near_vwap = prev_vwap > 0 and (-0.0025 <= (prices[i - 1] - prev_vwap) / prev_vwap <= 0.0035)
            if was_above and prev_near_vwap and px > prices[i - 1] and -0.15 <= bias_i <= 0.65:
                signals.append({
                    "kind": "VWAP-SUP",
                    "idx": i,
                    "time": t_str,
                    "price": round(px, 2),
                    "vwap": round(vwap, 2),
                    "bias_pct": round(bias_i, 2),
                    "strength": "ref",
                    "label": "均线回踩支撑",
                    "reason": "强势分时回踩VWAP均价线不破企稳",
                    "env_code": env_i,
                })
                last_vwap_sup_min = t_mins
        elif env_i == "PREFER_SHORT_T" and i >= 3 and (t_mins - last_vwap_res_min) >= 30 and (mins <= 14 * 60 + 45):
            prev_vwap = vwaps_seen[i - 1]
            was_below = min(prices[max(0, i - 5):i - 1]) < prev_vwap * 0.997 if i >= 3 and prev_vwap > 0 else False
            prev_near_vwap = prev_vwap > 0 and (-0.0035 <= (prices[i - 1] - prev_vwap) / prev_vwap <= 0.0025)
            if was_below and prev_near_vwap and px < prices[i - 1] and -0.65 <= bias_i <= 0.15:
                signals.append({
                    "kind": "VWAP-RES",
                    "idx": i,
                    "time": t_str,
                    "price": round(px, 2),
                    "vwap": round(vwap, 2),
                    "bias_pct": round(bias_i, 2),
                    "strength": "ref",
                    "label": "均线反抽受压",
                    "reason": "弱势反抽VWAP均价线受压回落",
                    "env_code": env_i,
                })
                last_vwap_res_min = t_mins

    # 汇总最新时点状态
    last_bar = stock_bars[-1]
    cur_px = float(last_bar["price"])
    cur_pct = float(last_bar["pct"])
    cur_vwap = float(last_bar["vwap"])
    cur_bias = bias_series[-1]
    cur_amp = round(((run_high - run_low) / prev_close * 100.0) if prev_close > 0 else 0.0, 2)
    cur_above_pct = round(above_vwap_cnt / len(stock_bars) * 100.0, 1)
    cur_idx_pct = aligned_idx_pcts[-1]
    rs_diff = round(cur_pct - cur_idx_pct, 2)
    cur_vw_slope = round(last_vw_slope, 3)

    if last_corr is None:
        sync_code, sync_label = "neutral", "样本累计中"
    elif last_corr >= 0.45:
        sync_code, sync_label = "sync", f"同步共振 (相关 {last_corr:+.2f})"
    elif last_corr <= -0.35:
        sync_code, sync_label = "inverse", f"逆势背离 (相关 {last_corr:+.2f})"
    else:
        sync_code, sync_label = "independent", f"独立走势 (相关 {last_corr:+.2f})"

    both_desc = (
        f"均价线走平({cur_vw_slope:+.2f}%)且振幅 {cur_amp:.2f}%，可围绕均值回归双向做 T（扣除约 {EST_ROUND_TRIP_COST_PCT}% 双边摩擦成本）。"
        if abs(cur_vw_slope) <= 0.10
        else f"均价线斜率过渡中({cur_vw_slope:+.2f}%)，振幅 {cur_amp:.2f}%，暂观望等待方向确立或均线走平（双边成本约 {EST_ROUND_TRIP_COST_PCT}%）。"
    )
    env_meta = {
        "BOTH_OK": ("🟢 适宜双向做 T", "ok", both_desc),
        "PREFER_LONG_T": ("🟠 仅宜正 T · 防卖飞", "long_only", f"均价线斜率向上({cur_vw_slope:+.2f}%)且跑赢{bench_name} {rs_diff:+.2f}%，严禁强势摸顶卖飞，仅回踩均价/支撑企稳时顺势正T。"),
        "PREFER_SHORT_T": ("🔵 仅宜反 T · 防深套", "short_only", f"均价线斜率向下({cur_vw_slope:+.2f}%)且跑输{bench_name} {rs_diff:+.2f}%，严禁无先手抄底接飞刀，仅反抽均线受阻时先抛降本（若放量站回均价线 +0.6% 立即回补防卖飞）。"),
        "FORBID": ("🔴 禁止做 T", "forbid", "触及涨跌停边缘或振幅过窄（织布机行情），空间无法覆盖做 T 摩擦成本或存在流动性锁死风险。"),
    }[last_env_code]

    times = [b["time"] for b in stock_bars]
    idx_mapped_prices = [round(prev_close * (1.0 + ip / 100.0), 3) for ip in aligned_idx_pcts]

    return {
        "available": True,
        "code": norm,
        "name": name or norm,
        "asof_date": asof_date,
        "is_replay": is_replay,
        "granularity": granularity,
        "prev_close": round(float(prev_close), 3),
        "price": round(cur_px, 2),
        "pct": round(cur_pct, 2),
        "vwap": round(cur_vwap, 2),
        "benchmark": {
            "symbol": bench_sym,
            "name": bench_name,
            "pct": round(cur_idx_pct, 2),
            "corr_30m": last_corr,
            "sync_code": sync_code,
            "sync_label": sync_label,
            "rs_diff_pct": rs_diff,
        },
        "environment": {
            "code": last_env_code,
            "label": env_meta[0],
            "tone": env_meta[1],
            "desc": env_meta[2],
            "amplitude_pct": cur_amp,
            "bias_thr_pct": bias_thr,
            "current_bias_pct": cur_bias,
            "above_vwap_pct": cur_above_pct,
            "vwap_slope_pct": cur_vw_slope,
            "model_version": "v2-vwap-trend",
            "est_cost_pct": EST_ROUND_TRIP_COST_PCT,
        },
        "levels": {
            "s1": round(s1_px, 2) if s1_px is not None else None,
            "r1": round(r1_px, 2) if r1_px is not None else None,
            "dip_zone": dip_zone,
            "defense_price": def_px,
        },
        "series": {
            "times": times,
            "prices": [round(float(b["price"]), 3) for b in stock_bars],
            "vwaps": [round(float(b["vwap"]), 3) for b in stock_bars],
            "upper_band": upper_band,
            "lower_band": lower_band,
            "vols": [round(float(b.get("vol") or 0.0), 1) for b in stock_bars],
            "pcts": [round(float(b["pct"]), 2) for b in stock_bars],
            "bias_pcts": bias_series,
            "index_pcts": aligned_idx_pcts,
            "index_mapped_prices": idx_mapped_prices,
        },
        "signals": signals,
        "disclaimer": "分时做T信号基于严格因果 VWAP 斜率顺势与震荡均值回归规则实时生成（无未来函数），仅作已有底仓波段降本观察辅助，不构成任何收益承诺。",
    }


class IntradayTEngine:
    """并发拉取分时数据并生成因果做T诊断结果（支持实时 + 近22日历史复盘）"""

    QQ_MINUTE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query"
    QQ_DAY_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/day/query"
    SINA_5M_URL = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"

    def __init__(self, data_fetcher: Any = None, scanner_engine: Any = None, atlas_picker_engine: Any = None) -> None:
        self.data_fetcher = data_fetcher
        self.scanner_engine = scanner_engine
        self.atlas_picker_engine = atlas_picker_engine
        self._lock = threading.RLock()
        self._http_lock = threading.RLock()
        self._http_session: Optional[requests.Session] = None
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _session(self) -> requests.Session:
        with self._http_lock:
            if self._http_session is None:
                s = requests.Session()
                s.trust_env = False
                s.headers.update({
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://gu.qq.com/",
                })
                adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                self._http_session = s
            return self._http_session

    def _http_get(self, url: str, timeout: float = 5.0, headers: Optional[Dict[str, str]] = None) -> requests.Response:
        with throttled_request(url) as probe:
            with self._http_lock:
                resp = self._session().get(url, timeout=timeout, headers=headers)
            if resp.status_code >= 400:
                probe.mark_error(f"HTTP {resp.status_code}")
            return resp

    @staticmethod
    def _is_trading() -> bool:
        now = datetime.now(_SH_TZ)
        if now.weekday() >= 5:
            return False
        hhmm = now.hour * 100 + now.minute
        return (925 <= hhmm <= 1135) or (1255 <= hhmm <= 1505)

    def _fetch_live_minute(self, full_sym: str) -> Tuple[List[Dict[str, Any]], Optional[float], Optional[str], str]:
        try:
            resp = self._http_get(f"{self.QQ_MINUTE_URL}?code={full_sym}", timeout=5)
            if resp.status_code == 200:
                js = resp.json()
                node = ((js or {}).get("data") or {}).get(full_sym) or {}
                d_node = node.get("data") or {}
                rows = d_node.get("data") or []
                d_raw = str(d_node.get("date") or "").strip()
                date_fmt = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}" if len(d_raw) == 8 else None
                qt = ((node.get("qt") or {}).get(full_sym)) or []
                pc = _f(qt[4]) if len(qt) > 4 else None
                if isinstance(rows, list) and rows:
                    bars, used_pc = parse_tencent_minute_rows(rows, pc)
                    if bars:
                        return bars, used_pc, date_fmt, "1m"
        except Exception as e:
            logger.debug("qq minute failed %s: %s", full_sym, e)

        # 回退新浪 5m 最新交易日
        try:
            resp = self._http_get(
                f"{self.SINA_5M_URL}?symbol={full_sym}&scale=5&ma=no&datalen=60",
                timeout=5,
                headers={"Referer": "https://finance.sina.com.cn/"},
            )
            if resp.status_code == 200 and resp.text.strip().startswith("["):
                bars, pc, dt = parse_sina_5m_for_date(resp.json(), target_date=None)
                if bars:
                    return bars, pc, dt, "5m"
        except Exception as e:
            logger.debug("sina 5m live fallback failed %s: %s", full_sym, e)

        return [], None, None, "1m"

    def _fetch_history_minute(self, full_sym: str, target_date: str) -> Tuple[List[Dict[str, Any]], Optional[float], str]:
        ymd = target_date.replace("-", "")
        # 1) 优先腾讯 day/query 近5日 1m 精准分时
        try:
            resp = self._http_get(f"{self.QQ_DAY_URL}?code={full_sym}", timeout=5)
            if resp.status_code == 200:
                js = resp.json()
                days = (((js or {}).get("data") or {}).get(full_sym) or {}).get("data") or []
                if isinstance(days, list) and days:
                    # 按日期升序排序以便取前一日最后一根做 prev_close
                    sorted_days = sorted([d for d in days if isinstance(d, dict) and d.get("date")], key=lambda x: str(x.get("date")))
                    for idx, item in enumerate(sorted_days):
                        if str(item.get("date")) == ymd and isinstance(item.get("data"), list) and item["data"]:
                            pc = None
                            if idx > 0 and isinstance(sorted_days[idx - 1].get("data"), list) and sorted_days[idx - 1]["data"]:
                                last_prev = str(sorted_days[idx - 1]["data"][-1]).split()
                                if len(last_prev) >= 2:
                                    pc = _f(last_prev[1])
                            bars, used_pc = parse_tencent_minute_rows(item["data"], pc)
                            if bars:
                                return bars, used_pc, "1m"
        except Exception as e:
            logger.debug("qq day/query failed %s (%s): %s", full_sym, target_date, e)

        # 2) 超过5日回退新浪 5m 历史分时 (覆盖近 ~22 个交易日)
        try:
            resp = self._http_get(
                f"{self.SINA_5M_URL}?symbol={full_sym}&scale=5&ma=no&datalen=1023",
                timeout=6,
                headers={"Referer": "https://finance.sina.com.cn/"},
            )
            if resp.status_code == 200 and resp.text.strip().startswith("["):
                bars, pc, _ = parse_sina_5m_for_date(resp.json(), target_date=target_date)
                if bars:
                    return bars, pc, "5m"
        except Exception as e:
            logger.debug("sina 5m history failed %s (%s): %s", full_sym, target_date, e)

        return [], None, "5m"

    def analyze(self, code: str, target_date: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        norm = _norm_code(code)
        if not norm:
            return {"available": False, "message": "无效股票代码"}

        cutoff = str(target_date).strip()[:10] if target_date else None
        cache_key = f"{norm}|{cutoff or 'live'}"
        ttl = (20 if self._is_trading() else 1800) if not cutoff else 3600

        with self._lock:
            hit = self._cache.get(cache_key)
            if hit and not force and (time.time() - hit[0]) < ttl:
                return hit[1]

        full_sym = _full_symbol(norm)
        bench_sym, _ = resolve_benchmark_index(norm)

        # 严格因果：日线上下文(ATR%、支撑压力带、图谱上下文)一律截断至目标日的前一已完成交易日 (T-1 收盘)
        # 实时模式下须先获取分时实际交易日 st_date，再反推其前一个交易日 ctx_asof，杜绝周末/休市/盘前当日日线泄漏
        def _load_daily_ctx(ctx_asof_date: str) -> Dict[str, Any]:
            out: Dict[str, Any] = {"name": "", "atr_pct": None, "levels": None, "atlas": None}
            if self.data_fetcher is not None:
                try:
                    nm = self.data_fetcher.get_stock_name(norm, allow_remote=True) or ""
                    out["name"] = "" if nm in (norm, f"标的{norm}") else nm
                except Exception:
                    pass
            if self.scanner_engine is not None:
                try:
                    daily_res = self.scanner_engine.analyze_single_stock(norm, period="daily", asof_date=ctx_asof_date)
                    if isinstance(daily_res, dict):
                        cand_nm = str(daily_res.get("name") or "").strip()
                        if cand_nm and cand_nm not in (norm, f"标的{norm}"):
                            out["name"] = cand_nm
                        out["levels"] = daily_res.get("clustered_levels")
                        kline = daily_res.get("kline_chart_data") or []
                        if len(kline) >= 10:
                            tail = kline[-16:]
                            tr_pcts: List[float] = []
                            for idx_k in range(1, len(tail)):
                                cur_k = tail[idx_k]
                                prev_k = tail[idx_k - 1]
                                try:
                                    h_k = float(cur_k["high"])
                                    l_k = float(cur_k["low"])
                                    prev_c = float(prev_k["close"])
                                except (KeyError, TypeError, ValueError):
                                    continue
                                if prev_c > 0 and h_k > 0 and l_k > 0:
                                    tr = max(h_k - l_k, abs(h_k - prev_c), abs(l_k - prev_c))
                                    tr_pcts.append(tr / prev_c * 100.0)
                            if tr_pcts:
                                out["atr_pct"] = float(np.mean(tr_pcts[-15:]))
                except Exception:
                    pass
            if self.atlas_picker_engine is not None:
                try:
                    out["atlas"] = self.atlas_picker_engine.lookup_stock_atlas_context(norm, target_date=ctx_asof_date)
                except Exception:
                    pass
            return out

        if cutoff:
            ctx_asof = _prev_cn_trading_date(cutoff)
            with ThreadPoolExecutor(max_workers=3) as ex:
                f_st = ex.submit(self._fetch_history_minute, full_sym, cutoff)
                f_idx = ex.submit(self._fetch_history_minute, bench_sym, cutoff)
                f_ctx = ex.submit(_load_daily_ctx, ctx_asof)
                st_bars, st_pc, gran = f_st.result()
                idx_bars, idx_pc, _ = f_idx.result()
                asof_date = cutoff
                ctx = f_ctx.result()
        else:
            with ThreadPoolExecutor(max_workers=2) as ex:
                f_st = ex.submit(self._fetch_live_minute, full_sym)
                f_idx = ex.submit(self._fetch_live_minute, bench_sym)
                st_bars, st_pc, st_date, gran = f_st.result()
                idx_bars, idx_pc, _, _ = f_idx.result()
            asof_date = st_date or now_cn().strftime("%Y-%m-%d")
            ctx_asof = _prev_cn_trading_date(asof_date)
            ctx = _load_daily_ctx(ctx_asof)

        if not st_bars or st_pc is None:
            msg = (
                f"历史回放日 {cutoff} 超出免费分时源回溯窗口（腾讯近5日1m / 新浪近22日5m），暂无法还原当日分时做T。"
                if cutoff else f"暂未获取到 {norm} 的实时分时行情数据。"
            )
            return {
                "available": False,
                "code": norm,
                "name": ctx.get("name") or norm,
                "asof_date": asof_date,
                "is_replay": bool(cutoff),
                "message": msg,
            }

        res = compute_intraday_t_signals(
            st_bars,
            idx_bars,
            st_pc,
            idx_pc,
            code=norm,
            name=ctx.get("name") or norm,
            asof_date=asof_date,
            is_replay=bool(cutoff),
            granularity=gran,
            atr_pct=ctx.get("atr_pct"),
            daily_levels=ctx.get("levels"),
            atlas_context=ctx.get("atlas"),
        )
        with self._lock:
            self._cache[cache_key] = (time.time(), res)
        return res

