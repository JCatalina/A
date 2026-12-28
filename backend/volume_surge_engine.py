"""
异常放量突击与量价阶段判定引擎 (v4.10.0)

金融理论依据:
- 正向异象: Gervais, Kaniel & Mingelgrin (2001, Journal of Finance) "The High-Volume Return Premium"
  —— 长期缩量沉寂后突发放量吸引增量关注，在 A 股做空受限条件下中低位更容易演化为波段起涨。
- 风险红线: Liu, Stambaugh & Yuan (2019, JFE) 中国异常换手异象警示
  —— 高位天量滞涨与巨阴派发长期期望为负，必须与低位点火严格区分。

核心工程契约:
1. 近期 M 日均量 vs 历史 N 日基准严格前移 M 日 (零自相关稀释)。
2. 盘中交易时段支持 A 股去 U 型成交进度折算全日量 (09:30~09:35 保护钳位)，盘后与历史回放严格锁定收盘实量。
3. 历史面板为后复权 (O/H/L/C) + 不复权收盘 (raw_close)，实时快照拼接严格按 hfq_k 对齐，输出价位全部还原为真实不复权价。
4. 统计诚实性: 0~100 客观结构分仅反映量价与位置共振度，非未来涨跌概率；支持参数化 Point-in-Time 回测体检。
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from atlas_picker_engine import (
    DEFAULT_PANEL_PATH,
    _board_limit_params,
    _load_panel_matrix_cached,
)
from core.atomic_io import atomic_write_json
from core.cn_calendar import is_cn_trading_day, now_cn, to_cn_naive
from core.http_client import ThreadLocalHttpClient, get_request_priority, request_priority
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

BASELINE_OPTIONS = ("prev_1d", "ma5", "ma10", "ma20", "ma60", "max20")
RECENT_DAYS_OPTIONS = (1, 2, 3, 5, 10)
MODE_OPTIONS = ("bullish_surge", "low_accum", "breakout_surge", "all_anomaly")
STAGE_OPTIONS = ("ALL", "early", "mid", "late", "divergence")
SORT_OPTIONS = ("surge_ratio", "score", "amount_yi", "change_pct", "streak_days")

BASELINE_LABELS = {
    "prev_1d": "对比前1日(倍量柱)",
    "ma5": "前5日均量",
    "ma10": "前10日均量",
    "ma20": "前20日均量",
    "ma60": "前60日均量",
    "max20": "前20日最大量",
}

MODE_LABELS = {
    "bullish_surge": "🔥 有效放量进攻",
    "low_accum": "🧲 低位倍量潜伏",
    "breakout_surge": "🚀 放量平台突破",
    "all_anomaly": "📡 全量异动扫描",
}

STAGE_META = {
    "early": ("🌱 起涨点", "early"),
    "mid": ("🚀 中期接力", "mid"),
    "late": ("🔥 后期警戒", "late"),
    "divergence": ("⚡ 放量分歧", "divergence"),
}

ROUND_TRIP_COST = 0.0025
MIN_BACKTEST_SAMPLES = 10
LIVE_QUOTES_TTL_SEC = 20.0
MAX_BT_CACHE_SIZE = 24

# A股盘中去U型累计成交占比曲线 (交易分钟 0~240 -> 累计成交占比)
_INTRADAY_VOL_CURVE: Tuple[Tuple[int, float], ...] = (
    (0, 0.00),
    (15, 0.13),
    (30, 0.24),
    (60, 0.37),
    (90, 0.48),
    (120, 0.58),
    (150, 0.68),
    (180, 0.78),
    (210, 0.88),
    (240, 1.00),
)


def _norm_code(raw: Any) -> str:
    s = str(raw or "").strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[-6:].zfill(6) if digits else ""


def _symbol_prefix(code: str) -> str:
    c = _norm_code(code)
    if c.startswith(("92", "4", "8")):
        return f"bj{c}"
    if c.startswith(("60", "68", "90", "11", "51")):
        return f"sh{c}"
    return f"sz{c}"


def _f(val: Any) -> Optional[float]:
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(val: Any, digits: int = 2) -> Optional[float]:
    v = _f(val)
    return None if v is None else round(float(v), digits)


def estimate_intraday_volume_progress(now_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """
    计算 A 股盘中去 U 型累计成交进度比例 (0.06 ~ 1.00)。
    非交易日、盘前 (<09:30) 或盘后 (>=15:00) 返回 progress=1.0, is_intraday=False。
    """
    cur = to_cn_naive(now_dt)
    if not is_cn_trading_day(cur.date()):
        return {"is_intraday": False, "progress": 1.0, "elapsed_minutes": 240, "early_warning": False}

    t = cur.time()
    if t < dtime(9, 30) or t >= dtime(15, 0):
        return {"is_intraday": False, "progress": 1.0, "elapsed_minutes": 240, "early_warning": False}

    mins_of_day = cur.hour * 60 + cur.minute + cur.second / 60.0
    if mins_of_day <= 11 * 60 + 30:
        elapsed = max(0.0, mins_of_day - (9 * 60 + 30))
    elif mins_of_day < 13 * 60:
        elapsed = 120.0
    else:
        elapsed = 120.0 + min(120.0, mins_of_day - 13 * 60)

    progress = 1.0
    for idx in range(len(_INTRADAY_VOL_CURVE) - 1):
        m0, p0 = _INTRADAY_VOL_CURVE[idx]
        m1, p1 = _INTRADAY_VOL_CURVE[idx + 1]
        if m0 <= elapsed <= m1:
            frac = (elapsed - m0) / max(1e-9, float(m1 - m0))
            progress = p0 + (p1 - p0) * frac
            break

    early_warning = elapsed < 5.0
    progress = max(0.06, min(1.0, progress))
    return {
        "is_intraday": True,
        "progress": round(progress, 4),
        "elapsed_minutes": int(round(elapsed)),
        "early_warning": early_warning,
    }


def compute_volume_ratio_metrics(
    vols: np.ndarray,
    t: int,
    recent_days: int = 1,
    baseline: str = "ma5",
    today_vol_override: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    计算近期 M 日均量 vs 历史 N 日基准的放量倍数，严格保证历史窗口在 <= t - M，绝不重叠稀释。
    同时返回基于中位量的稳健辅助倍率 median_ratio。
    """
    if t < 1 or t >= len(vols):
        return None
    m = max(1, int(recent_days))
    if t - m < 0:
        return None

    today_v = _f(today_vol_override) if today_vol_override is not None else _f(vols[t])
    if today_v is None or today_v <= 0:
        return None

    recent_slice = np.asarray(vols[t - m + 1 : t + 1], dtype=np.float64).copy()
    recent_slice[-1] = today_v
    valid_recent = recent_slice[np.isfinite(recent_slice) & (recent_slice > 0)]
    min_recent = max(1, math.ceil(0.6 * m))
    if len(valid_recent) < min_recent:
        return None
    recent_vol = float(np.mean(valid_recent))

    base_end = t - m + 1  # Python slice right-open, i.e. idx <= t - m
    if base_end <= 0:
        return None

    if baseline == "prev_1d":
        v_prev = _f(vols[t - m])
        if v_prev is None or v_prev <= 0:
            return None
        base_vol = v_prev
        median_vol = v_prev
    elif baseline == "max20":
        start_b = max(0, base_end - 20)
        b_slice = np.asarray(vols[start_b:base_end], dtype=np.float64)
        valid_b = b_slice[np.isfinite(b_slice) & (b_slice > 0)]
        if len(valid_b) < 10:
            return None
        base_vol = float(np.max(valid_b))
        median_vol = float(np.median(valid_b))
    else:
        win_map = {"ma5": 5, "ma10": 10, "ma20": 20, "ma60": 60}
        n = win_map.get(baseline, 5)
        start_b = max(0, base_end - n)
        b_slice = np.asarray(vols[start_b:base_end], dtype=np.float64)
        valid_b = b_slice[np.isfinite(b_slice) & (b_slice > 0)]
        if len(valid_b) < max(1, math.ceil(0.6 * n)):
            return None
        base_vol = float(np.mean(valid_b))
        median_vol = float(np.median(valid_b))

    if base_vol <= 0:
        return None
    surge_ratio = recent_vol / base_vol
    median_ratio = recent_vol / median_vol if median_vol > 0 else surge_ratio
    return {
        "surge_ratio": float(surge_ratio),
        "median_ratio": float(median_ratio),
        "recent_vol": float(recent_vol),
        "base_vol": float(base_vol),
        "today_vol": float(today_v),
        "base_label": BASELINE_LABELS.get(baseline, baseline),
    }


def classify_surge_stage(
    code: str,
    o_seq: np.ndarray,
    h_seq: np.ndarray,
    l_seq: np.ndarray,
    c_seq: np.ndarray,
    v_seq: np.ndarray,
    t: int,
    multiplier: float,
    recent_days: int,
    surge_ratio: float,
    today_vol_eff: float,
    change_pct: float,
    ma20_t: float,
    bbi_t: float,
) -> Dict[str, Any]:
    """
    基于连续放量天数、60日位置分位、MA20乖离、启动后累计涨幅与影线形态，
    进行白盒阶段判定：early(起涨点) / mid(中期接力) / late(后期警戒) / divergence(放量分歧)。
    """
    o_t = float(o_seq[t])
    h_t = float(h_seq[t])
    l_t = float(l_seq[t])
    c_t = float(c_seq[t])

    # 1. 常态基线量 (排除近期 M 日, 避免近期持续堆量把常态基线拉高而错判持续天数)
    m = max(1, int(recent_days))
    norm_end = max(1, t - m + 1)
    norm_start = max(0, norm_end - 20)
    norm_slice = np.asarray(v_seq[norm_start:norm_end], dtype=np.float64)
    valid_norm = norm_slice[np.isfinite(norm_slice) & (norm_slice > 0)]
    if len(valid_norm) < 5:
        fallback_slice = np.asarray(v_seq[max(0, t - 20) : t + 1], dtype=np.float64)
        valid_norm = fallback_slice[np.isfinite(fallback_slice) & (fallback_slice > 0)]
    norm_vol = float(np.median(valid_norm)) if len(valid_norm) > 0 else max(1.0, today_vol_eff)

    day_thresh = max(1.5, 0.75 * float(multiplier)) * norm_vol
    today_vs_norm = today_vol_eff / max(1e-9, norm_vol)

    # 2. 连续放量天数与近10日放量天数追踪
    streak_days = 1 if (surge_ratio >= multiplier or today_vol_eff >= day_thresh) else 0
    if streak_days > 0:
        for k in range(t - 1, max(-1, t - 20), -1):
            vk = _f(v_seq[k])
            if vk is not None and vk >= day_thresh:
                streak_days += 1
            else:
                break

    heavy_days_10d = 0
    for k in range(max(0, t - 9), t + 1):
        vk = today_vol_eff if k == t else _f(v_seq[k])
        if vk is not None and vk >= day_thresh:
            heavy_days_10d += 1

    eff_streak = max(1, streak_days)
    start_idx = max(0, t - eff_streak + 1)
    if start_idx > 0 and _f(c_seq[start_idx - 1]) and float(c_seq[start_idx - 1]) > 0:
        pre_start_close = float(c_seq[start_idx - 1])
    else:
        pre_start_close = float(o_seq[start_idx]) if _f(o_seq[start_idx]) else c_t
    ret_since_start = (c_t / max(1e-9, pre_start_close) - 1.0) * 100.0

    # 3. 空间位置与K线实体几何特征
    w60_start = max(0, t - 59)
    h60 = np.asarray(h_seq[w60_start : t + 1], dtype=np.float64)
    l60 = np.asarray(l_seq[w60_start : t + 1], dtype=np.float64)
    h60_v = h60[np.isfinite(h60) & (h60 > 0)]
    l60_v = l60[np.isfinite(l60) & (l60 > 0)]
    high_60 = float(np.max(h60_v)) if len(h60_v) else h_t
    low_60 = float(np.min(l60_v)) if len(l60_v) else l_t
    if high_60 > low_60:
        pos_60_pct = max(0.0, min(100.0, (c_t - low_60) / (high_60 - low_60) * 100.0))
    else:
        pos_60_pct = 50.0

    bias_ma20 = ((c_t / ma20_t) - 1.0) * 100.0 if (math.isfinite(ma20_t) and ma20_t > 0) else 0.0
    above_ma20 = bool(math.isfinite(ma20_t) and ma20_t > 0 and c_t >= ma20_t)
    above_bbi = bool(math.isfinite(bbi_t) and bbi_t > 0 and c_t >= bbi_t)

    idx_10 = max(0, t - 10)
    c_10 = _f(c_seq[idx_10])
    ret_10d = ((c_t / c_10) - 1.0) * 100.0 if (c_10 and c_10 > 0) else change_pct

    rng_t = h_t - l_t
    if rng_t > 1e-9:
        close_pos = max(0.0, min(1.0, (c_t - l_t) / rng_t))
        upper_shadow_ratio = max(0.0, (h_t - max(o_t, c_t)) / rng_t)
    else:
        close_pos = 1.0 if change_pct >= 0 else 0.0
        upper_shadow_ratio = 0.0

    is_stagnant = (upper_shadow_ratio >= 0.45 and close_pos < 0.45)
    is_bear_dump = (change_pct < -1.0 or (c_t < o_t and change_pct < 0.5))

    is_large_board, _, _, _ = _board_limit_params(code)
    early_ret_max = 18.0 if is_large_board else 12.0
    mid_ret_max = 40.0 if is_large_board else 28.0

    # 4. 四态阶段判定
    if change_pct <= 0 and c_t < o_t:
        if pos_60_pct > 65.0:
            stage = "late"
            behavior_tag = "🔻 高位放量派发"
        else:
            stage = "divergence"
            behavior_tag = "⚡ 放量分歧/撬板"
    elif (
        eff_streak >= 7
        or heavy_days_10d >= 7
        or ret_since_start > mid_ret_max
        or bias_ma20 > 22.0
        or (pos_60_pct > 82.0 and today_vs_norm >= 3.0)
        or (pos_60_pct > 75.0 and is_stagnant)
    ):
        stage = "late"
        if is_stagnant:
            behavior_tag = "⚠️ 高位放量滞涨"
        elif eff_streak >= 7:
            behavior_tag = "🔥 连续堆量末端"
        else:
            behavior_tag = "🔥 高位放量加速"
    elif (
        (eff_streak <= 2 or (eff_streak <= 4 and ret_since_start <= 10.0))
        and pos_60_pct <= 65.0
        and bias_ma20 <= 10.0
        and ret_since_start <= early_ret_max
        and not is_stagnant
        and not is_bear_dump
    ):
        stage = "early"
        behavior_tag = "🔥 底部倍量点火" if pos_60_pct <= 40.0 else "🌱 放量起涨首波"
    else:
        stage = "mid"
        if is_stagnant:
            behavior_tag = "⚠️ 放量长上影换手"
        else:
            behavior_tag = "🚀 放量中期推进"

    stage_label, stage_tone = STAGE_META[stage]
    stage_reason = (
        f"连续{eff_streak}天放量(近10日{heavy_days_10d}天) · "
        f"启动累涨 {ret_since_start:+.1f}% · 60日分位 {pos_60_pct:.0f}% · MA20乖离 {bias_ma20:+.1f}%"
    )

    # 5. 倍量柱结构防守位 (后复权坐标, 外部再乘 raw_scale 还原真实价)
    start_body_low = min(float(o_seq[start_idx]), float(c_seq[start_idx]))
    today_body_low = min(o_t, c_t)
    if stage == "early":
        defense_hfq = max(l_t * 0.99, today_body_low * 0.99)
    elif stage == "mid":
        defense_hfq = max(start_body_low * 0.99, l_t * 0.985)
    else:
        defense_hfq = max(today_body_low * 0.99, l_t * 0.99)

    return {
        "stage": stage,
        "stage_label": stage_label,
        "stage_tone": stage_tone,
        "stage_reason": stage_reason,
        "behavior_tag": behavior_tag,
        "streak_days": int(eff_streak),
        "heavy_days_10d": int(heavy_days_10d),
        "ret_since_start": round(ret_since_start, 2),
        "pos_60_pct": round(pos_60_pct, 1),
        "bias_ma20": round(bias_ma20, 2),
        "ret_10d": round(ret_10d, 2),
        "above_ma20": above_ma20,
        "above_bbi": above_bbi,
        "close_pos_pct": round(close_pos * 100.0, 1),
        "upper_shadow_pct": round(upper_shadow_ratio * 100.0, 1),
        "is_stagnant": bool(is_stagnant),
        "is_bear_dump": bool(is_bear_dump),
        "defense_hfq": float(defense_hfq),
        "norm_vol": float(norm_vol),
    }


def _match_pattern_mode(
    mode: str,
    o_t: float,
    c_t: float,
    change_pct: float,
    high_20_prev: float,
    stage_info: Dict[str, Any],
) -> bool:
    """4 种量价形态模式判定"""
    if mode == "all_anomaly":
        return True

    close_pos_ok = stage_info["close_pos_pct"] >= 45.0
    bullish_ok = (change_pct > 0.0) and (c_t >= o_t or change_pct >= 2.0) and close_pos_ok
    if mode == "bullish_surge":
        return bullish_ok
    if mode == "low_accum":
        return (
            bullish_ok
            and stage_info["pos_60_pct"] <= 60.0
            and stage_info["ret_10d"] <= 15.0
            and change_pct >= 1.5
        )
    if mode == "breakout_surge":
        break_h20 = math.isfinite(high_20_prev) and high_20_prev > 0 and c_t >= high_20_prev * 0.995
        break_ma = stage_info["above_ma20"] and stage_info["above_bbi"]
        return bullish_ok and (break_h20 or break_ma)
    return bullish_ok


def _compute_structure_score(
    surge_ratio: float,
    amount_yi: float,
    stage_info: Dict[str, Any],
    above_high20: bool,
) -> float:
    """
    0~100 客观结构评分（非未来涨跌概率）：
    综合评估放量有效度、实体饱满度、位置性价比、趋势承接与流动性容量。
    """
    vol_pts = min(22.0, max(0.0, (surge_ratio - 1.0) * 8.5))
    body_pts = min(22.0, stage_info["close_pos_pct"] * 0.22)

    pos = stage_info["pos_60_pct"]
    if pos <= 55.0:
        pos_pts = 24.0
    elif pos <= 72.0:
        pos_pts = 16.0
    elif pos <= 85.0:
        pos_pts = 8.0
    else:
        pos_pts = 2.0

    trend_pts = 0.0
    if stage_info["above_bbi"]:
        trend_pts += 7.0
    if stage_info["above_ma20"]:
        trend_pts += 5.0
    if above_high20:
        trend_pts += 4.0

    stage_bonus = {"early": 10.0, "mid": 6.0, "divergence": -6.0, "late": -10.0}.get(stage_info["stage"], 0.0)
    liq_pts = min(6.0, math.log1p(max(0.0, amount_yi)) * 2.2)

    raw = vol_pts + body_pts + pos_pts + trend_pts + stage_bonus + liq_pts
    if stage_info["is_stagnant"]:
        raw -= 10.0
    if stage_info["is_bear_dump"]:
        raw -= 15.0
    return round(max(0.0, min(100.0, raw)), 1)


def _build_vol_bars_10d(
    dates: List[str],
    o_seq: np.ndarray,
    c_seq: np.ndarray,
    v_seq: np.ndarray,
    t: int,
    base_vol: float,
    recent_days: int,
    today_vol_eff: float,
    today_is_up: bool,
) -> List[Dict[str, Any]]:
    """构造近 10 日相对基准量比柱数据，供前端绘制内联 SVG 微型柱状图"""
    bars: List[Dict[str, Any]] = []
    start = max(0, t - 9)
    denom = max(1.0, float(base_vol))
    win_start = max(0, t - max(1, int(recent_days)) + 1)
    for k in range(start, t + 1):
        vk = today_vol_eff if k == t else (_f(v_seq[k]) or 0.0)
        ratio = round(vk / denom, 2)
        if k == t:
            is_up = bool(today_is_up)
        else:
            ok = _f(o_seq[k])
            ck = _f(c_seq[k])
            is_up = bool(ck is not None and ok is not None and ck >= ok)
        bars.append({
            "date": str(dates[k])[:10] if k < len(dates) else "",
            "ratio": ratio,
            "is_up": is_up,
            "in_recent": k >= win_start,
        })
    return bars


class VolumeSurgeEngine:
    """
    异常放量突击选股与量价阶段判定引擎
    """

    def __init__(
        self,
        data_fetcher: Any = None,
        panel_path: str = DEFAULT_PANEL_PATH,
        quote_fetcher: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
    ) -> None:
        self.data_fetcher = data_fetcher
        self.panel_path = panel_path
        self._quote_fetcher = quote_fetcher
        self._http = ThreadLocalHttpClient(pool_size=6, default_timeout=5.0)
        self._quotes_lock = threading.Lock()
        self._quotes_cache: Dict[str, Any] = {"ts": 0.0, "data": {}, "version": 0}
        self._quotes_refreshing = False
        self._quotes_event: Optional[threading.Event] = None
        self._quotes_snapshot_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "cache", "live", "volume_surge_quotes.json"
        )
        self._scan_cache_lock = threading.Lock()
        self._scan_cache: OrderedDict[Tuple[Any, ...], Dict[str, Any]] = OrderedDict()
        self._bt_lock = threading.Lock()
        self._bt_cache: OrderedDict[Tuple[Any, ...], Dict[str, Any]] = OrderedDict()
        if self._quote_fetcher is None:
            self._hydrate_quotes_snapshot()

    def _hydrate_quotes_snapshot(self) -> None:
        if not os.path.exists(self._quotes_snapshot_path):
            return
        try:
            if (time.time() - os.path.getmtime(self._quotes_snapshot_path)) > 7 * 86400:
                return
            import json as _json
            with open(self._quotes_snapshot_path, "r", encoding="utf-8") as fh:
                data = _json.load(fh)
            if isinstance(data, dict) and data:
                # ts=0.0 标记冷启动磁盘旧报价：首次进放量 Tab 毫秒秒返并后台单飞刷新最新 800 股报价
                self._quotes_cache = {"ts": 0.0, "data": data, "version": 1}
        except Exception:
            pass

    def _save_quotes_snapshot(self, data: Dict[str, Dict[str, Any]]) -> None:
        if not data:
            return
        try:
            atomic_write_json(self._quotes_snapshot_path, data, ensure_ascii=False)
        except Exception as exc:
            logger.debug("volume_surge quotes snapshot save failed: %s", exc)

    def _fetch_tencent_batch_quotes_live(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        chunks = [codes[i : i + 60] for i in range(0, len(codes), 60)]
        results: Dict[str, Dict[str, Any]] = {}
        res_lock = threading.Lock()
        prio = get_request_priority()

        def _fetch_chunk(chunk: List[str]) -> None:
            with request_priority(prio):
                syms = ",".join(_symbol_prefix(c) for c in chunk)
                url = f"http://qt.gtimg.cn/q={syms}"
                try:
                    text = self._http.get_text(url, timeout=5.0, encoding="gbk", attempts=1)
                    if not text:
                        return
                    local_map: Dict[str, Dict[str, Any]] = {}
                    for line in text.strip().split(";"):
                        if "~" not in line:
                            continue
                        parts = line.split("~")
                        if len(parts) < 39:
                            continue
                        code = _norm_code(parts[2])
                        price = _f(parts[3])
                        prev_close = _f(parts[4])
                        open_p = _f(parts[5])
                        vol_hands = _f(parts[6])
                        high_p = _f(parts[33])
                        low_p = _f(parts[34])
                        amt_wan = _f(parts[37])
                        turnover = _f(parts[38])
                        raw_dt = str(parts[30] or "")
                        snap_date = f"{raw_dt[:4]}-{raw_dt[4:6]}-{raw_dt[6:8]}" if len(raw_dt) >= 8 and raw_dt[:8].isdigit() else None
                        if not code or price is None or price <= 0:
                            continue
                        if open_p is None or open_p <= 0:
                            continue
                        vol_shares = (vol_hands or 0.0) * 100.0
                        amt_yuan = (amt_wan or 0.0) * 10000.0
                        if vol_shares <= 0:
                            continue
                        chg_pct = ((price / prev_close) - 1.0) * 100.0 if (prev_close and prev_close > 0) else 0.0
                        local_map[code] = {
                            "code": code,
                            "name": str(parts[1] or "").strip(),
                            "price": price,
                            "prev_close": prev_close or price,
                            "open": open_p,
                            "high": high_p if (high_p and high_p > 0) else max(open_p, price),
                            "low": low_p if (low_p and low_p > 0) else min(open_p, price),
                            "volume": vol_shares,
                            "amount": amt_yuan,
                            "turnover": turnover,
                            "change_pct": chg_pct,
                            "date": snap_date,
                        }
                    if local_map:
                        with res_lock:
                            results.update(local_map)
                except Exception as e:
                    logger.debug("batch tencent quote chunk failed: %s", e)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_fetch_chunk, chunks))

        if results:
            with self._quotes_lock:
                ver = int(self._quotes_cache.get("version", 0)) + 1
                self._quotes_cache = {"ts": time.time(), "data": results, "version": ver}
            self._save_quotes_snapshot(results)
            realtime_hub.publish("volume_surge")
        return results

    def _fetch_tencent_batch_quotes(self, codes: List[str], force: bool = False) -> Dict[str, Dict[str, Any]]:
        """批量拉取腾讯完整实时快照 (每批60只, SWR + Single-Flight 非阻塞刷新)"""
        if not codes:
            return {}
        now_ts = time.time()
        stale_data = None
        need_bg = False
        wait_ev: Optional[threading.Event] = None
        my_ev: Optional[threading.Event] = None
        with self._quotes_lock:
            cached_data = self._quotes_cache.get("data") or {}
            if not force and cached_data:
                if (now_ts - self._quotes_cache["ts"]) < LIVE_QUOTES_TTL_SEC:
                    return cached_data
                stale_data = cached_data
                if not self._quotes_refreshing:
                    self._quotes_refreshing = True
                    need_bg = True
            elif self._quotes_refreshing and self._quotes_event is not None:
                wait_ev = self._quotes_event
            else:
                self._quotes_refreshing = True
                my_ev = threading.Event()
                self._quotes_event = my_ev

        if stale_data is not None:
            if need_bg:
                bg_codes = list(codes)

                def _bg_quotes() -> None:
                    try:
                        with request_priority("background"):
                            self._fetch_tencent_batch_quotes_live(bg_codes)
                    finally:
                        with self._quotes_lock:
                            self._quotes_refreshing = False

                threading.Thread(target=_bg_quotes, daemon=True, name="volume-surge-quotes-swr").start()
            return stale_data

        if wait_ev is not None:
            wait_ev.wait(timeout=12.0)
            with self._quotes_lock:
                if self._quotes_cache.get("data"):
                    return self._quotes_cache["data"]

        try:
            return self._fetch_tencent_batch_quotes_live(codes)
        finally:
            if my_ev is not None:
                with self._quotes_lock:
                    self._quotes_refreshing = False
                    if self._quotes_event is my_ev:
                        self._quotes_event = None
                my_ev.set()

    def _get_live_quotes_and_meta(
        self, codes: List[str], force: bool = False
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """获取实时快照 + 行业/名称元数据"""
        meta_map: Dict[str, Dict[str, Any]] = {}
        if self.data_fetcher is not None:
            try:
                stock_list = self.data_fetcher.get_stock_list() or []
                for s in stock_list:
                    c = _norm_code(s.get("code"))
                    if c:
                        meta_map[c] = s
            except Exception as e:
                logger.debug("stock list meta fetch failed: %s", e)

        if self._quote_fetcher is not None:
            quotes = self._quote_fetcher(codes) or {}
        else:
            quotes = self._fetch_tencent_batch_quotes(codes, force=force)
        return quotes, meta_map

    def _resolve_stock_meta(self, code: str, quote: Optional[Dict[str, Any]], meta_map: Dict[str, Dict[str, Any]]) -> Tuple[str, str]:
        m = meta_map.get(code) or {}
        name = (quote or {}).get("name") or m.get("name") or ""
        if not name and self.data_fetcher is not None:
            try:
                name = self.data_fetcher.get_stock_name(code)
            except Exception:
                name = ""
        if not name:
            name = f"标的{code}"
        ind = m.get("industry") or ""
        if not ind and self.data_fetcher is not None:
            try:
                ind = self.data_fetcher.get_stock_industry(code)
            except Exception:
                ind = ""
        return str(name).strip(), str(ind or "主板").strip()

    @staticmethod
    def _empty_response(reason: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "available": False,
            "reason": reason,
            "asof_date": None,
            "is_replay": False,
            "is_projected": False,
            "intraday_progress": 1.0,
            "elapsed_minutes": 240,
            "early_warning": False,
            "universe_size": 0,
            "panel_source": None,
            "params": params,
            "stage_counts": {"ALL": 0, "early": 0, "mid": 0, "late": 0, "divergence": 0},
            "total_matched": 0,
            "items": [],
            "disclaimer": "异常放量突击选股基于客观量价规则与位置分位筛选，0~100结构分非未来涨跌概率，请结合防守位严控回撤。",
        }

    def scan(
        self,
        multiplier: float = 2.0,
        recent_days: int = 1,
        baseline: str = "ma5",
        mode: str = "bullish_surge",
        stage: str = "ALL",
        min_amount_yi: float = 3.0,
        use_projected: bool = True,
        exclude_limit_up: bool = True,
        target_date: Optional[str] = None,
        sort_by: str = "surge_ratio",
        limit: int = 80,
        now_dt: Optional[datetime] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """执行异常放量突击扫描与起涨点/中期/后期阶段判定"""
        mult = max(1.1, min(20.0, float(multiplier)))
        rec_days = int(recent_days) if int(recent_days) in RECENT_DAYS_OPTIONS else 1
        base = baseline if baseline in BASELINE_OPTIONS else "ma5"
        md = mode if mode in MODE_OPTIONS else "bullish_surge"
        stg_filter = stage if stage in STAGE_OPTIONS else "ALL"
        min_amt_yi = max(0.0, float(min_amount_yi))
        sort_key = sort_by if sort_by in SORT_OPTIONS else "surge_ratio"
        lim = max(10, min(200, int(limit)))
        td = str(target_date).strip()[:10] if target_date else None

        params = {
            "multiplier": mult,
            "recent_days": rec_days,
            "baseline": base,
            "baseline_label": BASELINE_LABELS.get(base, base),
            "mode": md,
            "mode_label": MODE_LABELS.get(md, md),
            "stage": stg_filter,
            "min_amount_yi": min_amt_yi,
            "use_projected": bool(use_projected),
            "exclude_limit_up": bool(exclude_limit_up),
            "sort_by": sort_key,
            "limit": lim,
        }

        bundle = _load_panel_matrix_cached(self.panel_path)
        if not bundle or not bundle.get("dates") or not bundle.get("codes"):
            return self._empty_response("本地日K历史面板尚未就绪，请先等待启动预热或构建 factor_panel.npz", params)

        dates: List[str] = list(bundle["dates"])
        codes: List[str] = list(bundle["codes"])
        O = bundle["O"]
        H = bundle["H"]
        L = bundle["L"]
        C = bundle["C"]
        V = bundle["V"]
        A = bundle["A"]
        RC = bundle.get("RC")

        is_replay = bool(td)
        if is_replay:
            valid_idx = [i for i, d in enumerate(dates) if d <= td]
            if not valid_idx:
                return self._empty_response(f"历史回放日期 {td} 早于面板起始日 {dates[0]}", params)
            end_t = valid_idx[-1]
            dates_cut = dates[: end_t + 1]
            O_cut = O[: end_t + 1]
            H_cut = H[: end_t + 1]
            L_cut = L[: end_t + 1]
            C_cut = C[: end_t + 1]
            V_cut = V[: end_t + 1]
            A_cut = A[: end_t + 1]
            RC_cut = RC[: end_t + 1] if RC is not None else None
            quotes: Dict[str, Dict[str, Any]] = {}
            meta_map: Dict[str, Dict[str, Any]] = {}
            if self.data_fetcher is not None:
                try:
                    for s in (self.data_fetcher.get_stock_list() or []):
                        c = _norm_code(s.get("code"))
                        if c:
                            meta_map[c] = s
                except Exception:
                    pass
            prog_info = {"is_intraday": False, "progress": 1.0, "elapsed_minutes": 240, "early_warning": False}
            is_projected = False
            asof_date = dates_cut[-1]
        else:
            quotes, meta_map = self._get_live_quotes_and_meta(codes, force=bool(force))
            dates_cut = dates
            O_cut, H_cut, L_cut, C_cut, V_cut, A_cut, RC_cut = O, H, L, C, V, A, RC
            prog_info = estimate_intraday_volume_progress(now_dt)
            is_projected = bool(use_projected and prog_info["is_intraday"])
            snap_dates = [str(q.get("date"))[:10] for q in quotes.values() if q.get("date")]
            asof_date = max([dates_cut[-1], *snap_dates]) if snap_dates else dates_cut[-1]

        # 同参数 + 同报价版本 + 同折算进度命中轻量内存缓存（<1ms 秒返，跳过 800 股循环重算）
        scan_cache_key = None
        if self._quote_fetcher is None and now_dt is None:
            with self._quotes_lock:
                q_ver = int(self._quotes_cache.get("version", 0))
            scan_cache_key = (
                bundle["sig"], q_ver, td or "live", round(mult, 2), rec_days, base, md,
                stg_filter, round(min_amt_yi, 2), bool(use_projected), bool(exclude_limit_up),
                sort_key, lim, round(prog_info["progress"], 3) if is_projected else 1.0,
            )
            if not force:
                with self._scan_cache_lock:
                    cached_scan = self._scan_cache.get(scan_cache_key)
                    if cached_scan is not None:
                        self._scan_cache.move_to_end(scan_cache_key)
                        return cached_scan

        progress_factor = prog_info["progress"] if is_projected else 1.0
        min_amt_yuan = min_amt_yi * 1e8

        all_matched_items: List[Dict[str, Any]] = []
        stage_counts = {"ALL": 0, "early": 0, "mid": 0, "late": 0, "divergence": 0}

        for j, code in enumerate(codes):
            q = quotes.get(code) if not is_replay else None
            name, industry = self._resolve_stock_meta(code, q, meta_map)
            if name.startswith(("ST", "*ST", "退")):
                continue

            o_col = O_cut[:, j]
            h_col = H_cut[:, j]
            l_col = L_cut[:, j]
            c_col = C_cut[:, j]
            v_col = V_cut[:, j]
            a_col = A_cut[:, j]
            rc_col = RC_cut[:, j] if RC_cut is not None else None

            q_date = str(q["date"])[:10] if (not is_replay and q is not None and q.get("date")) else ""
            last_panel_date = dates_cut[-1]
            # 仅当实时快照日期不早于本地面板最新交易日时才拼接实时数据，防止停牌/旧缓存与新面板串行错配
            if q_date and q_date >= last_panel_date:
                # 确定后复权乘数因子 hfq_k
                if q_date == last_panel_date and len(c_col) >= 2:
                    hist_idx = len(c_col) - 2
                else:
                    hist_idx = len(c_col) - 1
                c_hist = _f(c_col[hist_idx]) if hist_idx >= 0 else None
                rc_hist = _f(rc_col[hist_idx]) if (rc_col is not None and hist_idx >= 0) else None
                prev_close_q = _f(q.get("prev_close"))
                # 新交易日(或含当日行时对齐昨收)优先用除权后实时 prev_close 算复权因子，防止除权日出现假暴跌断崖
                if (
                    c_hist and c_hist > 0
                    and prev_close_q and prev_close_q > 0
                    and (q_date > last_panel_date or (q_date == last_panel_date and len(c_col) >= 2))
                ):
                    hfq_k = c_hist / prev_close_q
                elif c_hist and rc_hist and rc_hist > 0:
                    hfq_k = c_hist / rc_hist
                else:
                    hfq_k = 1.0

                q_open_hfq = float(q["open"]) * hfq_k
                q_high_hfq = float(q["high"]) * hfq_k
                q_low_hfq = float(q["low"]) * hfq_k
                q_close_hfq = float(q["price"]) * hfq_k
                q_vol = float(q["volume"])
                q_amt = float(q["amount"])

                if q_date == last_panel_date:
                    o_seq = o_col.copy(); o_seq[-1] = q_open_hfq
                    h_seq = h_col.copy(); h_seq[-1] = q_high_hfq
                    l_seq = l_col.copy(); l_seq[-1] = q_low_hfq
                    c_seq = c_col.copy(); c_seq[-1] = q_close_hfq
                    v_seq = v_col.copy(); v_seq[-1] = q_vol
                    a_seq = a_col.copy(); a_seq[-1] = q_amt
                    seq_dates = dates_cut
                else:
                    o_seq = np.append(o_col, q_open_hfq)
                    h_seq = np.append(h_col, q_high_hfq)
                    l_seq = np.append(l_col, q_low_hfq)
                    c_seq = np.append(c_col, q_close_hfq)
                    v_seq = np.append(v_col, q_vol)
                    a_seq = np.append(a_col, q_amt)
                    seq_dates = dates_cut + [q_date]

                raw_price = float(q["price"])
                raw_scale = raw_price / max(1e-9, q_close_hfq) if q_close_hfq > 0 else 1.0
                change_pct = float(q["change_pct"])
                turnover = _r(q.get("turnover"), 2)
                raw_vol_today = q_vol
                amt_today = q_amt
            else:
                o_seq, h_seq, l_seq, c_seq, v_seq, a_seq = o_col, h_col, l_col, c_col, v_col, a_col
                seq_dates = dates_cut
                t_last = len(c_seq) - 1
                if t_last < 25:
                    continue
                c_last = _f(c_seq[t_last])
                c_prev = _f(c_seq[t_last - 1])
                if not c_last or not c_prev or c_last <= 0 or c_prev <= 0:
                    continue
                rc_last = _f(rc_col[t_last]) if rc_col is not None else None
                raw_price = float(rc_last) if (rc_last and rc_last > 0) else float(c_last)
                raw_scale = raw_price / max(1e-9, c_last)
                change_pct = (c_last / c_prev - 1.0) * 100.0
                turnover = None
                raw_vol_today = _f(v_seq[t_last]) or 0.0
                amt_today = _f(a_seq[t_last]) or 0.0

            t_idx = len(c_seq) - 1
            if t_idx < 25:
                continue

            o_t = _f(o_seq[t_idx])
            h_t = _f(h_seq[t_idx])
            l_t = _f(l_seq[t_idx])
            c_t = _f(c_seq[t_idx])
            if not (o_t and h_t and l_t and c_t and o_t > 0 and c_t > 0 and raw_vol_today > 0):
                continue

            # 流动性过滤 (盘中折算量不用于虚增实际已成交额, 或使用已成交额过滤)
            eff_amt = amt_today / progress_factor if is_projected else amt_today
            if eff_amt < min_amt_yuan:
                continue

            # 排除涨停封死买不进标的
            _, limit_up_pct, _, _ = _board_limit_params(code)
            is_limit_up = bool(change_pct >= limit_up_pct - 0.15 and abs(c_t - h_t) <= max(1e-6, c_t * 0.002))
            if exclude_limit_up and is_limit_up:
                continue

            today_vol_eff = raw_vol_today / progress_factor if is_projected else raw_vol_today
            vol_metrics = compute_volume_ratio_metrics(
                v_seq, t_idx, recent_days=rec_days, baseline=base, today_vol_override=today_vol_eff
            )
            if not vol_metrics or vol_metrics["surge_ratio"] < mult:
                continue

            # 均线 & 20日高点
            c_ma20_slice = c_seq[max(0, t_idx - 19) : t_idx + 1]
            c_ma20_v = c_ma20_slice[np.isfinite(c_ma20_slice) & (c_ma20_slice > 0)]
            ma20_t = float(np.mean(c_ma20_v)) if len(c_ma20_v) >= 15 else math.nan

            bbi_parts = []
            for bw in (3, 6, 12, 24):
                bsl = c_seq[max(0, t_idx - bw + 1) : t_idx + 1]
                bv = bsl[np.isfinite(bsl) & (bsl > 0)]
                if len(bv) == bw:
                    bbi_parts.append(float(np.mean(bv)))
            bbi_t = float(np.mean(bbi_parts)) if len(bbi_parts) == 4 else math.nan

            h20_slice = c_seq[max(0, t_idx - 20) : t_idx]
            h20_v = h20_slice[np.isfinite(h20_slice) & (h20_slice > 0)]
            high_20_prev = float(np.max(h20_v)) if len(h20_v) >= 10 else math.nan

            stage_info = classify_surge_stage(
                code=code,
                o_seq=o_seq,
                h_seq=h_seq,
                l_seq=l_seq,
                c_seq=c_seq,
                v_seq=v_seq,
                t=t_idx,
                multiplier=mult,
                recent_days=rec_days,
                surge_ratio=vol_metrics["surge_ratio"],
                today_vol_eff=today_vol_eff,
                change_pct=change_pct,
                ma20_t=ma20_t,
                bbi_t=bbi_t,
            )

            if not _match_pattern_mode(md, o_t, c_t, change_pct, high_20_prev, stage_info):
                continue

            above_high20 = bool(math.isfinite(high_20_prev) and high_20_prev > 0 and c_t >= high_20_prev * 0.995)
            amount_yi = amt_today / 1e8
            score = _compute_structure_score(vol_metrics["surge_ratio"], amount_yi, stage_info, above_high20)
            defense_price = round(stage_info["defense_hfq"] * raw_scale, 2)
            vol_bars_10d = _build_vol_bars_10d(
                seq_dates,
                o_seq,
                c_seq,
                v_seq,
                t_idx,
                vol_metrics["base_vol"],
                rec_days,
                today_vol_eff,
                change_pct >= 0,
            )

            stage_counts["ALL"] += 1
            stage_counts[stage_info["stage"]] = stage_counts.get(stage_info["stage"], 0) + 1

            all_matched_items.append({
                "code": code,
                "name": name,
                "industry": industry,
                "date": str(seq_dates[t_idx])[:10],
                "price": round(raw_price, 2),
                "change_pct": round(change_pct, 2),
                "amount_yi": round(amount_yi, 2),
                "turnover": turnover,
                "surge_ratio": round(vol_metrics["surge_ratio"], 2),
                "median_ratio": round(vol_metrics["median_ratio"], 2),
                "recent_vol_shou": round(vol_metrics["recent_vol"] / 100.0, 0),
                "base_vol_shou": round(vol_metrics["base_vol"] / 100.0, 0),
                "is_projected": is_projected,
                "is_limit_up": is_limit_up,
                "stage": stage_info["stage"],
                "stage_label": stage_info["stage_label"],
                "stage_tone": stage_info["stage_tone"],
                "stage_reason": stage_info["stage_reason"],
                "behavior_tag": stage_info["behavior_tag"],
                "streak_days": stage_info["streak_days"],
                "heavy_days_10d": stage_info["heavy_days_10d"],
                "ret_since_start": stage_info["ret_since_start"],
                "pos_60_pct": stage_info["pos_60_pct"],
                "bias_ma20": stage_info["bias_ma20"],
                "close_pos_pct": stage_info["close_pos_pct"],
                "above_ma20": stage_info["above_ma20"],
                "above_bbi": stage_info["above_bbi"],
                "defense_price": defense_price,
                "score": score,
                "vol_bars_10d": vol_bars_10d,
            })

        filtered = (
            all_matched_items
            if stg_filter == "ALL"
            else [x for x in all_matched_items if x["stage"] == stg_filter]
        )

        sort_map = {
            "surge_ratio": lambda x: (x["surge_ratio"], x["score"]),
            "score": lambda x: (x["score"], x["surge_ratio"]),
            "amount_yi": lambda x: (x["amount_yi"], x["surge_ratio"]),
            "change_pct": lambda x: (x["change_pct"], x["surge_ratio"]),
            "streak_days": lambda x: (x["streak_days"], x["surge_ratio"]),
        }
        filtered.sort(key=sort_map[sort_key], reverse=True)

        out_payload = {
            "available": True,
            "asof_date": asof_date,
            "is_replay": is_replay,
            "is_projected": is_projected,
            "intraday_progress": prog_info["progress"],
            "elapsed_minutes": prog_info["elapsed_minutes"],
            "early_warning": prog_info["early_warning"],
            "universe_size": len(codes),
            "panel_source": bundle.get("panel_source"),
            "params": params,
            "stage_counts": stage_counts,
            "total_matched": len(filtered),
            "items": filtered[:lim],
            "disclaimer": "异常放量突击选股基于客观量价规则与位置分位筛选，0~100结构分非未来涨跌概率，请结合防守位严控回撤。",
        }
        if scan_cache_key is not None:
            with self._scan_cache_lock:
                self._scan_cache[scan_cache_key] = out_payload
                self._scan_cache.move_to_end(scan_cache_key)
                while len(self._scan_cache) > 24:
                    self._scan_cache.popitem(last=False)
        return out_payload

    def warm_default(self) -> None:
        """启动后台预热默认参数扫描与回测缓存，确保首次切换至放量选股 Tab 秒开。"""
        try:
            self.scan()
        except Exception as exc:
            logger.warning("VolumeSurgeEngine warm scan failed: %s", exc)
        try:
            self.run_backtest()
        except Exception as exc:
            logger.warning("VolumeSurgeEngine warm backtest failed: %s", exc)

    def run_backtest(
        self,
        multiplier: float = 2.0,
        recent_days: int = 1,
        baseline: str = "ma5",
        mode: str = "bullish_surge",
        min_amount_yi: float = 3.0,
        exclude_limit_up: bool = True,
        lookback_days: int = 250,
    ) -> Dict[str, Any]:
        """
        基于 factor_panel.npz 的参数化 Point-in-Time 历史统计体检：
        - 信号日 t 收盘确认 -> t+1 开盘买入 (剔除 t+1 开盘一字涨停无法买入样本)
        - 扣除 0.25% 双边成本，统计 T+1 / T+3 / T+5 / T+10 收益中位数、均值、正收益占比与 T+5 最大回撤中位数
        - 额外按「起涨点 / 中期 / 后期」三阶段拆解对照
        """
        mult = max(1.1, min(20.0, float(multiplier)))
        rec_days = int(recent_days) if int(recent_days) in RECENT_DAYS_OPTIONS else 1
        base = baseline if baseline in BASELINE_OPTIONS else "ma5"
        md = mode if mode in MODE_OPTIONS else "bullish_surge"
        min_amt_yi = max(0.0, float(min_amount_yi))
        excl_lu = bool(exclude_limit_up)

        bundle = _load_panel_matrix_cached(self.panel_path)
        if not bundle or not bundle.get("dates") or not bundle.get("codes"):
            return {"status": "insufficient_data", "message": "本地历史面板不可用，无法执行点时间体检"}

        cache_key = (bundle["sig"], round(mult, 2), rec_days, base, md, round(min_amt_yi, 2), excl_lu, int(lookback_days))
        with self._bt_lock:
            if cache_key in self._bt_cache:
                self._bt_cache.move_to_end(cache_key)
                return self._bt_cache[cache_key]

        dates: List[str] = list(bundle["dates"])
        codes: List[str] = list(bundle["codes"])
        O = bundle["O"]
        H = bundle["H"]
        L = bundle["L"]
        C = bundle["C"]
        V = bundle["V"]
        A = bundle["A"]

        total_t = len(dates)
        t_end = total_t - 11  # 需要 t+11 验证 T+10
        t_start = max(65, total_t - max(60, int(lookback_days)))
        if t_end <= t_start:
            return {"status": "insufficient_data", "message": "面板有效历史长度不足，无法进行 T+10 回测检验"}

        # 向量化初筛矩阵以实现 <150ms 全市场百日遍历
        v_pos = np.where(np.isfinite(V) & (V > 0), V, np.nan)
        v_df = pd.DataFrame(v_pos)
        recent_df = v_df.rolling(rec_days, min_periods=max(1, math.ceil(0.6 * rec_days))).mean()
        if base == "prev_1d":
            base_df = v_df.shift(rec_days)
        elif base == "max20":
            base_df = v_df.shift(rec_days).rolling(20, min_periods=10).max()
        else:
            win_map = {"ma5": 5, "ma10": 10, "ma20": 20, "ma60": 60}
            wn = win_map.get(base, 5)
            base_df = v_df.shift(rec_days).rolling(wn, min_periods=max(1, math.ceil(0.6 * wn))).mean()

        surge_mat = (recent_df / base_df).to_numpy()
        c_df = pd.DataFrame(C)
        ma20_mat = c_df.rolling(20, min_periods=15).mean().to_numpy()
        bbi_mat = (
            c_df.rolling(3, min_periods=3).mean()
            + c_df.rolling(6, min_periods=6).mean()
            + c_df.rolling(12, min_periods=12).mean()
            + c_df.rolling(24, min_periods=24).mean()
        ).to_numpy() / 4.0
        h20_prev_mat = c_df.rolling(20, min_periods=10).max().shift(1).to_numpy()

        min_amt_yuan = min_amt_yi * 1e8
        cand_mask = (
            np.isfinite(surge_mat[t_start:t_end])
            & (surge_mat[t_start:t_end] >= mult)
            & np.isfinite(A[t_start:t_end])
            & (A[t_start:t_end] >= min_amt_yuan)
        )
        rel_ts, rel_js = np.where(cand_mask)

        records: List[Dict[str, Any]] = []
        board_params = [_board_limit_params(c) for c in codes]

        for rt, j in zip(rel_ts, rel_js):
            t = int(t_start + rt)
            o_t = float(O[t, j])
            h_t = float(H[t, j])
            l_t = float(L[t, j])
            c_t = float(C[t, j])
            c_prev = float(C[t - 1, j])
            v_t = float(V[t, j])
            if not (
                math.isfinite(o_t) and math.isfinite(h_t) and math.isfinite(l_t)
                and math.isfinite(c_t) and math.isfinite(c_prev) and math.isfinite(v_t)
                and o_t > 0 and c_t > 0 and c_prev > 0 and v_t > 0
            ):
                continue

            chg_pct = (c_t / c_prev - 1.0) * 100.0
            _, limit_up_pct, one_word_up_mult, _ = board_params[j]
            if excl_lu and chg_pct >= limit_up_pct - 0.15 and abs(c_t - h_t) <= c_t * 0.002:
                continue

            # 验证 t+1 可买入 (非停牌且非一字涨停封死开盘)
            o_next = float(O[t + 1, j])
            h_next = float(H[t + 1, j])
            l_next = float(L[t + 1, j])
            v_next = float(V[t + 1, j])
            if not (math.isfinite(o_next) and math.isfinite(v_next) and o_next > 0 and v_next > 0):
                continue
            if o_next >= c_t * one_word_up_mult and abs(h_next - l_next) <= o_next * 0.002:
                continue

            vol_m = compute_volume_ratio_metrics(V[:, j], t, recent_days=rec_days, baseline=base)
            if not vol_m or vol_m["surge_ratio"] < mult:
                continue

            stage_info = classify_surge_stage(
                code=codes[j],
                o_seq=O[:, j],
                h_seq=H[:, j],
                l_seq=L[:, j],
                c_seq=C[:, j],
                v_seq=V[:, j],
                t=t,
                multiplier=mult,
                recent_days=rec_days,
                surge_ratio=vol_m["surge_ratio"],
                today_vol_eff=v_t,
                change_pct=chg_pct,
                ma20_t=float(ma20_mat[t, j]),
                bbi_t=float(bbi_mat[t, j]),
            )
            if not _match_pattern_mode(md, o_t, c_t, chg_pct, float(h20_prev_mat[t, j]), stage_info):
                continue

            rets: Dict[int, float] = {}
            valid_all_h = True
            for hz in (1, 3, 5, 10):
                # 对齐 factor_engine 口径: t+1 开盘买入, 持有 hz 个交易日至 t+1+hz 开盘卖出
                o_exit = float(O[t + 1 + hz, j]) if t + 1 + hz < total_t else math.nan
                if not (math.isfinite(o_exit) and o_exit > 0):
                    valid_all_h = False
                    break
                rets[hz] = (o_exit / o_next - 1.0 - ROUND_TRIP_COST) * 100.0
            if not valid_all_h:
                continue

            lows_5 = L[t + 1 : t + 6, j]
            lows_5_v = lows_5[np.isfinite(lows_5) & (lows_5 > 0)]
            max_dd_5 = ((float(np.min(lows_5_v)) / o_next - 1.0) * 100.0) if len(lows_5_v) else 0.0

            records.append({
                "stage": stage_info["stage"],
                "pos_60_pct": stage_info["pos_60_pct"],
                "r1": rets[1],
                "r3": rets[3],
                "r5": rets[5],
                "r10": rets[10],
                "dd5": max_dd_5,
            })

        def _agg(sub: List[Dict[str, Any]]) -> Dict[str, Any]:
            if len(sub) < MIN_BACKTEST_SAMPLES:
                return {"status": "insufficient_data", "sample_count": len(sub)}
            out: Dict[str, Any] = {"status": "sufficient_data", "sample_count": len(sub)}
            for hz in (1, 3, 5, 10):
                arr = np.array([x[f"r{hz}"] for x in sub], dtype=np.float64)
                out[f"t{hz}_median_pct"] = round(float(np.median(arr)), 2)
                out[f"t{hz}_mean_pct"] = round(float(np.mean(arr)), 2)
                out[f"t{hz}_pos_rate_pct"] = round(float(np.mean(arr > 0) * 100.0), 1)
            dds = np.array([x["dd5"] for x in sub], dtype=np.float64)
            out["t5_max_dd_median_pct"] = round(float(np.median(dds)), 2)
            return out

        overall = _agg(records)
        if overall["status"] != "sufficient_data":
            res = {
                "status": "insufficient_data",
                "sample_count": len(records),
                "message": f"当前参数组合历史样本仅 {len(records)} 笔（需 ≥ {MIN_BACKTEST_SAMPLES} 笔），请适当放宽倍数或成交额门槛后重新体检",
                "window": f"{dates[t_start]} ~ {dates[t_end - 1]}",
            }
        else:
            res = {
                "status": "sufficient_data",
                "window": f"{dates[t_start]} ~ {dates[t_end - 1]}",
                "cost_pct": round(ROUND_TRIP_COST * 100.0, 2),
                "overall": overall,
                "by_stage": {
                    "early": _agg([x for x in records if x["stage"] == "early"]),
                    "mid": _agg([x for x in records if x["stage"] == "mid"]),
                    "late": _agg([x for x in records if x["stage"] == "late"]),
                },
                "by_position": {
                    "low_pos": _agg([x for x in records if x["pos_60_pct"] <= 50.0]),
                    "high_pos": _agg([x for x in records if x["pos_60_pct"] > 75.0]),
                },
                "caveats": [
                    "交易执行口径：信号日收盘确认后次日开盘价买入（剔除次日一字涨停买不进样本），已扣 0.25% 双边佣金与滑点",
                    "样本池为当前活跃 800 股历史面板，不含已退市股，存在一定幸存者与流动性偏差",
                    "历史统计分布仅用于对比不同阶段与位置的风险收益特征，不构成未来收益承诺",
                ],
            }

        with self._bt_lock:
            self._bt_cache[cache_key] = res
            while len(self._bt_cache) > MAX_BT_CACHE_SIZE:
                self._bt_cache.popitem(last=False)
        return res
