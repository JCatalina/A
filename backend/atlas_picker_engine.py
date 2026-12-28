"""
共振攻击图谱选股引擎 — 大盘转折共振 × 主攻板块 × 中大盘核心中军 1-1/2-2 图谱 × 五维技术指标 (v4.3.0)

核心定位:
1. 第一层 · 指数共振: 识别四大指数经历回调后的反弹第 1 天(破冰先手) / 第 2 天(双阳确认),
   实时模式联动六指数小周期共振阶段; 历史模式按 target_date 严格点时间截断。
2. 第二层 · 板块共振: 对接盘中主攻题材/行业 Top 6~8, 锚定大资金当前主打进攻方向。
3. 第三层 · 中大盘辨识度漏斗: 默认流通市值 >= 100 亿 + 成交额 >= 8 亿(底层预过滤 50 亿 / 3 亿支持秒切),
   叠加分时先手启动时间差(领涨先手/同步共振), 剔除 ST 与冷门小微盘。
4. 第四层 · 攻击图谱 × 五维指标:
   - 精确量化 1-1(破冰首阳)、2-2(双阳接力)、REVERSAL(强阳反包)、BREAKOUT(平台突破);
   - 联合 BBI / SKDJ / DMI / OBV / MFI / MACD 过滤假阳骗线;
   - 输出分歧低吸观察区间与结构防守线, 便于等分歧确认承接时跟进。
5. 统计诚实性: 全部评分为 0~100 客观结构分(非未来涨跌概率), 附带基于 factor_panel.npz 的
   点时间(Point-in-Time)历史统计对照表; 样本不足 < 5 时诚实返回 insufficient_data。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from core.cn_calendar import is_cn_trading_day, latest_completed_cn_trade_date, now_cn


def _missing_cn_trading_days(start_date: str, end_date: str) -> int:
    """统计严格位于 (start_date, end_date) 之间的 A 股缺失交易日数（不含首尾两天）。"""
    try:
        d0 = datetime.strptime(str(start_date)[:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(str(end_date)[:10], "%Y-%m-%d").date()
    except Exception:
        return 999
    if d1 <= d0:
        return 0
    cur = d0 + timedelta(days=1)
    missed = 0
    while cur < d1:
        if is_cn_trading_day(cur):
            missed += 1
        cur += timedelta(days=1)
    return missed


def _effective_live_trade_date(now_dt: Optional[datetime] = None) -> str:
    """返回实时图谱对应的有效交易日：交易日返回当日，周末/节假日返回最近已完成收盘交易日。"""
    cur = now_dt or now_cn()
    if is_cn_trading_day(cur.date()):
        return cur.strftime("%Y-%m-%d")
    return str(latest_completed_cn_trade_date(cur))
from core.http_client import CircuitOpenError, request_priority, throttled_request
from core.market_rules import is_limit_up_pct
from core.realtime_hub import realtime_hub
from indicator_engine import IndicatorEngine
from rebound_picks_engine import (
    _full_symbol,
    _norm_code,
    _parse_board_row,
    detect_index_resonance_time,
    detect_stock_launch_time,
)

logger = logging.getLogger(__name__)

DEFAULT_PANEL_PATH = os.path.join(os.path.dirname(__file__), "cache", "factor_panel.npz")
CACHE_SEED_PANEL_PATH = os.path.join(os.path.dirname(__file__), "cache", "atlas_seed_120d.npz")
SEED_PANEL_PATH = os.path.join(os.path.dirname(__file__), "eval_reports", "atlas_seed_120d.npz")
BACKTEST_REPORT_PATH = os.path.join(os.path.dirname(__file__), "eval_reports", "atlas_backtest_latest.json")
HISTORY_SNAPSHOT_DIR = os.path.join(os.path.dirname(__file__), "cache", "atlas_history")
HISTORY_SNAPSHOT_SCHEMA = "v4.6.0"
LIVE_SNAPSHOT_PATH = os.path.join(os.path.dirname(__file__), "cache", "atlas_live_snapshot.json")
LIVE_SNAPSHOT_MAX_AGE_SEC = 7 * 86400
DEFAULT_MIN_FLOAT_YI = 50.0
DEFAULT_MIN_AMOUNT_YI = 5.0
PREFILTER_MIN_FLOAT_YI = 50.0
PREFILTER_MIN_AMOUNT_YI = 3.0
MAX_DEEP_FETCH_STOCKS = 40
ROUND_TRIP_COST = 0.0025
MIN_BACKTEST_SAMPLES = 5

PATTERN_ORDER = ("2-2", "1-1", "REVERSAL", "BREAKOUT", "ACCUM")
PATTERN_META = {
    "2-2": ("🚀 2-2 双阳接力", "连续2个交易日实体阳线递进且重心抬升，机构中军换手确认信号"),
    "1-1": ("🔥 1-1 破冰首阳", "回调蓄势后在反弹初期率先拉出饱满放量中大阳线，确立先锋辨识度"),
    "REVERSAL": ("⚔️ 强阳反包", "昨日阴线洗盘后今日放量实体阳线直接反包前阴，主力反手强攻"),
    "BREAKOUT": ("📈 平台首阳突破", "近15日箱体收敛整理后放量中大阳突破近20日收盘高点"),
    "ACCUM": ("🧲 聪明资金潜伏", "深跌缩量后出现放量建仓阳线与阳肥阴瘦结构，回踩洗盘不破底且站稳BBI生命线，资金流领先抬升"),
}

_PANEL_CACHE_LOCK = threading.Lock()
_BACKTEST_CACHE: Dict[str, Any] = {"key": None, "data": None}
_LOADED_PANEL_CACHE: Dict[str, Any] = {"key": None, "data": None}
_NAME_CACHE_LOCK = threading.Lock()
_NAME_CACHE: Dict[str, str] = {}


def _board_limit_params(code: str) -> Tuple[bool, float, float, float]:
    """按股票代码前缀返回 (是否大涨跌幅板, 涨停跳过阈值%, 一字涨停倍率, 一字跌停倍率)"""
    c = _norm_code(code)
    if c.startswith(("8", "4", "92")):
        return True, 29.0, 1.29, 0.71
    if c.startswith(("30", "68")):
        return True, 19.2, 1.192, 0.808
    return False, 9.6, 1.095, 0.905


def _resolve_panel_path(panel_path: str) -> Optional[str]:
    """优先使用完整本地面板; 缺失且为默认路径时依次回退到 cache/ 运行时种子包与随仓冷启动种子包"""
    if panel_path and os.path.exists(panel_path):
        return panel_path
    if not panel_path or os.path.normpath(panel_path) == os.path.normpath(DEFAULT_PANEL_PATH):
        if os.path.exists(CACHE_SEED_PANEL_PATH):
            return CACHE_SEED_PANEL_PATH
        if os.path.exists(SEED_PANEL_PATH):
            return SEED_PANEL_PATH
    return None


def _load_panel_matrix_cached(panel_path: str) -> Optional[Dict[str, Any]]:
    """
    将因子面板矩阵及预计算指标矩阵按 (resolved_path, mtime) 常驻内存:
    避免切换历史日期时重复解压 .npz 与重复计算均线/量比矩阵。
    """
    resolved = _resolve_panel_path(panel_path)
    if not resolved:
        return None
    try:
        mtime = os.path.getmtime(resolved)
    except OSError:
        return None
    key = (resolved, mtime)
    with _PANEL_CACHE_LOCK:
        if _LOADED_PANEL_CACHE["key"] == key and _LOADED_PANEL_CACHE["data"] is not None:
            return _LOADED_PANEL_CACHE["data"]

    try:
        with np.load(resolved, allow_pickle=True) as z:
            if "open" not in z.files:
                return None
            dates = [str(x)[:10] for x in z["dates"]]
            codes = [_norm_code(c) for c in z["codes"]]
            O = np.asarray(z["open"], dtype=np.float64)
            H = np.asarray(z["high"], dtype=np.float64)
            L = np.asarray(z["low"], dtype=np.float64)
            C = np.asarray(z["close"], dtype=np.float64)
            V = np.asarray(z["volume"], dtype=np.float64)
            A = np.asarray(z["amount"], dtype=np.float64)
            RC = np.asarray(z["raw_close"], dtype=np.float64) if "raw_close" in z.files else None
    except Exception as e:
        logger.warning(f"load cached panel matrix failed: {e}")
        return None

    c_df = pd.DataFrame(C)
    c_ff = c_df.ffill(limit=5)
    v_df = pd.DataFrame(V)
    ma5 = c_ff.rolling(5, min_periods=5).mean().to_numpy()
    bbi = (
        c_ff.rolling(3, min_periods=3).mean()
        + c_ff.rolling(6, min_periods=6).mean()
        + c_ff.rolling(12, min_periods=12).mean()
        + c_ff.rolling(24, min_periods=24).mean()
    ).to_numpy() / 4.0
    vol_ma5_prev = v_df.rolling(5, min_periods=5).mean().shift(1).to_numpy()
    vol_ma5_prev2 = v_df.rolling(5, min_periods=5).mean().shift(2).to_numpy()
    high_20_prev = c_ff.rolling(20, min_periods=15).max().shift(1).to_numpy()
    high40_prev = c_ff.rolling(40, min_periods=20).max().shift(1).to_numpy()
    low15 = c_ff.rolling(15, min_periods=10).min().to_numpy()

    bundle = {
        "sig": f"{os.path.basename(resolved)}:{mtime:.3f}",
        "resolved_path": resolved,
        "panel_source": "seed_120d" if os.path.normpath(resolved) in (os.path.normpath(SEED_PANEL_PATH), os.path.normpath(CACHE_SEED_PANEL_PATH)) else "full",
        "panel_asof_date": dates[-1] if dates else None,
        "dates": dates,
        "codes": codes,
        "code_to_idx": {c: idx for idx, c in enumerate(codes) if c},
        "O": O, "H": H, "L": L, "C": C, "V": V, "A": A, "RC": RC,
        "ma5": ma5, "bbi": bbi,
        "vol_ma5_prev": vol_ma5_prev, "vol_ma5_prev2": vol_ma5_prev2,
        "high_20_prev": high_20_prev,
        "high40_prev": high40_prev,
        "low15": low15,
    }
    with _PANEL_CACHE_LOCK:
        _LOADED_PANEL_CACHE["key"] = key
        _LOADED_PANEL_CACHE["data"] = bundle
    return bundle


def _quick_attack_prefilter(bundle: Dict[str, Any], t: int, j: int) -> bool:
    """
    基于常驻预计算矩阵对第 t 天第 j 只股做微秒级预初筛 (宽松覆盖 4 种起爆图谱 + ACCUM 潜伏图谱 + T字/涨停豁免):
    仅过滤明显不满足形态门槛的弱势股, 确保与 detect_attack_patterns 零漏检。
    """
    if t < 25:
        return False
    C = bundle["C"]
    O = bundle["O"]
    H = bundle["H"]
    L = bundle["L"]
    V = bundle["V"]
    c_t, o_t, h_t, l_t = float(C[t, j]), float(O[t, j]), float(H[t, j]), float(L[t, j])
    c_y, o_y = float(C[t - 1, j]), float(O[t - 1, j])
    c_2 = float(C[t - 2, j])
    if not (
        math.isfinite(c_t) and math.isfinite(o_t) and math.isfinite(h_t) and math.isfinite(l_t)
        and math.isfinite(c_y) and math.isfinite(o_y) and math.isfinite(c_2)
        and c_t > 0 and c_y > 0 and c_2 > 0
    ):
        return False

    pct_t = (c_t / c_y - 1.0) * 100.0

    # 分支 1: 4 种起爆图谱初筛
    rng_t = h_t - l_t
    if pct_t >= 1.8 and c_t >= o_t * 0.995:
        if pct_t >= 8.5:
            return True
        if rng_t > 0 and (c_t - o_t) / rng_t >= 0.30:
            v_t = float(V[t, j])
            v_y = float(V[t - 1, j])
            vm5 = float(bundle["vol_ma5_prev"][t, j])
            vm5_2 = float(bundle["vol_ma5_prev2"][t, j])
            vr1 = (v_t / vm5) if (math.isfinite(vm5) and vm5 > 0 and math.isfinite(v_t)) else 1.5
            vr2 = (((v_t + v_y) * 0.5) / vm5_2) if (math.isfinite(vm5_2) and vm5_2 > 0 and math.isfinite(v_t) and math.isfinite(v_y)) else 1.5
            if max(vr1, vr2) >= 0.95:
                return True

    # 分支 2: ACCUM 深跌吸筹潜伏宽松放行 (若任一滚动窗口因停牌产生 NaN 则保守放行交由精判，确保零漏检)
    bbi_t = float(bundle["bbi"][t, j]) if "bbi" in bundle else math.nan
    h40 = float(bundle["high40_prev"][t, j]) if "high40_prev" in bundle else math.nan
    l15 = float(bundle["low15"][t, j]) if "low15" in bundle else math.nan
    low_shd = (min(o_t, c_t) - l_t) / c_t
    accum_bar_ok = (-1.5 <= pct_t <= 10.5) and (pct_t >= 0.5 or c_t > o_t or low_shd >= 0.015)
    if accum_bar_ok:
        if not (math.isfinite(bbi_t) and math.isfinite(h40) and math.isfinite(l15) and bbi_t > 0 and h40 > 0 and l15 > 0):
            return True
        if c_t >= bbi_t * 0.99 and (1.0 - l15 / h40) >= 0.16 and (1.0 - c_t / h40) >= 0.05:
            return True

    return False


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(x: Any, n: int = 2) -> Optional[float]:
    v = _f(x)
    return None if v is None else round(float(v), n)


# ---------------------------------------------------------------------------
# 1. 第一层: 大盘转折与反弹窗口诊断
# ---------------------------------------------------------------------------
def detect_market_rebound_window(
    index_engine: Any = None,
    resonance_engine: Any = None,
    target_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    识别四大指数经历回调后的反弹窗口阶段 (严格因果, 支持 target_date 历史截断):
    - rebound_day1: 回调反弹第1天 (昨日收跌/平且前期有回撤, 今日转强阳反攻)
    - rebound_day2: 回调反弹第2天 (昨日已止跌收阳, 今日延续攻势 — 2-2 双阳确认核心窗口)
    - trend_attack: 震荡偏强/轮动延续
    - pullback_watch: 下行寻底期, 观察抗跌风向标的为主
    """
    cutoff = str(target_date).strip()[:10] if target_date else None
    idx_specs = (
        ("sh000001", "上证指数"),
        ("sz399001", "深证成指"),
        ("sz399006", "创业板指"),
        ("sh000688", "科创50"),
    )
    summaries: List[Dict[str, Any]] = []
    up_today = 0
    up_yesterday = 0
    down_yesterday = 0
    retrace_count = 0
    above_bbi_cnt = 0

    for sym, name in idx_specs:
        df = pd.DataFrame()
        if index_engine is not None:
            try:
                df = index_engine.fetch_index_kline(sym, scale="240", count=40, asof_date=cutoff)
            except Exception as e:
                logger.warning(f"atlas index fetch failed {sym}: {e}")
        if df is None or df.empty or len(df) < 10:
            summaries.append({"symbol": sym, "name": name, "close": None, "today_pct": None, "prev_pct": None, "drawdown_15d_pct": None})
            continue
        c = pd.to_numeric(df["close"], errors="coerce")
        h = pd.to_numeric(df["high"], errors="coerce")
        l = pd.to_numeric(df["low"], errors="coerce")
        last_c = _f(c.iloc[-1])
        prev_c = _f(c.iloc[-2])
        prev2_c = _f(c.iloc[-3]) if len(c) >= 3 else None
        today_pct = round(float((last_c / prev_c - 1.0) * 100.0), 2) if last_c and prev_c else None
        prev_pct = round(float((prev_c / prev2_c - 1.0) * 100.0), 2) if prev_c and prev2_c else None

        win_h = _f(h.iloc[-16:-1].max()) if len(h) >= 16 else _f(h.iloc[:-1].max())
        win_l = _f(l.iloc[-6:-1].min()) if len(l) >= 6 else _f(l.iloc[:-1].min())
        dd_15d = round(float((win_l / win_h - 1.0) * 100.0), 2) if win_h and win_l and win_h > 0 else 0.0

        bbi_s = (c.rolling(3).mean() + c.rolling(6).mean() + c.rolling(12).mean() + c.rolling(24).mean()) / 4.0
        bbi_val = _f(bbi_s.iloc[-1])
        above_bbi = bool(last_c is not None and bbi_val is not None and last_c >= bbi_val)

        if today_pct is not None and today_pct >= 0.25:
            up_today += 1
        if prev_pct is not None:
            if prev_pct >= 0.25:
                up_yesterday += 1
            elif prev_pct <= -0.1:
                down_yesterday += 1
        if dd_15d <= -2.5:
            retrace_count += 1
        if above_bbi:
            above_bbi_cnt += 1

        summaries.append({
            "symbol": sym,
            "name": name,
            "date": str(df["date"].iloc[-1])[:10],
            "close": _r(last_c, 2),
            "today_pct": today_pct,
            "prev_pct": prev_pct,
            "drawdown_15d_pct": dd_15d,
            "above_bbi": above_bbi,
        })

    if retrace_count >= 2 and up_today >= 2 and down_yesterday >= 2:
        win_code = "rebound_day1"
        win_label = "🟢 回调反弹第 1 天 · 破冰先手窗"
        win_desc = "四大指数前期均有明显回撤，今日多指数止跌转强，重点捕捉 1-1 破冰首阳先手中军。"
        pos_hint = "25% ~ 40%（精选先锋，分歧低吸）"
    elif retrace_count >= 2 and up_yesterday >= 2 and up_today >= 2:
        win_code = "rebound_day2"
        win_label = "🟢 回调反弹第 2 天 · 双阳确认窗"
        win_desc = "连续两日形成板块承接与指数共振，重点锁定 2-2 双阳接力中军，等盘中回踩分歧跟进。"
        pos_hint = "35% ~ 60%（确认主线，去弱留强）"
    elif up_today >= 2 and above_bbi_cnt >= 2:
        win_code = "trend_attack"
        win_label = "🟡 震荡偏强 · 趋势中军轮动窗"
        win_desc = "多指数运行在 BBI 多空线上方，适合依托强阳反包与平台突破追踪主升资金。"
        pos_hint = "40% ~ 65%（顺势持有核心中军）"
    else:
        win_code = "pullback_watch"
        win_label = "🔴 指数整固/寻底 · 观察抗跌风向"
        win_desc = "大盘尚未形成全面共振反攻，此阶段筛选逆势抗跌、率先收 1-1 阳线的方向作为下一波先手观察池。"
        pos_hint = "10% ~ 25%（轻仓试错，等分歧低吸）"

    res_phase = "history_daily" if cutoff else "none"
    res_label = "历史日线回放（无盘中分时共振）" if cutoff else "待同步"
    if not cutoff and resonance_engine is not None:
        try:
            rd = resonance_engine.build() or {}
            rd_sum = rd.get("summary") if isinstance(rd.get("summary"), dict) else {}
            res_phase = rd_sum.get("phase") or rd.get("phase") or "none"
            res_label = rd_sum.get("phase_label") or rd.get("phase_label") or res_label
        except Exception as e:
            logger.warning(f"atlas resonance lookup failed: {e}")

    return {
        "window_code": win_code,
        "window_label": win_label,
        "window_desc": win_desc,
        "position_hint": pos_hint,
        "resonance_phase": res_phase,
        "resonance_label": res_label,
        "retrace_count": int(retrace_count),
        "up_today": int(up_today),
        "up_yesterday": int(up_yesterday),
        "indices": summaries,
    }


# ---------------------------------------------------------------------------
# 2. 第四层核心纯函数: 1-1 / 2-2 / 强反包 / 平台突破 图谱识别 + 五维指标共振
# ---------------------------------------------------------------------------
def _ensure_indicator_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty or len(df) < 25:
        return pd.DataFrame()
    if {"bbi", "skdj_k", "dmi_pdi", "obv", "mfi", "macd_dif", "ma_5"}.issubset(df.columns):
        return df
    res = IndicatorEngine.calculate_all_indicators(df)
    return res.get("df") if isinstance(res, dict) and isinstance(res.get("df"), pd.DataFrame) else pd.DataFrame()


def evaluate_attack_patterns_at(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
    i: int,
    code: str = "",
    *,
    ma5_t: Optional[float] = None,
    ma20_t: Optional[float] = None,
    bbi_t: Optional[float] = None,
    bbi_y: Optional[float] = None,
    mfi_t: Optional[float] = None,
    mfi_5: Optional[float] = None,
    obv_t: Optional[float] = None,
    obv_ma10: Optional[float] = None,
    obv_5: Optional[float] = None,
    mh0: Optional[float] = None,
    mh1: Optional[float] = None,
    mh2: Optional[float] = None,
) -> Dict[str, Any]:
    """
    严格因果共享图谱判定纯函数 (供实盘 detect_attack_patterns 与点时间回测 compute_atlas_pit_backtest 100% 共用):
    识别第 i 根日 K 的 2-2 / 1-1 / REVERSAL / BREAKOUT / ACCUM 五大图谱命中集合。
    """
    if i < 2 or any(
        not math.isfinite(float(x)) or float(x) <= 0
        for x in (o[i], h[i], l[i], c[i], c[i - 1], c[i - 2], o[i - 1], h[i - 1], l[i - 1])
    ):
        return {"matched_patterns": [], "primary_pattern": None}

    norm = _norm_code(code)
    is_20cm, _, _, _ = _board_limit_params(norm)
    is_30cm = norm.startswith(("8", "4", "92"))
    rng_t = float(max(h[i] - l[i], 1e-6))
    rng_y = float(max(h[i - 1] - l[i - 1], 1e-6))

    pct_t = float((c[i] / c[i - 1] - 1.0) * 100.0)
    pct_y = float((c[i - 1] / c[i - 2] - 1.0) * 100.0)
    ret2_pct = float((c[i] / c[i - 2] - 1.0) * 100.0)
    ref5_idx = max(0, i - 6)
    ret5_prev = float((c[i - 1] / c[ref5_idx] - 1.0) * 100.0) if c[ref5_idx] > 0 else 0.0

    body_t = float((c[i] - o[i]) / rng_t)
    body_y = float((c[i - 1] - o[i - 1]) / rng_y)
    upper_t = float((h[i] - max(o[i], c[i])) / rng_t)

    v_prev5 = float(np.nanmean(v[max(0, i - 5):i])) if i >= 1 else 0.0
    vol_ratio_t = float(v[i] / v_prev5) if (math.isfinite(float(v[i])) and v_prev5 > 0) else 1.0
    v_prev5_2d = float(np.nanmean(v[max(0, i - 6):i - 1])) if i >= 2 else v_prev5
    vol_ratio_2d = float(np.nanmean(v[i - 1:i + 1]) / v_prev5_2d) if v_prev5_2d > 0 else 1.0

    above_ma5 = ma5_t is None or float(c[i]) >= ma5_t * 0.995
    above_bbi = bbi_t is None or float(c[i]) >= bbi_t * 0.995
    cross_bbi = bbi_t is not None and bbi_y is not None and float(c[i]) >= bbi_t and float(c[i - 1]) <= bbi_y * 1.005

    matched: List[str] = []

    limit_thr = 29.0 if is_30cm else (19.2 if is_20cm else 9.5)
    upper_y = float((h[i - 1] - max(o[i - 1], c[i - 1])) / rng_y)
    low_shd_y = float((min(o[i - 1], c[i - 1]) - l[i - 1]) / max(c[i - 1], 1e-6))
    is_strong_seal_t = bool(pct_t >= limit_thr and c[i] >= o[i] and upper_t <= 0.05)
    is_strong_seal_y = bool(pct_y >= limit_thr and c[i - 1] >= o[i - 1] and upper_y <= 0.05)
    is_hammer_bull_y = bool(c[i - 1] > o[i - 1] and pct_y >= 2.0 and body_y >= 0.28 and low_shd_y >= 0.02)

    max_ret2 = 52.0 if is_30cm else (38.0 if is_20cm else 24.0)
    if (
        ((c[i - 1] > o[i - 1] and pct_y >= 1.5 and body_y >= 0.45) or is_strong_seal_y or (is_hammer_bull_y and (pct_t >= 5.0 or is_strong_seal_t)))
        and ((c[i] > o[i] and pct_t >= 2.0 and body_t >= 0.50 and upper_t <= 0.35) or is_strong_seal_t)
        and l[i] >= l[i - 1] * 0.995 and c[i] >= h[i - 1] * 0.995
        and 4.5 <= ret2_pct <= max_ret2
        and (vol_ratio_2d >= 1.15 or vol_ratio_t >= 1.25)
        and above_ma5
    ):
        matched.append("2-2")

    min_p1 = 4.5 if is_30cm else (4.0 if is_20cm else 3.0)
    min_vr1 = 0.70 if is_strong_seal_t else 1.25
    if (
        ret5_prev <= 6.5 and pct_y < 4.5
        and ((c[i] > o[i] and pct_t >= min_p1 and body_t >= 0.55 and upper_t <= 0.35) or is_strong_seal_t)
        and vol_ratio_t >= min_vr1
        and above_ma5
    ):
        matched.append("1-1")

    if (
        (c[i - 1] < o[i - 1] or pct_y <= -0.5)
        and c[i] > o[i] and pct_t >= 3.0 and body_t >= 0.50 and upper_t <= 0.35
        and vol_ratio_t >= 1.25
        and (
            c[i] >= o[i - 1] * 0.998
            or (pct_t >= 5.0 and c[i] >= c[i - 1] * 1.05 and above_bbi)
        )
    ):
        matched.append("REVERSAL")

    if i >= 20:
        win15 = c[max(0, i - 15):i]
        box_amp = float(np.max(win15)) / max(float(np.min(win15)), 1e-6) - 1.0
        high20_prev = float(np.max(c[max(0, i - 20):i]))
        if (
            box_amp <= 0.18
            and c[i] > o[i] and c[i] > high20_prev
            and pct_t >= 2.5 and body_t >= 0.50 and upper_t <= 0.35
            and vol_ratio_t >= 1.35
            and (ma20_t is None or float(c[i]) >= ma20_t)
        ):
            matched.append("BREAKOUT")

    # ACCUM: 深跌吸筹潜伏（近40日深跌 + 5日内放量建仓阳 + 阳肥阴瘦 + 站稳BBI不破底 + 资金流领先三选二）
    accum_meta: Optional[Dict[str, Any]] = None
    win_start = max(0, i - 39)
    hist_slice = c[win_start:i]
    finite_hist = hist_slice[np.isfinite(hist_slice) & (hist_slice > 0)]
    low15_slice = c[max(0, i - 14):i + 1]
    finite_low15 = low15_slice[np.isfinite(low15_slice) & (low15_slice > 0)]
    if len(finite_hist) >= 15 and len(finite_low15) >= 5 and bbi_t is not None and float(c[i]) >= bbi_t * 0.995:
        high40 = float(np.max(finite_hist))
        low15_v = float(np.min(finite_low15))
        dd_band = 1.0 - low15_v / high40
        dd_now = 1.0 - float(c[i]) / high40
        not_far_ma20 = (ma20_t is None) or (float(c[i]) <= ma20_t * 1.12)
        max_accum_pct = 10.5 if is_20cm else 7.5
        low_shd_t = float((min(o[i], c[i]) - l[i]) / max(c[i], 1e-6))
        if (
            dd_band >= 0.18
            and dd_now >= 0.06
            and not_far_ma20
            and -1.5 <= pct_t <= max_accum_pct
            and (pct_t >= 0.5 or c[i] > o[i] or low_shd_t >= 0.018)
        ):
            build_low = None
            up_v5 = 0.0
            dn_v5 = 0.0
            min_build_pct = 4.5 if is_20cm else 3.5
            for k in range(max(1, i - 4), i + 1):
                if not (math.isfinite(c[k]) and math.isfinite(c[k - 1]) and c[k - 1] > 0 and math.isfinite(v[k])):
                    continue
                pct_k = (float(c[k]) / float(c[k - 1]) - 1.0) * 100.0
                if c[k] >= o[k] or pct_k >= 0.5:
                    up_v5 += float(v[k])
                else:
                    dn_v5 += float(v[k])
                vp5_slice = v[max(0, k - 5):k]
                vp5 = float(np.nanmean(vp5_slice)) if len(vp5_slice) > 0 else 0.0
                if c[k] > o[k] and pct_k >= min_build_pct and vp5 > 0 and (float(v[k]) / vp5) >= 1.25:
                    build_low = float(l[k])
            ud_ratio = (up_v5 / dn_v5) if dn_v5 > 0 else (9.9 if up_v5 > 0 else 0.0)
            if build_low is not None and ud_ratio >= 1.35 and float(c[i]) >= build_low * 0.995:
                mfi_ok = bool(mfi_t is not None and mfi_5 is not None and mfi_t > mfi_5 and 35.0 <= mfi_t <= 80.0)
                obv_ok = bool(obv_t is not None and ((obv_ma10 is not None and obv_t > obv_ma10) or (obv_5 is not None and obv_t > obv_5)))
                macd_ok = bool(mh0 is not None and (mh0 > 0 or (mh1 is not None and mh2 is not None and mh0 > mh1 > mh2)))
                if int(mfi_ok) + int(obv_ok) + int(macd_ok) >= 2:
                    matched.append("ACCUM")
                    accum_meta = {
                        "dd_band_pct": round(dd_band * 100.0, 1),
                        "ud_ratio": round(min(ud_ratio, 9.9), 2),
                        "low_shd_pct": round(low_shd_t * 100.0, 1),
                        "build_low": build_low,
                    }

    primary = next((p for p in PATTERN_ORDER if p in matched), None)
    return {
        "matched_patterns": matched,
        "primary_pattern": primary,
        "accum_meta": accum_meta,
        "pct_t": pct_t,
        "pct_y": pct_y,
        "ret2_pct": ret2_pct,
        "ret5_prev": ret5_prev,
        "body_t": body_t,
        "upper_t": upper_t,
        "vol_ratio_t": vol_ratio_t,
        "above_ma5": above_ma5,
        "above_bbi": above_bbi,
        "cross_bbi": cross_bbi,
    }


_RULES_DIGEST = hashlib.sha256(
    (f"{ROUND_TRIP_COST}|{MIN_BACKTEST_SAMPLES}|{PATTERN_ORDER}|" + inspect.getsource(evaluate_attack_patterns_at)).encode("utf-8")
).hexdigest()[:8]
ATLAS_RULES_REV = f"v4.6.0-{_RULES_DIGEST}"
HISTORY_SNAPSHOT_SCHEMA = ATLAS_RULES_REV


def _compute_stock_indicator_arrays(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> Dict[str, np.ndarray]:
    """为单只连续非 NaN 股票序列批量计算与 IndicatorEngine 完全同源的指标数组 (供回测与实盘对齐)"""
    cs = pd.Series(c, dtype=float)
    hs = pd.Series(h, dtype=float)
    ls = pd.Series(l, dtype=float)
    vs = pd.Series(v, dtype=float)

    ma5 = cs.rolling(5).mean().to_numpy(dtype=float)
    ma20 = cs.rolling(20).mean().to_numpy(dtype=float)
    bbi = ((cs.rolling(3).mean() + cs.rolling(6).mean() + cs.rolling(12).mean() + cs.rolling(24).mean()) / 4.0).to_numpy(dtype=float)

    ema12 = cs.ewm(span=12, adjust=False).mean()
    ema26 = cs.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_hist = ((dif - dea) * 2.0).to_numpy(dtype=float)

    obv_s = (np.sign(cs.diff().fillna(0.0)) * vs).cumsum()
    obv = obv_s.to_numpy(dtype=float)
    obv_ma10 = obv_s.rolling(10).mean().to_numpy(dtype=float)

    tp = (hs + ls + cs) / 3.0
    tp_prev = tp.shift(1)
    pos_flow = tp.where(tp > tp_prev, 0.0) * vs
    neg_flow = tp.where(tp < tp_prev, 0.0) * vs
    pos14 = pos_flow.rolling(14).sum()
    neg14 = neg_flow.rolling(14).sum()
    mfi_raw = 100.0 - 100.0 / (1.0 + pos14 / neg14.replace(0.0, np.nan))
    mfi = mfi_raw.fillna(pd.Series(np.where(pos14.to_numpy() > 0, 100.0, 50.0), index=pos14.index)).to_numpy(dtype=float)

    return {
        "ma5": ma5,
        "ma20": ma20,
        "bbi": bbi,
        "mfi": mfi,
        "obv": obv,
        "obv_ma10": obv_ma10,
        "macd_hist": macd_hist,
    }


def detect_attack_patterns(df: pd.DataFrame, code: str = "") -> Dict[str, Any]:
    """
    严格因果识别最后 1~2 根日 K 的攻击图谱 (需传入已含技术指标或>=25根OHLCV的DataFrame):
    - 2-2: 连续2日实体阳线递进且重心抬升
    - 1-1: 回调蓄势后率先拉出饱满放量破冰中大阳
    - REVERSAL: 放量实体阳反包昨日阴线开盘价
    - BREAKOUT: 15日平台收敛后放量突破20日收盘新高
    - ACCUM: 聪明资金深跌建仓潜伏
    """
    ind_df = _ensure_indicator_df(df)
    if ind_df.empty or len(ind_df) < 25:
        return {"matched_patterns": [], "primary_pattern": None, "pattern_score": 0.0}

    o = pd.to_numeric(ind_df["open"], errors="coerce").to_numpy(dtype=float)
    h = pd.to_numeric(ind_df["high"], errors="coerce").to_numpy(dtype=float)
    l = pd.to_numeric(ind_df["low"], errors="coerce").to_numpy(dtype=float)
    c = pd.to_numeric(ind_df["close"], errors="coerce").to_numpy(dtype=float)
    v = pd.to_numeric(ind_df["volume"], errors="coerce").to_numpy(dtype=float)
    i = len(ind_df) - 1

    ma5_t = _f(ind_df["ma_5"].iloc[i])
    ma20_t = _f(ind_df["ma_20"].iloc[i])
    bbi_t = _f(ind_df["bbi"].iloc[i])
    bbi_y = _f(ind_df["bbi"].iloc[i - 1])
    mfi_t = _f(ind_df["mfi"].iloc[i]) if "mfi" in ind_df.columns else None
    mfi_5 = _f(ind_df["mfi"].iloc[max(0, i - 5)]) if "mfi" in ind_df.columns else None

    obv_t = obv_ma10 = obv_5 = None
    if "obv" in ind_df.columns:
        obv_s = pd.to_numeric(ind_df["obv"], errors="coerce")
        obv_t = _f(obv_s.iloc[i])
        obv_ma10 = _f(obv_s.rolling(10).mean().iloc[i])
        obv_5 = _f(obv_s.iloc[max(0, i - 5)])

    mh0 = mh1 = mh2 = None
    if "macd_hist" in ind_df.columns and i >= 2:
        mh0 = _f(ind_df["macd_hist"].iloc[i])
        mh1 = _f(ind_df["macd_hist"].iloc[i - 1])
        mh2 = _f(ind_df["macd_hist"].iloc[i - 2])

    ev = evaluate_attack_patterns_at(
        o, h, l, c, v, i, code=code,
        ma5_t=ma5_t, ma20_t=ma20_t, bbi_t=bbi_t, bbi_y=bbi_y,
        mfi_t=mfi_t, mfi_5=mfi_5, obv_t=obv_t, obv_ma10=obv_ma10, obv_5=obv_5,
        mh0=mh0, mh1=mh1, mh2=mh2,
    )
    matched = ev.get("matched_patterns") or []
    primary = ev.get("primary_pattern")
    if "pct_t" not in ev:
        return {"matched_patterns": [], "primary_pattern": None, "pattern_score": 0.0}

    accum_meta = ev["accum_meta"]
    pct_t = ev["pct_t"]
    pct_y = ev["pct_y"]
    ret2_pct = ev["ret2_pct"]
    ret5_prev = ev["ret5_prev"]
    body_t = ev["body_t"]
    upper_t = ev["upper_t"]
    vol_ratio_t = ev["vol_ratio_t"]
    above_ma5 = ev["above_ma5"]
    above_bbi = ev["above_bbi"]
    cross_bbi = ev["cross_bbi"]

    if primary:
        base_pts = {"2-2": 21.0, "1-1": 20.0, "REVERSAL": 18.0, "BREAKOUT": 18.0, "ACCUM": 18.5}[primary]
        body_bonus = min(4.0, max(0.0, (body_t - 0.5) * 8.0))
        vol_bonus = min(3.5, max(0.0, (vol_ratio_t - 1.2) * 3.0))
        multi_bonus = min(2.5, (len(matched) - 1) * 1.5) + (1.0 if cross_bbi else (0.5 if above_bbi else 0.0))
        p_score = round(min(30.0, base_pts + body_bonus + vol_bonus + multi_bonus), 1)
        highlight_bars = 3 if primary == "ACCUM" else (2 if primary == "2-2" else 1)
        if primary == "2-2":
            reason = f"2-2 双阳接力（昨+{pct_y:.1f}% → 今+{pct_t:.1f}%，2日+{ret2_pct:.1f}%），重心抬升且量比 {vol_ratio_t:.2f}x"
        elif primary == "1-1":
            bbi_note = "站稳 MA5/BBI" if above_bbi else "已站上 MA5"
            reason = f"1-1 破冰首阳（+{pct_t:.1f}%，实体占比{body_t*100:.0f}%，量比 {vol_ratio_t:.2f}x），{bbi_note}"
        elif primary == "REVERSAL":
            reason = f"强阳反包昨日阴线（昨{pct_y:+.1f}% → 今+{pct_t:.1f}%），量比 {vol_ratio_t:.2f}x 反手做多"
        elif primary == "BREAKOUT":
            reason = f"15日收敛箱体后放量突破20日新高（+{pct_t:.1f}%，量比 {vol_ratio_t:.2f}x）"
        else:
            am = accum_meta or {}
            shd_note = f"，长下影{am.get('low_shd_pct', 0):.1f}%承接" if (am.get("low_shd_pct") or 0) >= 1.8 else ""
            reason = f"深跌{am.get('dd_band_pct', 0):.0f}%后放量建仓+阳肥阴瘦（阳/阴量比{am.get('ud_ratio', 1.5):.2f}x）{shd_note}，站稳BBI且资金流领先抬升"
    else:
        mild_bull = bool(c[i] > o[i] and pct_t >= 0.8 and above_ma5 and above_bbi)
        p_score = round(8.0 + min(6.0, max(0.0, pct_t)), 1) if mild_bull else 2.0
        highlight_bars = 0
        reason = f"今日涨 {pct_t:+.1f}%（量比 {vol_ratio_t:.2f}x），暂未构成标准 1-1/2-2 攻击结构"

    attack_mid = float((o[i] + c[i]) / 2.0)
    dip_refs = [float(x) for x in (attack_mid, ma5_t, bbi_t) if x is not None and float(c[i]) * 0.90 <= float(x) <= float(c[i]) * 1.005]
    if dip_refs:
        dip_low = round(float(min(dip_refs)), 2)
        dip_high = round(float(max(dip_refs)), 2)
    else:
        dip_low = round(float(c[i]) * 0.97, 2)
        dip_high = round(float(c[i]) * 0.988, 2)
    if dip_low > dip_high:
        dip_low, dip_high = dip_high, dip_low
    if primary == "ACCUM" and accum_meta and bbi_t is not None:
        raw_def = min(float(accum_meta["build_low"]), float(bbi_t))
        defense_price = round(float(raw_def), 2)
        entry_hint = f"潜伏蓄势观察，回踩 BBI/建仓阳线支撑区 {dip_low:.2f}~{dip_high:.2f} 确认承接，有效跌破结构防守 {defense_price:.2f} 放弃"
    else:
        raw_def = min(float(l[i - 1]), float(bbi_t)) if (primary == "2-2" and bbi_t is not None) else (float(l[i - 1]) if primary == "2-2" else float(l[i]))
        defense_price = round(float(raw_def), 2)
        entry_hint = f"等盘中分歧回踩 {dip_low:.2f}~{dip_high:.2f}（阳线半位/MA5/BBI支撑区）观察承接，跌破结构防守 {defense_price:.2f} 放弃"

    return {
        "matched_patterns": matched,
        "primary_pattern": primary,
        "primary_label": PATTERN_META[primary][0] if primary else "⚪ 普通偏强",
        "pattern_score": round(float(p_score), 1),
        "highlight_bars": int(highlight_bars),
        "pattern_reason": reason,
        "pct_t": round(float(pct_t), 2),
        "pct_prev": round(float(pct_y), 2),
        "ret2_pct": round(float(ret2_pct), 2),
        "ret5_prev_pct": round(float(ret5_prev), 2),
        "body_ratio_t": round(float(body_t), 2),
        "upper_shadow_t": round(float(upper_t), 2),
        "vol_ratio_t": round(float(vol_ratio_t), 2),
        "dip_zone": [float(dip_low), float(dip_high)],
        "defense_price": float(defense_price),
        "entry_hint": entry_hint,
        "close_t": round(float(c[i]), 2),
        "bbi_t": _r(bbi_t, 2),
        "ma5_t": _r(ma5_t, 2),
    }


def evaluate_indicator_confluence(df: pd.DataFrame) -> Dict[str, Any]:
    """
    评估 BBI / SKDJ / DMI / OBV / MFI / MACD 六维技术指标的联合共振状态 (满分 25 分)。
    严格使用 IndicatorEngine 输出的真实列名, 过滤无量假阳与高位严重超买追涨。
    """
    ind_df = _ensure_indicator_df(df)
    if ind_df.empty or len(ind_df) < 20:
        return {"items": [], "hit_count": 0, "warn_count": 0, "indicator_score": 0.0}

    i = len(ind_df) - 1
    c_t = _f(ind_df["close"].iloc[i]) or 0.0
    c_y = _f(ind_df["close"].iloc[i - 1]) or c_t

    items: List[Dict[str, Any]] = []
    pts = 0.0
    hit_count = 0
    warn_count = 0

    bbi_t = _f(ind_df["bbi"].iloc[i])
    bbi_y = _f(ind_df["bbi"].iloc[i - 1])
    if bbi_t is not None and c_t >= bbi_t:
        crossed = bbi_y is not None and c_y <= bbi_y * 1.002
        items.append({"key": "BBI", "label": "BBI上穿多头" if crossed else "BBI多头", "status": "bull",
                      "detail": f"现价 {c_t:.2f} ≥ BBI {bbi_t:.2f}"})
        pts += 4.5 if crossed else 4.0
        hit_count += 1
    else:
        items.append({"key": "BBI", "label": "BBI下方", "status": "neutral",
                      "detail": f"现价 {c_t:.2f} < BBI {bbi_t:.2f}" if bbi_t else "BBI待形成"})

    sk_k = _f(ind_df["skdj_k"].iloc[i])
    sk_d = _f(ind_df["skdj_d"].iloc[i])
    if sk_k is not None and sk_d is not None:
        if sk_k >= sk_d and sk_k <= 82.0:
            items.append({"key": "SKDJ", "label": "SKDJ低中位金叉", "status": "bull",
                          "detail": f"K={sk_k:.1f} ≥ D={sk_d:.1f} (未超买)"})
            pts += 4.5
            hit_count += 1
        elif sk_k > 82.0:
            items.append({"key": "SKDJ", "label": "SKDJ高位警惕", "status": "warn",
                          "detail": f"K={sk_k:.1f} > 82 偏高"})
            pts += 1.0
            warn_count += 1
        else:
            items.append({"key": "SKDJ", "label": "SKDJ未金叉", "status": "neutral",
                          "detail": f"K={sk_k:.1f} < D={sk_d:.1f}"})

    pdi = _f(ind_df["dmi_pdi"].iloc[i])
    mdi = _f(ind_df["dmi_mdi"].iloc[i])
    adx = _f(ind_df["dmi_adx"].iloc[i])
    adx_y = _f(ind_df["dmi_adx"].iloc[i - 1])
    if pdi is not None and mdi is not None and adx is not None:
        adx_up = adx_y is not None and adx > adx_y
        if pdi > mdi and (adx >= 18.0 or adx_up):
            items.append({"key": "DMI", "label": "DMI趋势觉醒", "status": "bull",
                          "detail": f"+DI {pdi:.1f} > -DI {mdi:.1f}, ADX {adx:.1f}"})
            pts += 4.5
            hit_count += 1
        elif pdi > mdi:
            items.append({"key": "DMI", "label": "DMI多头萌芽", "status": "neutral",
                          "detail": f"+DI {pdi:.1f} > -DI {mdi:.1f}, ADX {adx:.1f}"})
            pts += 2.0
        else:
            items.append({"key": "DMI", "label": "DMI偏空", "status": "neutral",
                          "detail": f"+DI {pdi:.1f} ≤ -DI {mdi:.1f}"})

    obv_s = pd.to_numeric(ind_df["obv"], errors="coerce")
    obv_t = _f(obv_s.iloc[i])
    obv_ma10 = _f(obv_s.rolling(10).mean().iloc[i])
    obv_5 = _f(obv_s.iloc[max(0, i - 5)])
    if obv_t is not None and ((obv_ma10 is not None and obv_t > obv_ma10) or (obv_5 is not None and obv_t > obv_5)):
        items.append({"key": "OBV", "label": "OBV资金抬升", "status": "bull",
                      "detail": "能量潮站上10日均线或较5日前走高"})
        pts += 4.0
        hit_count += 1
    else:
        items.append({"key": "OBV", "label": "OBV待确认", "status": "neutral",
                      "detail": "能量潮尚未明显突破均线"})

    mfi_t = _f(ind_df["mfi"].iloc[i])
    mfi_y = _f(ind_df["mfi"].iloc[i - 1])
    if mfi_t is not None:
        mfi_up = mfi_y is not None and mfi_t > mfi_y
        if 35.0 <= mfi_t <= 82.0 and mfi_up:
            items.append({"key": "MFI", "label": "MFI资金流入", "status": "bull",
                          "detail": f"MFI={mfi_t:.1f} 上行 (健康进攻区)"})
            pts += 4.0
            hit_count += 1
        elif mfi_t > 85.0:
            items.append({"key": "MFI", "label": "MFI短线过热", "status": "warn",
                          "detail": f"MFI={mfi_t:.1f} > 85 勿盲追"})
            pts += 0.5
            warn_count += 1
        else:
            items.append({"key": "MFI", "label": f"MFI {mfi_t:.0f}", "status": "neutral",
                          "detail": f"MFI={mfi_t:.1f}"})
            if mfi_t >= 45.0:
                pts += 1.5

    dif = _f(ind_df["macd_dif"].iloc[i])
    dea = _f(ind_df["macd_dea"].iloc[i])
    hist = _f(ind_df["macd_hist"].iloc[i])
    hist_y = _f(ind_df["macd_hist"].iloc[i - 1])
    if dif is not None and dea is not None and hist is not None:
        if (dif > dea and hist >= 0) or (hist_y is not None and hist > hist_y and dif > -0.8):
            items.append({"key": "MACD", "label": "MACD动能增强", "status": "bull",
                          "detail": f"柱体={hist:+.2f}, DIF={dif:+.2f}"})
            pts += 3.5
            hit_count += 1
        else:
            items.append({"key": "MACD", "label": "MACD弱势", "status": "neutral",
                          "detail": f"DIF={dif:+.2f}, DEA={dea:+.2f}"})

    return {
        "items": items,
        "hit_count": int(hit_count),
        "warn_count": int(warn_count),
        "indicator_score": round(float(min(25.0, pts)), 1),
    }


def _extract_mini_kline(ind_df: pd.DataFrame, highlight_bars: int) -> List[Dict[str, Any]]:
    """提取最近 12 根 K 线 + BBI 供前端 SVG 迷你图谱渲染，标记最后 highlight_bars 根进攻阳线"""
    sub = ind_df.iloc[-12:]
    n = len(sub)
    out: List[Dict[str, Any]] = []
    for idx, (_, row) in enumerate(sub.iterrows()):
        is_hl = bool(highlight_bars > 0 and idx >= n - highlight_bars)
        out.append({
            "date": str(row.get("date", ""))[:10],
            "open": _r(row.get("open"), 2),
            "high": _r(row.get("high"), 2),
            "low": _r(row.get("low"), 2),
            "close": _r(row.get("close"), 2),
            "volume": _r(row.get("volume"), 0),
            "bbi": _r(row.get("bbi"), 2),
            "highlight": is_hl,
        })
    return out


# ---------------------------------------------------------------------------
# 3. 综合评分 + 三层关系图谱生成
# ---------------------------------------------------------------------------
def score_atlas_candidate(
    base_info: Dict[str, Any],
    df: pd.DataFrame,
    market_ctx: Dict[str, Any],
    timing: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """对单只中大盘候选股执行 图谱形态 × 五维指标 × 板块容量 × 窗口纪律 综合评分"""
    code = _norm_code(base_info.get("code"))
    if not code:
        return None
    ind_df = _ensure_indicator_df(df)
    if ind_df.empty:
        return None

    pat = detect_attack_patterns(ind_df, code=code)
    ind_conf = evaluate_indicator_confluence(ind_df)
    timing = timing or {}

    pct = float(pat["pct_t"])
    is_20cm = bool(code.startswith(("30", "68")))
    is_limit_up = is_limit_up_pct(pct, code, str(base_info.get("name") or ""))
    is_overheated = bool((not is_limit_up) and pct >= 7.5)
    if is_limit_up:
        buy_status, buy_tone = "涨停情绪锚(难买)", "limit"
    elif is_overheated:
        buy_status, buy_tone = "日内已拉高·等分歧", "hot"
    else:
        buy_status, buy_tone = "可跟踪·分歧低吸", "buyable"

    float_yi = _f(base_info.get("float_yi"))
    amt_yi = _f(base_info.get("amount_yi"))
    board_rank = int(base_info.get("board_rank", 5))
    board_name = str(base_info.get("board_name") or "高容量主线")
    sync_code = timing.get("sync_code", "none")

    board_pts = max(2.0, 10.0 - board_rank * 1.4)
    amt_pts = min(10.0, math.log1p(max(0.0, amt_yi or 0.0)) * 2.8)
    cap_pts = 5.0 if (float_yi is not None and 100.0 <= float_yi <= 1500.0) else (3.5 if (float_yi and float_yi > 1500.0) else 2.0)
    sync_pts = 5.0 if sync_code == "lead" else (4.0 if sync_code == "sync" else (2.0 if sync_code == "follow" else 1.0))
    sector_cap_score = round(float(min(30.0, board_pts + amt_pts + cap_pts + sync_pts)), 1)

    win_code = market_ctx.get("window_code", "pullback_watch")
    win_bonus = 7.0 if win_code in ("rebound_day1", "rebound_day2") else (5.0 if win_code == "trend_attack" else 3.5)
    if win_code == "rebound_day1" and "1-1" in pat["matched_patterns"]:
        win_bonus += 2.0
    elif win_code == "rebound_day2" and "2-2" in pat["matched_patterns"]:
        win_bonus += 2.0
    disc_pts = 6.0 if buy_tone == "buyable" else (4.0 if buy_tone == "hot" else 2.0)
    win_disc_score = round(float(min(15.0, win_bonus + disc_pts)), 1)

    total_score = round(float(min(100.0, pat["pattern_score"] + sector_cap_score + ind_conf["indicator_score"] + win_disc_score)), 1)

    return {
        "code": code,
        "name": str(base_info.get("name") or f"标的{code}"),
        "board_name": board_name,
        "board_rank": board_rank,
        "price": float(pat["close_t"]),
        "pct": float(pat["pct_t"]),
        "pct_prev": float(pat["pct_prev"]),
        "ret2_pct": float(pat["ret2_pct"]),
        "ret5_prev_pct": float(pat["ret5_prev_pct"]),
        "vol_ratio": float(pat["vol_ratio_t"]),
        "float_yi": _r(float_yi, 1),
        "amount_yi": _r(amt_yi, 2),
        "is_20cm": is_20cm,
        "is_limit_up": is_limit_up,
        "buy_status": buy_status,
        "buy_tone": buy_tone,
        "primary_pattern": pat["primary_pattern"],
        "primary_label": pat["primary_label"],
        "matched_patterns": pat["matched_patterns"],
        "pattern_reason": pat["pattern_reason"],
        "dip_zone": pat["dip_zone"],
        "defense_price": float(pat["defense_price"]),
        "entry_hint": pat["entry_hint"],
        "score": total_score,
        "score_breakdown": {
            "pattern": float(pat["pattern_score"]),
            "sector_capacity": sector_cap_score,
            "indicator": float(ind_conf["indicator_score"]),
            "window_discipline": win_disc_score,
        },
        "indicators": ind_conf["items"],
        "indicator_hits": int(ind_conf["hit_count"]),
        "indicator_warns": int(ind_conf["warn_count"]),
        "launch_time": timing.get("launch_time"),
        "sync_code": sync_code,
        "sync_label": timing.get("sync_label", "—"),
        "mini_kline": _extract_mini_kline(ind_df, pat["highlight_bars"]),
    }


def build_atlas_graph(
    market_ctx: Dict[str, Any],
    sectors: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    max_stocks: int = 18,
) -> Dict[str, Any]:
    """构建三层层次化攻击关系图谱 (大盘转折共振 → 主攻板块 → 中大盘1-1/2-2中军节点)"""
    categories = [
        {"name": "大盘转折"},
        {"name": "主攻板块"},
        {"name": "2-2 双阳接力"},
        {"name": "1-1 破冰首阳"},
        {"name": "强反包/突破"},
        {"name": "聪明资金潜伏"},
        {"name": "其它观察"},
    ]
    cat_by_pat = {"2-2": 2, "1-1": 3, "REVERSAL": 4, "BREAKOUT": 4, "ACCUM": 5}

    top_cands = candidates[:max_stocks]
    if not top_cands:
        return {"categories": categories, "nodes": [], "links": []}

    active_boards = []
    seen_b = set()
    for c in top_cands:
        bn = c.get("board_name") or ""
        if bn and bn not in seen_b:
            seen_b.add(bn)
            active_boards.append(bn)
    if not active_boards:
        active_boards = [s.get("name") for s in (sectors or [])[:5] if s.get("name")]

    sector_map = {str(s.get("name") or ""): s for s in (sectors or [])}

    nodes: List[Dict[str, Any]] = []
    links: List[Dict[str, Any]] = []

    center_id = "idx_root"
    total_h = max(360, max(len(top_cands), len(active_boards) * 2) * 38)
    # 少量节点时保持三层纵坐标有清晰错落, 避免 ECharts layout=none 因 y 跨度为 0 出现竖向极端拉伸
    root_y = round(total_h * (0.35 if len(top_cands) <= 2 else 0.5), 1)
    nodes.append({
        "id": center_id,
        "name": (market_ctx.get("window_label") or "大盘共振").split(" · ")[0],
        "category": 0,
        "x": 60,
        "y": root_y,
        "symbolSize": 46,
        "node_type": "index",
        "meta": {
            "desc": market_ctx.get("window_desc", ""),
            "position_hint": market_ctx.get("position_hint", ""),
        },
    })

    boards_shown = active_boards[:6]
    nb = max(1, len(boards_shown))
    for bi, bname in enumerate(boards_shown):
        bid = f"sec_{bname}"
        sec_info = sector_map.get(bname) or {}
        by = round(total_h * 0.52, 1) if nb == 1 and len(top_cands) <= 2 else round((bi + 0.5) * (total_h / nb), 1)
        cnt = sum(1 for c in top_cands if c.get("board_name") == bname)
        nodes.append({
            "id": bid,
            "name": bname,
            "category": 1,
            "x": 320,
            "y": by,
            "symbolSize": min(40, 24 + cnt * 3),
            "node_type": "sector",
            "board_name": bname,
            "meta": {
                "pct": sec_info.get("pct"),
                "net_yi": sec_info.get("net_yi"),
                "matched_count": cnt,
            },
        })
        links.append({
            "source": center_id,
            "target": bid,
            "value": round(float(sec_info.get("attack_score") or 50.0), 1),
        })

    ns = max(1, len(top_cands))
    valid_sec_ids = {f"sec_{bname}" for bname in boards_shown}
    for si, cand in enumerate(top_cands):
        sy = round(total_h * 0.72, 1) if ns == 1 else round((si + 0.5) * (total_h / ns), 1)
        pat = cand.get("primary_pattern")
        cat_idx = cat_by_pat.get(pat, 6)
        sid = f"stk_{cand['code']}"
        amt = float(cand.get("amount_yi") or 8.0)
        nodes.append({
            "id": sid,
            "name": f"{cand['name']}({pat or '强'})",
            "stock_name": cand["name"],
            "code": cand["code"],
            "board_name": cand["board_name"],
            "category": cat_idx,
            "x": 640,
            "y": round(sy, 1),
            "symbolSize": round(min(34.0, max(18.0, 16.0 + math.log1p(amt) * 4.5)), 1),
            "node_type": "stock",
            "meta": {
                "pct": cand["pct"],
                "float_yi": cand["float_yi"],
                "amount_yi": cand["amount_yi"],
                "pattern": cand["primary_label"],
                "score": cand["score"],
                "buy_status": cand["buy_status"],
            },
        })
        sec_target = f"sec_{cand['board_name']}"
        links.append({
            "source": sec_target if sec_target in valid_sec_ids else center_id,
            "target": sid,
            "value": cand["score"],
        })

    return {
        "categories": categories, "nodes": nodes, "links": links
    }


WATCHLIST_ZONE_ORDER = {"in_dip_zone": 0, "near_dip_zone": 1, "strong_run": 2, "near_defense": 3}
WATCHLIST_ZONE_META = {
    "in_dip_zone": ("🎯 正处分歧低吸区", "回踩进入阳线半位/MA5/BBI承接区且未破防守，可重点盯盘承接"),
    "near_dip_zone": ("👀 临近分歧区", "高于低吸区 1.2%~5.5%，等待盘中洗盘回踩靠近支撑位"),
    "strong_run": ("🚀 强势延续加速", "起爆后未给深回踩直接延续走强，勿盲目追高，可作方向强度风向标"),
    "near_defense": ("⚠️ 逼近防守线", "距结构防守线不足 1.5%，承接偏弱需谨慎，跌破立即移出观察池"),
}


def _apply_sector_resonance_bonus(candidates: List[Dict[str, Any]]) -> None:
    """对同一主攻行业/板块内同时命中图谱的 >=2 只中军标的附加共振加分 (+3.0 分)"""
    board_hits: Dict[str, int] = {}
    for c in candidates:
        bn = str(c.get("board_name") or "")
        if bn and bn not in ("高容量主线", "主板") and c.get("matched_patterns"):
            board_hits[bn] = board_hits.get(bn, 0) + 1
    for c in candidates:
        bn = str(c.get("board_name") or "")
        cnt = board_hits.get(bn, 0)
        if cnt >= 2 and c.get("matched_patterns"):
            c["score"] = round(min(100.0, float(c.get("score") or 0.0) + 3.0), 1)
            c["pattern_reason"] = f"{c.get('pattern_reason', '')}（同板块 {cnt} 只中军共振）"
            if isinstance(c.get("score_breakdown"), dict):
                c["score_breakdown"]["sector_resonance_bonus"] = 3.0


def classify_watchlist_zone(
    price_now: Optional[float],
    low_today: Optional[float],
    pct_now: Optional[float],
    dip_zone: List[float],
    defense_price: Optional[float],
) -> Optional[Dict[str, Any]]:
    """
    判定近 1~3 日起爆标的当前所处的分歧低吸位置:
    - 严格剔除跌破结构防守线 (price_now < defense_price) 的标的 -> 返回 None
    - 否则归入 4 档监控状态并返回距防守线安全垫比例 (%)
    """
    p = _f(price_now)
    def_p = _f(defense_price)
    if p is None or p <= 0 or def_p is None or def_p <= 0 or p < def_p:
        return None
    if not isinstance(dip_zone, (list, tuple)) or len(dip_zone) < 2:
        return None
    dip_high = _f(dip_zone[1]) or p
    low_v = _f(low_today)
    pct_v = _f(pct_now) or 0.0

    dist_def_pct = round((p / def_p - 1.0) * 100.0, 2)
    if p <= def_p * 1.015:
        code = "near_defense"
    elif p <= dip_high * 1.012 or (low_v is not None and low_v <= dip_high * 1.005 and pct_v <= 4.5):
        code = "in_dip_zone"
    elif p <= dip_high * 1.055:
        code = "near_dip_zone"
    else:
        code = "strong_run"

    label, hint = WATCHLIST_ZONE_META[code]
    return {
        "zone_code": code,
        "zone_label": label,
        "zone_hint": hint,
        "dist_to_defense_pct": float(dist_def_pct),
    }


# ---------------------------------------------------------------------------
# 4. 点时间(Point-in-Time) 10年活跃股面板历史回测 (strictly causal)
# ---------------------------------------------------------------------------
def _summarize_dual_arm(
    records: List[Tuple[float, float, float, float, bool, float]],
    min_samples: int,
    attempts: Optional[int] = None,
) -> Dict[str, Any]:
    """汇总单个入场口径的历史收益分布与破防守止损统计（严禁使用夸张预测词汇）"""
    n = len(records)
    att = attempts if attempts is not None else n
    fill_rate = round(n / att * 100.0, 1) if att > 0 else 0.0
    if n < min_samples:
        return {
            "status": "insufficient_data",
            "n": n,
            "attempts": att,
            "fill_rate_pct": fill_rate if attempts is not None else None,
            "ret_3d_median": None,
            "ret_5d_median": None,
            "ret_10d_median": None,
            "ret_5d_mean": None,
            "pos_rate_5d_pct": None,
            "max_dd_5d_median": None,
            "stop_trigger_rate_pct": None,
            "stopped_ret_5d_median": None,
        }
    arr = np.asarray([r[:4] for r in records], dtype=float) * 100.0
    stopped_flags = np.asarray([1.0 if r[4] else 0.0 for r in records], dtype=float)
    stopped_rets = np.asarray([r[5] * 100.0 for r in records], dtype=float)
    finite_stopped = stopped_rets[np.isfinite(stopped_rets)]
    censored_stop_count = int(np.sum(~np.isfinite(stopped_rets)))
    return {
        "status": "ok",
        "n": n,
        "attempts": att,
        "fill_rate_pct": fill_rate if attempts is not None else None,
        "ret_3d_median": round(float(np.median(arr[:, 0])), 2),
        "ret_5d_median": round(float(np.median(arr[:, 1])), 2),
        "ret_10d_median": round(float(np.median(arr[:, 2])), 2),
        "ret_5d_mean": round(float(np.mean(arr[:, 1])), 2),
        "pos_rate_5d_pct": round(float(np.mean(arr[:, 1] > 0) * 100.0), 1),
        "max_dd_5d_median": round(float(np.median(arr[:, 3])), 2),
        "stop_trigger_rate_pct": round(float(np.mean(stopped_flags) * 100.0), 1),
        "stopped_ret_5d_median": round(float(np.median(finite_stopped)), 2) if len(finite_stopped) > 0 else None,
        "censored_stop_count": censored_stop_count,
    }


def compute_atlas_pit_backtest(
    panel_path: str = DEFAULT_PANEL_PATH,
    min_samples: int = MIN_BACKTEST_SAMPLES,
    force: bool = False,
    persist: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    基于 cache/factor_panel.npz 严格点时间双口径对照回测 (strictly causal):
    1) 与实盘 detect_attack_patterns 100% 共用 evaluate_attack_patterns_at 规则引擎 (含 20cm/30cm 参数化)
    2) 覆盖 5 大图谱 (2-2 / 1-1 / REVERSAL / BREAKOUT / ACCUM) × 3 种大盘窗口 (all / rebound_window / normal_window)
    3) 双入场口径对比 (起爆次日开盘直追 vs 3日内未破防守回踩低吸, 遵守 T+1 与一字涨跌停限制)
    4) 仅默认完整生产面板 (或显式 persist=True) 时写入 BACKTEST_REPORT_PATH，杜绝合成测试面板污染生产报告
    """
    resolved = _resolve_panel_path(panel_path)
    is_default = (not panel_path or os.path.normpath(panel_path) == os.path.normpath(DEFAULT_PANEL_PATH))
    resolved_panel_source = (
        "seed_120d"
        if resolved and os.path.normpath(resolved) in (os.path.normpath(SEED_PANEL_PATH), os.path.normpath(CACHE_SEED_PANEL_PATH))
        else "full"
    )

    # 冷启动优先复用已落盘的体检报告 (<5ms), 严格校验规则指纹、最小样本规模与面板匹配度
    if not force and is_default and os.path.exists(BACKTEST_REPORT_PATH):
        try:
            rep_mtime = os.path.getmtime(BACKTEST_REPORT_PATH)
            panel_fresh = (not os.path.exists(DEFAULT_PANEL_PATH)) or (rep_mtime >= os.path.getmtime(DEFAULT_PANEL_PATH))
            if panel_fresh:
                with open(BACKTEST_REPORT_PATH, "r", encoding="utf-8") as fh:
                    disk_rep = json.load(fh)
                src_ok = (resolved_panel_source == "seed_120d") or (disk_rep.get("panel_source") == "full")
                if (
                    isinstance(disk_rep, dict)
                    and disk_rep.get("available")
                    and disk_rep.get("dual_comparison")
                    and "ACCUM" in (disk_rep["dual_comparison"].get("all") or {})
                    and disk_rep.get("rules_rev") == ATLAS_RULES_REV
                    and int(disk_rep.get("universe_size") or 0) >= 50
                    and int(disk_rep.get("sample_days") or 0) >= 60
                    and src_ok
                ):
                    cache_key = (BACKTEST_REPORT_PATH, rep_mtime, min_samples, ATLAS_RULES_REV)
                    with _PANEL_CACHE_LOCK:
                        _BACKTEST_CACHE["key"] = cache_key
                        _BACKTEST_CACHE["data"] = disk_rep
                    return disk_rep
        except Exception as e:
            logger.debug("load cached backtest report failed: %s", e)

    if not resolved:
        return {"available": False, "status": "insufficient_data", "message": "未检测到 cache/factor_panel.npz，暂缺长周期点时间历史回测。"}

    try:
        key = (resolved, os.path.getmtime(resolved), min_samples, ATLAS_RULES_REV)
    except OSError:
        return {"available": False, "status": "insufficient_data", "message": "无法读取 factor_panel.npz 元数据。"}

    with _PANEL_CACHE_LOCK:
        if not force and _BACKTEST_CACHE["key"] == key and _BACKTEST_CACHE["data"] is not None:
            return _BACKTEST_CACHE["data"]

    try:
        with np.load(resolved, allow_pickle=True) as z:
            if "open" not in z.files:
                return {"available": False, "status": "insufficient_data", "message": "历史面板缺少 open 开盘价矩阵，无法严格评估阳线实体。"}
            dates = [str(x)[:10] for x in z["dates"]]
            O = np.asarray(z["open"], dtype=float)
            H = np.asarray(z["high"], dtype=float)
            L = np.asarray(z["low"], dtype=float)
            C = np.asarray(z["close"], dtype=float)
            V = np.asarray(z["volume"], dtype=float)
            A = np.asarray(z["amount"], dtype=float)
            T_chk, N_chk = C.shape
            codes = [_norm_code(x) for x in z["codes"]] if "codes" in z.files else [f"600{j:03d}" for j in range(N_chk)]
    except Exception as e:
        logger.warning(f"atlas pit load failed: {e}")
        return {"available": False, "status": "insufficient_data", "message": f"读取历史面板失败: {e}"}

    T, N = C.shape
    if T < 45:
        return {"available": False, "status": "insufficient_data", "message": "历史样本天数不足。"}

    ret1 = np.full((T, N), np.nan)
    ret1[1:] = C[1:] / np.where(C[:-1] > 0, C[:-1], np.nan) - 1.0

    with np.errstate(invalid="ignore"):
        valid_counts = np.sum(np.isfinite(ret1), axis=1)
        mkt_ret = np.where(valid_counts > 0, np.nansum(ret1, axis=1) / np.where(valid_counts > 0, valid_counts, 1), np.nan)
    mkt_cum5 = pd.Series(mkt_ret).rolling(5).sum().shift(1).to_numpy()
    mkt_cum10 = pd.Series(mkt_ret).rolling(10).sum().shift(1).to_numpy()

    is_rebound_day = np.zeros(T, dtype=bool)
    amt_cut_by_day = np.full(T, np.inf, dtype=float)
    # 统一修正科创板(688/689)成交额百倍放大异常，避免拉高全市场 70 分位门槛并误纳小成交科创票
    A_adj = A.copy()
    for j_k in range(N):
        c_k = codes[j_k] if j_k < len(codes) else ""
        if c_k.startswith(("688", "689")):
            over_mask = np.isfinite(A_adj[:, j_k]) & (A_adj[:, j_k] > 1e10)
            if np.any(over_mask):
                A_adj[over_mask, j_k] = A_adj[over_mask, j_k] / 100.0

    trigger_days = 0
    for t in range(26, T - 14):
        mr_t = mkt_ret[t]
        if not np.isfinite(mr_t) or not np.isfinite(mkt_cum10[t]):
            continue
        reb = bool((mkt_cum10[t] <= -0.025 or (np.isfinite(mkt_cum5[t]) and mkt_cum5[t] <= -0.015)) and mr_t >= 0.004)
        is_rebound_day[t] = reb
        if reb:
            trigger_days += 1
        amt_row = A_adj[t]
        valid_amt = amt_row[np.isfinite(amt_row) & (amt_row > 0)]
        if len(valid_amt) >= 30:
            amt_cut_by_day[t] = max(5e8, float(np.nanpercentile(valid_amt, 70)))

    # (t_day, r1, r3, r5, mfe3) 携带信号日索引以支持同日配对超额计算
    rows_11: List[Tuple[int, float, float, float, float]] = []
    rows_22: List[Tuple[int, float, float, float, float]] = []
    rows_bm: List[Tuple[float, float, float, float]] = []
    bm_t3_by_day: Dict[int, List[float]] = {}

    regimes = ("all", "rebound_window", "normal_window")
    patterns = ("1-1", "2-2", "REVERSAL", "BREAKOUT", "ACCUM")
    dual_chase: Dict[str, Dict[str, List[Tuple[float, float, float, float, bool, float]]]] = {
        rg: {p: [] for p in patterns} for rg in regimes
    }
    dual_dip: Dict[str, Dict[str, List[Tuple[float, float, float, float, bool, float]]]] = {
        rg: {p: [] for p in patterns} for rg in regimes
    }
    dual_dip_attempts: Dict[str, Dict[str, int]] = {
        rg: {p: 0 for p in patterns} for rg in regimes
    }

    def _sim_trade(entry_idx: int, entry_px: float, j_idx: int, def_px: float, locked_dn_mult: float) -> Optional[Tuple[float, float, float, float, bool, float]]:
        if entry_px <= 0 or entry_idx + 10 >= T:
            return None
        c3, c5, c10 = C[entry_idx + 3, j_idx], C[entry_idx + 5, j_idx], C[entry_idx + 10, j_idx]
        if not (np.isfinite(c3) and np.isfinite(c5) and np.isfinite(c10)):
            return None
        r3 = float(c3 / entry_px - 1.0 - ROUND_TRIP_COST)
        r5 = float(c5 / entry_px - 1.0 - ROUND_TRIP_COST)
        r10 = float(c10 / entry_px - 1.0 - ROUND_TRIP_COST)
        low5 = L[entry_idx + 1:entry_idx + 6, j_idx]
        valid_low = low5[np.isfinite(low5)]
        max_dd5 = float(min(0.0, np.min(valid_low) / entry_px - 1.0)) if len(valid_low) > 0 else 0.0

        # T+1 合规止损模拟: 从买入次日 (entry_idx + 1) 起若收盘破防守，非一字跌停且有成交则当日退出；
        # 若连续一字跌停/停牌不可卖，置 pending_stop 并向后顺延至首个可卖出交易日收盘退出，避免按跌停价假装成交
        stopped = False
        pending_stop = False
        stopped_ret5 = r5
        for k in range(entry_idx + 1, entry_idx + 6):
            ck = C[k, j_idx]
            vk = V[k, j_idx]
            if not np.isfinite(ck):
                continue
            if ck < def_px:
                pending_stop = True
            if pending_stop:
                prev_c = C[k - 1, j_idx]
                is_locked_dn = (
                    (not np.isfinite(vk) or vk <= 0)
                    or (np.isfinite(prev_c) and prev_c > 0 and H[k, j_idx] <= L[k, j_idx] and ck <= prev_c * locked_dn_mult)
                )
                if not is_locked_dn:
                    stopped = True
                    stopped_ret5 = float(ck / entry_px - 1.0 - ROUND_TRIP_COST)
                    break
        if pending_stop and not stopped:
            stopped = True
            exited = False
            for k in range(entry_idx + 6, min(T, entry_idx + 20)):
                ck = C[k, j_idx]
                vk = V[k, j_idx]
                if not np.isfinite(ck) or not np.isfinite(vk) or vk <= 0:
                    continue
                prev_c = C[k - 1, j_idx]
                is_locked_dn = np.isfinite(prev_c) and prev_c > 0 and H[k, j_idx] <= L[k, j_idx] and ck <= prev_c * locked_dn_mult
                if not is_locked_dn:
                    stopped_ret5 = float(ck / entry_px - 1.0 - ROUND_TRIP_COST)
                    exited = True
                    break
            if not exited:
                # 连续一字跌停/停牌至窗口耗尽仍不可卖，记为截尾 NaN，严禁静默沿用无法成交的第 5 日收盘价 r5
                stopped_ret5 = float("nan")
        return (r3, r5, r10, max_dd5, stopped, stopped_ret5)

    for j in range(N):
        code = codes[j] if j < len(codes) else f"600{j:03d}"
        _, limit_skip_pct, locked_up_mult, locked_dn_mult = _board_limit_params(code)
        valid_mask = (
            np.isfinite(O[:, j]) & np.isfinite(H[:, j]) & np.isfinite(L[:, j])
            & np.isfinite(C[:, j]) & np.isfinite(V[:, j])
            & (C[:, j] > 0) & (O[:, j] > 0) & (H[:, j] > 0) & (L[:, j] > 0)
        )
        valid_idx = np.flatnonzero(valid_mask)
        if len(valid_idx) < 25:
            continue

        o_arr = O[valid_idx, j]
        h_arr = H[valid_idx, j]
        l_arr = L[valid_idx, j]
        c_arr = C[valid_idx, j]
        v_arr = V[valid_idx, j]
        inds = _compute_stock_indicator_arrays(o_arr, h_arr, l_arr, c_arr, v_arr)
        ma5_arr = inds["ma5"]
        ma20_arr = inds["ma20"]
        bbi_arr = inds["bbi"]
        mfi_arr = inds["mfi"]
        obv_arr = inds["obv"]
        obv_ma10_arr = inds["obv_ma10"]
        mh_arr = inds["macd_hist"]
        # 单股同形态 5 个交易日冷却期，避免连续多日重复命中同一形态导致样本数膨胀与收益高度自相关
        last_pat_day: Dict[str, int] = {}
        PAT_COOLDOWN_DAYS = 5

        for pos in range(25, len(valid_idx)):
            t = int(valid_idx[pos])
            if t < 26 or t >= T - 14:
                continue
            amt_cut = amt_cut_by_day[t]
            if not np.isfinite(amt_cut):
                continue
            a_t = A_adj[t, j]
            if not np.isfinite(a_t) or a_t < amt_cut:
                continue
            if not (np.isfinite(C[t + 1, j]) and np.isfinite(C[t + 3, j]) and np.isfinite(C[t + 5, j]) and np.isfinite(O[t + 1, j])):
                continue

            c_t, o_t, h_t, l_t = float(c_arr[pos]), float(o_arr[pos]), float(h_arr[pos]), float(l_arr[pos])
            c_y, l_y = float(c_arr[pos - 1]), float(l_arr[pos - 1])
            pct_t = (c_t / c_y - 1.0) * 100.0
            if h_t <= l_t or pct_t >= limit_skip_pct:
                continue

            is_reb = bool(is_rebound_day[t])
            target_regimes = ("all", "rebound_window") if is_reb else ("all", "normal_window")

            o_next = O[t + 1, j]
            l_next = L[t + 1, j]
            v_next = V[t + 1, j]
            is_locked_up = (o_next >= c_t * locked_up_mult and l_next >= c_t * locked_up_mult)
            can_buy_next = bool(
                np.isfinite(o_next) and o_next > 0
                and np.isfinite(v_next) and v_next > 0
                and not is_locked_up
            )

            reb_stat: Optional[Tuple[int, float, float, float, float]] = None
            if is_reb and can_buy_next:
                # 统一按信号次日(t+1)开盘价 O[t+1] 建仓并扣除双边成本 ROUND_TRIP_COST
                r1 = float(C[t + 1, j] / o_next - 1.0 - ROUND_TRIP_COST)
                r3 = float(C[t + 3, j] / o_next - 1.0 - ROUND_TRIP_COST)
                r5 = float(C[t + 5, j] / o_next - 1.0 - ROUND_TRIP_COST)
                mfe3 = float(np.nanmax(H[t + 1:t + 4, j]) / o_next - 1.0 - ROUND_TRIP_COST)
                rows_bm.append((r1, r3, r5, mfe3))
                bm_t3_by_day.setdefault(t, []).append(r3)
                reb_stat = (t, r1, r3, r5, mfe3)

            # 五大图谱最高下限均为 pct_t >= -1.5, 低于此值无需进入形态精算
            if pct_t < -1.5:
                continue

            ma5_t = float(ma5_arr[pos]) if np.isfinite(ma5_arr[pos]) else None
            ma20_t = float(ma20_arr[pos]) if np.isfinite(ma20_arr[pos]) else None
            bbi_t = float(bbi_arr[pos]) if np.isfinite(bbi_arr[pos]) else None
            bbi_y = float(bbi_arr[pos - 1]) if np.isfinite(bbi_arr[pos - 1]) else None
            mfi_t = float(mfi_arr[pos]) if np.isfinite(mfi_arr[pos]) else None
            mfi_5 = float(mfi_arr[max(0, pos - 5)]) if np.isfinite(mfi_arr[max(0, pos - 5)]) else None
            obv_t = float(obv_arr[pos]) if np.isfinite(obv_arr[pos]) else None
            obv_ma10 = float(obv_ma10_arr[pos]) if np.isfinite(obv_ma10_arr[pos]) else None
            obv_5 = float(obv_arr[max(0, pos - 5)]) if np.isfinite(obv_arr[max(0, pos - 5)]) else None
            mh0 = float(mh_arr[pos]) if np.isfinite(mh_arr[pos]) else None
            mh1 = float(mh_arr[pos - 1]) if np.isfinite(mh_arr[pos - 1]) else None
            mh2 = float(mh_arr[pos - 2]) if np.isfinite(mh_arr[pos - 2]) else None

            ev = evaluate_attack_patterns_at(
                o_arr, h_arr, l_arr, c_arr, v_arr, pos, code=code,
                ma5_t=ma5_t, ma20_t=ma20_t, bbi_t=bbi_t, bbi_y=bbi_y,
                mfi_t=mfi_t, mfi_5=mfi_5, obv_t=obv_t, obv_ma10=obv_ma10, obv_5=obv_5,
                mh0=mh0, mh1=mh1, mh2=mh2,
            )
            matched_pats = ev.get("matched_patterns") or []
            if not matched_pats:
                continue

            # 冷却期前置：同步作用于 rows_11 / rows_22 与 dual_chase / dual_dip，避免样本自相关膨胀
            active_pats: List[str] = []
            for p in matched_pats:
                if t - last_pat_day.get(p, -999) < PAT_COOLDOWN_DAYS:
                    continue
                last_pat_day[p] = t
                active_pats.append(p)
            if not active_pats:
                continue

            if is_reb and reb_stat is not None:
                if "2-2" in active_pats:
                    rows_22.append(reb_stat)
                if "1-1" in active_pats:
                    rows_11.append(reb_stat)

            m5_val = ma5_t if ma5_t is not None else c_t * 0.97
            bbi_val = bbi_t if bbi_t is not None else l_t
            half_body = (o_t + c_t) * 0.5
            dip_high = min(c_t * 0.995, max(half_body, m5_val))
            def_px_single = min(l_t, bbi_val) * 0.99
            def_px_double = min(l_y, l_t, bbi_val) * 0.99 if bbi_t is not None else min(l_y, l_t) * 0.99
            accum_meta = ev.get("accum_meta")
            def_px_accum = (
                min(float(accum_meta["build_low"]), bbi_val) * 0.99
                if (accum_meta and accum_meta.get("build_low") is not None)
                else def_px_single
            )

            # 口径 A: 起爆次日开盘直追 (剔除停牌与次日一字涨停买不进, 按 10/20/30cm 分板识别)
            chase_sim_single = _sim_trade(t + 1, float(o_next), j, def_px_single, locked_dn_mult) if can_buy_next else None
            chase_sim_double = _sim_trade(t + 1, float(o_next), j, def_px_double, locked_dn_mult) if can_buy_next else None
            chase_sim_accum = _sim_trade(t + 1, float(o_next), j, def_px_accum, locked_dn_mult) if can_buy_next else None

            # 口径 B: 3日内未破防守线且回踩低吸区介入 (保守防路径前视: 停牌或一字涨停跳过, 盘中击穿或收盘跌破防守线均判失效不乐观成交)
            def _find_dip_sim(def_px: float) -> Optional[Tuple[float, float, float, float, bool, float]]:
                for d in (t + 1, t + 2, t + 3):
                    od, ld, cd, vd = O[d, j], L[d, j], C[d, j], V[d, j]
                    prev_cd = C[d - 1, j]
                    if not (np.isfinite(od) and np.isfinite(ld) and np.isfinite(cd) and np.isfinite(vd)) or vd <= 0:
                        continue
                    if np.isfinite(prev_cd) and prev_cd > 0 and od >= prev_cd * locked_up_mult and ld >= prev_cd * locked_up_mult:
                        continue
                    # 若当日开盘或盘中/收盘已跌破防守线，日K无法分辨先低吸还是先破位，按保守口径放弃接入
                    if od < def_px or cd < def_px or ld <= def_px:
                        return None
                    if ld <= dip_high and od >= def_px:
                        fill_px = min(float(od), dip_high)
                        if fill_px >= def_px:
                            return _sim_trade(d, fill_px, j, def_px, locked_dn_mult)
                return None

            dip_sim_single = _find_dip_sim(def_px_single)
            dip_sim_double = _find_dip_sim(def_px_double)
            dip_sim_accum = _find_dip_sim(def_px_accum)

            for p in active_pats:
                c_sim = chase_sim_double if p == "2-2" else (chase_sim_accum if p == "ACCUM" else chase_sim_single)
                d_sim = dip_sim_double if p == "2-2" else (dip_sim_accum if p == "ACCUM" else dip_sim_single)
                for rg in target_regimes:
                    if c_sim is not None:
                        dual_chase[rg][p].append(c_sim)
                    dual_dip_attempts[rg][p] += 1
                    if d_sim is not None:
                        dual_dip[rg][p].append(d_sim)

    bm_day_t3_pct = {
        day_idx: float(np.mean(vals)) * 100.0
        for day_idx, vals in bm_t3_by_day.items()
        if vals
    }

    def _summ(
        rows: List[Tuple[Any, ...]],
        has_day: bool,
        key_id: str,
        label: str,
    ) -> Dict[str, Any]:
        n = len(rows)
        if n < min_samples:
            return {"key": key_id, "label": label, "status": "insufficient_data", "n": n,
                    "t1_avg_pct": None, "t1_win_pct": None, "t3_avg_pct": None, "t3_win_pct": None,
                    "t5_avg_pct": None, "t5_win_pct": None, "mfe3_avg_pct": None, "t3_alpha_pct": None}
        if has_day:
            a = np.asarray([r[1:] for r in rows], dtype=float) * 100.0
            paired_alphas = [
                float(r[2]) * 100.0 - bm_day_t3_pct[int(r[0])]
                for r in rows
                if int(r[0]) in bm_day_t3_pct
            ]
            t3_alpha = round(float(np.mean(paired_alphas)), 2) if paired_alphas else None
        else:
            a = np.asarray(rows, dtype=float) * 100.0
            t3_alpha = None
        t3_avg = float(np.mean(a[:, 1]))
        return {
            "key": key_id, "label": label, "status": "ok", "n": n,
            "t1_avg_pct": round(float(np.mean(a[:, 0])), 2),
            "t1_win_pct": round(float(np.mean(a[:, 0] > 0) * 100.0), 1),
            "t3_avg_pct": round(t3_avg, 2),
            "t3_win_pct": round(float(np.mean(a[:, 1] > 0) * 100.0), 1),
            "t5_avg_pct": round(float(np.mean(a[:, 2])), 2),
            "t5_win_pct": round(float(np.mean(a[:, 2] > 0) * 100.0), 1),
            "mfe3_avg_pct": round(float(np.mean(a[:, 3])), 2),
            "t3_alpha_pct": t3_alpha,
        }

    bm_sum = _summ(rows_bm, False, "benchmark", "📊 同期高容量活跃股等权基准")
    strategies = [
        _summ(rows_11, True, "1-1", "🔥 1-1 破冰首阳（高容量中大盘）"),
        _summ(rows_22, True, "2-2", "🚀 2-2 双阳接力（高容量中大盘）"),
        bm_sum,
    ]

    dual_comparison: Dict[str, Dict[str, Any]] = {}
    for rg in regimes:
        dual_comparison[rg] = {}
        for p in patterns:
            label = PATTERN_META.get(p, (p, ""))[0]
            dual_comparison[rg][p] = {
                "pattern": p,
                "label": label,
                "chase_next_open": _summarize_dual_arm(dual_chase[rg][p], min_samples=min_samples),
                "dip_3d_entry": _summarize_dual_arm(dual_dip[rg][p], min_samples=min_samples, attempts=dual_dip_attempts[rg][p]),
            }

    sig_from = dates[26] if T > 26 else dates[0]
    sig_to = dates[T - 15] if T > 40 else dates[-1]
    sig_days = int(max(0, T - 40))

    res = {
        "available": True,
        "status": "ok",
        "rules_rev": ATLAS_RULES_REV,
        "panel_source": resolved_panel_source,
        "universe_size": int(N),
        "sample_days": int(T),
        "signal_days": sig_days,
        "trigger_days": int(trigger_days),
        "sample_from": dates[0],
        "sample_to": dates[-1],
        "signal_from": sig_from,
        "signal_to": sig_to,
        "cost_pct": round(ROUND_TRIP_COST * 100.0, 2),
        "cost_sensitivity_note": "基准按中大盘高流动股双边 0.25% 扣费；若按 0.50%/1.00% 保守成本评估，表内中位收益需相应扣减 0.25%/0.75%。",
        "strategies": strategies,
        "dual_comparison": dual_comparison,
        "caveats": [
            f"面板总区间 {dates[0]} ~ {dates[-1]}（共 {T} 个交易日 × {N} 只活跃股），有效信号评估区间 {sig_from} ~ {sig_to}（{sig_days} 个交易日，成交额前30%且≥5亿模拟中大盘容量）；所有收益已扣除 {ROUND_TRIP_COST*100:.2f}% 双边交易成本（若按 0.50%/1.00% 保守换手成本评估，表内中位数需再扣 0.25%/0.75%）。",
            "与实盘 detect_attack_patterns 100% 共用信号规则函数并分板参数化 10%/20%/30% 涨跌停限制；严格遵守 A 股 T+1 卖出与一字涨停买不进/跌停卖不出限制。",
            "「5日中位(未止损)」统计全部成交样本第5日收盘收益，「止损后5日中位」则纳入了买入次日起5日内收盘跌破结构防守线立即退出的真实路径收益。",
            "历史面板以当期活跃股为样本，存在幸存者偏差，历史正收益占比与中位数仅作策略结构横向对照，不代表未来收益承诺。",
        ],
    }
    with _PANEL_CACHE_LOCK:
        _BACKTEST_CACHE["key"] = key
        _BACKTEST_CACHE["data"] = res

    should_persist = bool(persist) if persist is not None else (
        is_default and os.path.normpath(resolved) == os.path.normpath(DEFAULT_PANEL_PATH) and N >= 50 and T >= 60
    )
    if should_persist:
        try:
            os.makedirs(os.path.dirname(BACKTEST_REPORT_PATH), exist_ok=True)
            tmp_path = f"{BACKTEST_REPORT_PATH}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(res, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_path, BACKTEST_REPORT_PATH)
        except Exception as e:
            logger.debug("save atlas backtest report failed: %s", e)

    return res


# ---------------------------------------------------------------------------
# 5. 共振攻击图谱引擎主类 (实时预热 + 历史日期点时间回放)
# ---------------------------------------------------------------------------
class AtlasPickerEngine:
    TTL_TRADING = 90
    TTL_OFFHOURS = 600

    def __init__(
        self,
        index_engine: Any = None,
        resonance_engine: Any = None,
        intraday_engine: Any = None,
        rebound_picks_engine: Any = None,
        data_fetcher: Any = None,
        panel_path: str = DEFAULT_PANEL_PATH,
        snapshot_dir: str = HISTORY_SNAPSHOT_DIR,
        live_snapshot_path: Optional[str] = None,
    ) -> None:
        self.index_engine = index_engine
        self.resonance_engine = resonance_engine
        self.intraday_engine = intraday_engine
        self.rebound_picks_engine = rebound_picks_engine
        self.data_fetcher = data_fetcher
        self.panel_path = panel_path
        self.snapshot_dir = snapshot_dir
        if live_snapshot_path is not None:
            self.live_snapshot_path: Optional[str] = live_snapshot_path or None
        elif os.path.normpath(os.path.abspath(panel_path)) == os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "factor_panel.npz")
        ):
            self.live_snapshot_path = LIVE_SNAPSHOT_PATH
        else:
            self.live_snapshot_path = None

        self._lock = threading.Lock()
        self._building = False
        self._build_event: Optional[threading.Event] = None
        self._live_cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._history_cache: Dict[str, Dict[str, Any]] = {}
        self._quote_meta_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._history_warm_lock = threading.Lock()

        self._local = threading.local()
        self.QQ_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
        self._load_live_snapshot()

    def _session(self) -> requests.Session:
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.trust_env = False
            s.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "Referer": "https://gu.qq.com/",
            })
            adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
            s.mount("http://", adapter)
            s.mount("https://", adapter)
            self._local.session = s
        return s

    @staticmethod
    def _is_trading() -> bool:
        now = now_cn()
        if now.weekday() >= 5:
            return False
        t = now.time()
        return (dtime(9, 25) <= t <= dtime(11, 35)) or (dtime(12, 55) <= t <= dtime(15, 10))

    def _fetch_quote_meta_batch(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        """批量查询腾讯简化快照一次补齐中文名/现价/昨收/涨跌幅/最低价/成交额(亿)/流通市值(亿)，带60s内存缓存"""
        out: Dict[str, Dict[str, Any]] = {}
        clean = [_norm_code(c) for c in codes if _norm_code(c)]
        now = time.time()
        missing: List[str] = []
        for c in clean:
            cached = self._quote_meta_cache.get(c)
            if cached and (now - cached[0]) < 60.0:
                out[c] = cached[1]
            else:
                missing.append(c)
        for idx in range(0, len(missing), 40):
            chunk = missing[idx:idx + 40]
            syms = ",".join(_full_symbol(c) for c in chunk)
            url = f"http://qt.gtimg.cn/q={syms}"
            try:
                with throttled_request(url) as probe:
                    resp = self._session().get(url, timeout=4)
                    if resp.status_code >= 400:
                        probe.mark_error(f"HTTP {resp.status_code}")
                        continue
                resp.encoding = "gbk"
                for line in resp.text.strip().split(";"):
                    if "~" not in line:
                        continue
                    parts = line.split("~")
                    if len(parts) > 44:
                        c = _norm_code(parts[2])
                        if not c:
                            continue
                        nm = str(parts[1]).strip() if parts[1] else ""
                        p_val = _f(parts[3])
                        pc_val = _f(parts[4])
                        open_val = _f(parts[5])
                        pct_val = _f(parts[32])
                        high_val = _f(parts[33])
                        low_val = _f(parts[34])
                        vol_shou = _f(parts[36])
                        amt_wan = _f(parts[37])
                        f_yi = _f(parts[44])
                        entry = {
                            "name": nm or None,
                            "price": p_val,
                            "prev_close": pc_val,
                            "open": open_val,
                            "high": high_val,
                            "pct": round(float(pct_val), 2) if pct_val is not None else None,
                            "low": low_val,
                            "volume": round(float(vol_shou) * 100.0, 2) if vol_shou is not None else None,
                            "amount": round(float(amt_wan) * 10000.0, 2) if amt_wan is not None else None,
                            "amount_yi": round(float(amt_wan) / 10000.0, 2) if amt_wan is not None else None,
                            "float_yi": round(f_yi, 1) if (f_yi is not None and f_yi > 0) else None,
                        }
                        self._quote_meta_cache[c] = (now, entry)
                        out[c] = entry
                        if nm:
                            with _NAME_CACHE_LOCK:
                                _NAME_CACHE[c] = nm
                if len(self._quote_meta_cache) > 1500:
                    oldest_q = sorted(self._quote_meta_cache.items(), key=lambda kv: kv[1][0])[:300]
                    for k_old, _ in oldest_q:
                        self._quote_meta_cache.pop(k_old, None)
            except CircuitOpenError as e:
                logger.debug(f"atlas batch quote circuit open: {e}")
                break
            except Exception as e:
                logger.debug(f"atlas batch quote failed: {e}")
        return out

    def _fetch_float_yi_batch(self, codes: List[str]) -> Dict[str, float]:
        """兼容接口: 批量返回流通市值(亿元)"""
        meta = self._fetch_quote_meta_batch(codes)
        return {c: float(v["float_yi"]) for c, v in meta.items() if v.get("float_yi") is not None}

    def _fetch_minute(self, full_sym: str) -> Tuple[List[str], Optional[float]]:
        """复用轻量 1 分钟分时抓取用于识别领先指数拐点的先手启动时间"""
        try:
            with throttled_request(self.QQ_MINUTE_URL) as probe:
                resp = self._session().get(self.QQ_MINUTE_URL, params={"code": full_sym}, timeout=2.5)
                if resp.status_code >= 400:
                    probe.mark_error(f"HTTP {resp.status_code}")
                    return [], None
            if resp.status_code == 200:
                node = (resp.json().get("data") or {}).get(full_sym) or {}
                mnode = node.get("data") or {}
                rows = mnode.get("data") or []
                qt = (node.get("qt") or {}).get(full_sym) or []
                pc = _f(qt[4]) if len(qt) > 4 else None
                if rows:
                    return rows, pc
        except Exception:
            pass
        return [], None

    def _get_name_map(self) -> Dict[str, str]:
        with _NAME_CACHE_LOCK:
            if len(_NAME_CACHE) >= 80:
                return dict(_NAME_CACHE)
        names: Dict[str, str] = {}
        if self.data_fetcher is not None:
            try:
                for row in self.data_fetcher.get_stock_list():
                    c = _norm_code(row.get("code"))
                    n = str(row.get("name") or "").strip()
                    if c and n:
                        names[c] = n
            except Exception:
                pass
        with _NAME_CACHE_LOCK:
            _NAME_CACHE.update(names)
            return dict(_NAME_CACHE)

    @staticmethod
    def _scale_candidate_prices(cand: Dict[str, Any], ratio: float) -> None:
        """将后复权空间算出的展示价位按比例折算回当前真实不复权价"""
        if not cand or not math.isfinite(ratio) or ratio <= 0 or abs(ratio - 1.0) <= 1e-4:
            return
        if cand.get("price") is not None:
            cand["price"] = round(float(cand["price"]) * ratio, 2)
        if isinstance(cand.get("dip_zone"), list) and len(cand["dip_zone"]) == 2:
            cand["dip_zone"] = [
                round(float(cand["dip_zone"][0]) * ratio, 2),
                round(float(cand["dip_zone"][1]) * ratio, 2),
            ]
        if cand.get("defense_price") is not None:
            cand["defense_price"] = round(float(cand["defense_price"]) * ratio, 2)
        if isinstance(cand.get("mini_kline"), list):
            for mk in cand["mini_kline"]:
                if isinstance(mk, dict):
                    for f_k in ("open", "high", "low", "close", "bbi"):
                        if mk.get(f_k) is not None:
                            mk[f_k] = round(float(mk[f_k]) * ratio, 2)

    @staticmethod
    def _build_live_kline_from_panel(
        bundle: Optional[Dict[str, Any]],
        code: str,
        quote_meta: Optional[Dict[str, Any]],
        today_str: str,
    ) -> Optional[Tuple[pd.DataFrame, float]]:
        """
        优先利用本地 factor_panel.npz 历史日K + 腾讯实时快照零网络合成近80日K线，
        避免冷启动对 40 只股逐个发起腾讯前复权日K请求引发限流/501断连；
        遇到面板过期(>7天)、缺失或除权跳变(>12%)时返回 None 回退网络抓 K 线。
        """
        if not bundle:
            return None
        code_map = bundle.get("code_to_idx") or {}
        j = code_map.get(code)
        if j is None:
            return None
        dates = bundle.get("dates") or []
        if not dates:
            return None
        last_date = str(dates[-1])[:10]
        try:
            gap_days = (datetime.strptime(today_str, "%Y-%m-%d") - datetime.strptime(last_date, "%Y-%m-%d")).days
        except ValueError:
            return None
        if gap_days > 7 or gap_days < -1:
            return None

        t_end = len(dates) - 1
        t_start = max(0, t_end - 78)
        df_hist = pd.DataFrame({
            "date": dates[t_start:t_end + 1],
            "open": bundle["O"][t_start:t_end + 1, j],
            "high": bundle["H"][t_start:t_end + 1, j],
            "low": bundle["L"][t_start:t_end + 1, j],
            "close": bundle["C"][t_start:t_end + 1, j],
            "volume": bundle["V"][t_start:t_end + 1, j],
            "amount": bundle["A"][t_start:t_end + 1, j],
        }).dropna(subset=["open", "high", "low", "close", "volume"]).reset_index(drop=True)
        if len(df_hist) < 25:
            return None

        c_last = float(df_hist["close"].iloc[-1])
        if not (math.isfinite(c_last) and c_last > 0):
            return None
        RC = bundle.get("RC")
        rc_last = float(RC[t_end, j]) if RC is not None and math.isfinite(float(RC[t_end, j])) else None

        if last_date == today_str:
            ratio = (rc_last / c_last) if (rc_last and rc_last > 0) else 1.0
            return df_hist, ratio

        if last_date > today_str:
            return None
        # 若本地面板与目标交易日之间存在缺失交易日（如随仓种子包滞后），严禁跨缺口硬拼当日行情，必须回退网络抓完整日K
        if _missing_cn_trading_days(last_date, today_str) > 0:
            return None
        if not quote_meta:
            return None
        p_now = _f(quote_meta.get("price"))
        pc_now = _f(quote_meta.get("prev_close"))
        o_now = _f(quote_meta.get("open"))
        h_now = _f(quote_meta.get("high"))
        l_now = _f(quote_meta.get("low"))
        v_now = _f(quote_meta.get("volume"))
        a_now = _f(quote_meta.get("amount"))
        if not (p_now and p_now > 0 and pc_now and pc_now > 0 and o_now and o_now > 0 and h_now and h_now > 0 and l_now and l_now > 0):
            return None
        if v_now is None or v_now <= 0:
            return None
        if rc_last is not None and rc_last > 0:
            if abs(pc_now / rc_last - 1.0) > 0.12:
                return None

        hfq_mult = c_last / pc_now
        if not (0.01 <= hfq_mult <= 1000.0):
            return None
        vol_today = v_now
        if code.startswith(("688", "689")):
            v_prev = float(df_hist["volume"].iloc[-1])
            if v_prev > 0 and vol_today / v_prev > 20.0:
                vol_today = vol_today / 100.0

        today_row = pd.DataFrame([{
            "date": today_str,
            "open": o_now * hfq_mult,
            "high": h_now * hfq_mult,
            "low": l_now * hfq_mult,
            "close": p_now * hfq_mult,
            "volume": vol_today,
            "amount": a_now if (a_now is not None and a_now > 0) else 0.0,
        }])
        df_full = pd.concat([df_hist, today_row], ignore_index=True)
        return df_full, 1.0 / hfq_mult

    def _compute_live(self) -> Dict[str, Any]:
        with ThreadPoolExecutor(max_workers=3) as ex_pre:
            fut_mkt = ex_pre.submit(detect_market_rebound_window, self.index_engine, self.resonance_engine, None)
            fut_intra = ex_pre.submit(self.intraday_engine.build_intraday) if self.intraday_engine is not None else None
            fut_bt = ex_pre.submit(compute_atlas_pit_backtest, self.panel_path)
            market_ctx = fut_mkt.result()
            intraday = None
            if fut_intra is not None:
                try:
                    intraday = fut_intra.result()
                except Exception as e:
                    logger.warning(f"atlas intraday fetch failed: {e}")
            bt = fut_bt.result()

        th = (intraday or {}).get("themes") or {}
        boards: List[Dict[str, Any]] = list(th.get("main_attack") or [])
        if len(boards) < 6:
            seen_names = {b.get("name") for b in boards}
            for row in (th.get("industry_inflow") or []):
                nm = row.get("name")
                if nm and nm not in seen_names and (row.get("net_yi") or 0) > 0:
                    boards.append(row)
                    seen_names.add(nm)
                    if len(boards) >= 6:
                        break
        boards = boards[:6]

        merged_pool: Dict[str, Dict[str, Any]] = {}
        if self.rebound_picks_engine is not None and boards:
            codes_to_fetch = [b.get("code") for b in boards if b.get("code")]
            raw_by_code: Dict[str, List[Dict[str, Any]]] = {}
            if codes_to_fetch:
                with ThreadPoolExecutor(max_workers=min(6, len(codes_to_fetch))) as ex:
                    futs = {c: ex.submit(self.rebound_picks_engine._fetch_board_stocks, c, 120) for c in codes_to_fetch}
                    for c, fut in futs.items():
                        try:
                            raw_by_code[c] = fut.result()
                        except Exception:
                            raw_by_code[c] = []
            for rank_i, b in enumerate(boards):
                bname = str(b.get("name") or "")
                for row in raw_by_code.get(b.get("code") or "", []):
                    parsed = _parse_board_row(row)
                    if not parsed:
                        continue
                    code, name, price, pct, amt_yi, _, float_yi = parsed
                    if (pct is not None and pct < 0.5) or (amt_yi is not None and amt_yi < PREFILTER_MIN_AMOUNT_YI):
                        continue
                    if float_yi is not None and float_yi < PREFILTER_MIN_FLOAT_YI:
                        continue
                    prev = merged_pool.get(code)
                    if prev is None or (amt_yi or 0.0) > (prev.get("amount_yi") or 0.0):
                        merged_pool[code] = {
                            "code": code, "name": name, "board_name": bname, "board_rank": rank_i,
                            "price": price, "pct": pct, "amount_yi": amt_yi, "float_yi": float_yi,
                        }

        if self.data_fetcher is not None:
            try:
                active = self.data_fetcher.get_stock_list() or []
                for row in active[:80]:
                    if row.get("is_demo"):
                        continue
                    code = _norm_code(row.get("code"))
                    name = str(row.get("name") or "").strip()
                    if not code or not name or "ST" in name.upper() or "退" in name:
                        continue
                    pct = _f(row.get("change_pct"))
                    amt_raw = _f(row.get("amount"))
                    amt_yi = round(amt_raw / 1e8, 2) if amt_raw is not None else None
                    if (pct is not None and pct < 0.8) or (amt_yi is not None and amt_yi < PREFILTER_MIN_AMOUNT_YI):
                        continue
                    if code not in merged_pool:
                        merged_pool[code] = {
                            "code": code, "name": name,
                            "board_name": str(row.get("industry") or "高成交主线"),
                            "board_rank": 6,
                            "price": _f(row.get("price")), "pct": pct,
                            "amount_yi": amt_yi, "float_yi": None,
                        }
            except Exception as e:
                logger.warning(f"atlas stock list fallback failed: {e}")

        missing_f = [c for c, info in merged_pool.items() if info.get("float_yi") is None]
        if missing_f:
            f_map = self._fetch_float_yi_batch(missing_f)
            for c, f_yi in f_map.items():
                if c in merged_pool:
                    merged_pool[c]["float_yi"] = f_yi

        shortlist = [
            info for info in merged_pool.values()
            if (info.get("float_yi") is None or info["float_yi"] >= PREFILTER_MIN_FLOAT_YI)
            and (info.get("amount_yi") is None or info["amount_yi"] >= PREFILTER_MIN_AMOUNT_YI)
        ]
        shortlist.sort(key=lambda x: (x.get("board_rank", 6), -(x.get("amount_yi") or 0.0)))
        shortlist = shortlist[:MAX_DEEP_FETCH_STOCKS]

        now_live_dt = now_cn()
        today_str = _effective_live_trade_date(now_live_dt)
        bundle_meta = _load_panel_matrix_cached(self.panel_path)
        panel_asof = (bundle_meta or {}).get("panel_asof_date")
        expected_completed = str(latest_completed_cn_trade_date(now_live_dt))
        panel_lag_days = (
            _missing_cn_trading_days(panel_asof, expected_completed)
            + (1 if panel_asof and panel_asof < expected_completed else 0)
            if panel_asof else 999
        )
        panel_stale = bool(panel_lag_days > 2)
        quote_meta_map = self._fetch_quote_meta_batch([info["code"] for info in shortlist]) if shortlist else {}

        kline_map: Dict[str, pd.DataFrame] = {}
        disp_ratio_map: Dict[str, float] = {}
        net_fallback_codes: List[str] = []
        for info in shortlist:
            c = info["code"]
            qm = quote_meta_map.get(c)
            if qm:
                if qm.get("float_yi") is not None and info.get("float_yi") is None:
                    info["float_yi"] = qm["float_yi"]
                if qm.get("amount_yi") is not None:
                    info["amount_yi"] = qm["amount_yi"]
            synth = self._build_live_kline_from_panel(bundle_meta, c, qm, today_str)
            if synth is not None:
                kline_map[c], disp_ratio_map[c] = synth
            else:
                net_fallback_codes.append(c)

        if self.data_fetcher is not None and net_fallback_codes:
            with ThreadPoolExecutor(max_workers=4) as ex:
                futs = {c: ex.submit(self.data_fetcher.get_kline, c, "daily", 80) for c in net_fallback_codes}
                for code, fut in futs.items():
                    try:
                        kline_map[code] = fut.result()
                    except Exception:
                        kline_map[code] = pd.DataFrame()

        idx_min_map: Dict[str, List[str]] = {}
        idx_prev_map: Dict[str, Optional[float]] = {}
        with ThreadPoolExecutor(max_workers=3) as ex:
            f_idx = {s: ex.submit(self._fetch_minute, s) for s in ("sh000001", "sz399006", "sh000852")}
            for s, fut in f_idx.items():
                rows, pc = fut.result()
                idx_min_map[s] = rows
                idx_prev_map[s] = pc
        idx_timing = detect_index_resonance_time(idx_min_map, idx_prev_map)
        idx_turn = idx_timing.get("turn_time")

        timing_map: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=5) as ex:
            fut_wl = ex.submit(self._build_divergence_watchlist, "live", market_ctx)
            f_min = {info["code"]: ex.submit(self._fetch_minute, _full_symbol(info["code"])) for info in shortlist[:15]}
            for code, fut in f_min.items():
                rows, pc = fut.result()
                if rows:
                    timing_map[code] = detect_stock_launch_time(rows, pc, idx_turn)
            wl_items, wl_broken = fut_wl.result()

        candidates: List[Dict[str, Any]] = []
        for info in shortlist:
            df = kline_map.get(info["code"])
            if df is None or df.empty:
                continue
            cand = score_atlas_candidate(info, df, market_ctx, timing=timing_map.get(info["code"]))
            if cand is not None:
                ratio = disp_ratio_map.get(info["code"])
                if ratio is not None:
                    self._scale_candidate_prices(cand, ratio)
                candidates.append(cand)

        _apply_sector_resonance_bonus(candidates)
        candidates.sort(key=lambda x: (-x["score"], -(x.get("amount_yi") or 0.0)))
        sectors_out = [
            {
                "name": b.get("name", ""),
                "pct": b.get("pct"),
                "net_yi": b.get("net_yi"),
                "attack_score": b.get("attack_score"),
                "leader_name": b.get("leader_name", ""),
                "zt_count": b.get("zt_count", 0),
            }
            for b in boards
        ]
        now_dt = now_cn()
        return {
            "mode": "live",
            "target_date": today_str,
            "updated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "panel_asof_date": panel_asof,
            "panel_source": (bundle_meta or {}).get("panel_source"),
            "panel_stale": panel_stale,
            "panel_lag_trading_days": panel_lag_days if panel_asof else None,
            "live_kline_fallback_count": len(net_fallback_codes),
            "index_turn_time": idx_turn,
            "market_context": market_ctx,
            "sectors": sectors_out,
            "pool": candidates,
            "watchlist_pool": wl_items,
            "watchlist_broken_base": wl_broken,
            "backtest": bt,
            "disclaimer": "共振攻击图谱为多维客观规则筛选与形态结构描述，不构成未来涨跌承诺或投资建议；请结合分歧承接与结构防守严格风控。",
        }

    def _build_divergence_watchlist(
        self,
        mode: str,
        market_ctx: Dict[str, Any],
        cutoff_date: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        起爆后分歧低吸监控池:
        回看近 1~3 个已完成交易日触发过 4 种起爆图谱(1-1/2-2/REVERSAL/BREAKOUT)的高容量标的,
        对照今日实时(或历史 cutoff_date 当日)价格, 严格剔除跌破结构防守线者。
        """
        bundle = _load_panel_matrix_cached(self.panel_path)
        if not bundle:
            return [], 0
        dates = bundle["dates"]
        codes = bundle["codes"]
        O_full, H_full, L_full, C_full = bundle["O"], bundle["H"], bundle["L"], bundle["C"]
        V_full, A_full, RC_full = bundle["V"], bundle["A"], bundle["RC"]

        if mode == "history" and cutoff_date:
            valid_idx = [idx for idx, d in enumerate(dates) if d <= cutoff_date]
            if len(valid_idx) < 35:
                return [], 0
            t_eval = valid_idx[-1]
            trig_indices = [t_eval - k for k in (1, 2, 3) if t_eval - k >= 26]
        else:
            now_dt = now_cn()
            today_str = _effective_live_trade_date(now_dt)
            completed_idx = [idx for idx, d in enumerate(dates) if d <= today_str]
            if is_cn_trading_day(now_dt.date()):
                completed_idx = [idx for idx, d in enumerate(dates) if d < today_str]
            if len(completed_idx) < 35:
                return [], 0
            t_eval = completed_idx[-1]
            expected_completed = str(latest_completed_cn_trade_date(now_dt))
            lag_days = _missing_cn_trading_days(dates[t_eval], expected_completed) + (1 if dates[t_eval] < expected_completed else 0)
            # 面板严重滞后（>2 个交易日，例如随仓旧种子包未更新）时，严禁把一两周前的陈旧起爆股充当近1~3日监控池
            if lag_days > 2:
                return [], 0
            # 盘中/盘后实时监控池严格使用已完成收盘日作为近1~3日起爆锚点
            trig_indices = [t_eval - k for k in (0, 1, 2) if t_eval - k >= 26]
        if not trig_indices:
            return [], 0

        min_start = max(0, min(trig_indices) - 39)
        max_end = t_eval + 1
        sub_dates = dates[min_start:max_end]
        O = O_full[min_start:max_end]
        H = H_full[min_start:max_end]
        L = L_full[min_start:max_end]
        C = C_full[min_start:max_end]
        V = V_full[min_start:max_end]
        A = A_full[min_start:max_end]
        RC = RC_full[min_start:max_end] if RC_full is not None else None

        rel_eval = t_eval - min_start
        name_map = self._get_name_map()
        seen_codes = set()
        raw_hits: List[Dict[str, Any]] = []

        # 按起爆日从近到远扫描(优先保留最近一次起爆)
        for day_lag_idx, t_trig in enumerate(trig_indices):
            rel_t = t_trig - min_start
            if rel_t < 25:
                continue
            cand_indices: List[Tuple[int, float]] = []
            for j, code in enumerate(codes):
                if not code or code in seen_codes:
                    continue
                c_t = float(C[rel_t, j])
                c_y = float(C[rel_t - 1, j])
                a_t = float(A[rel_t, j])
                if not (math.isfinite(c_t) and math.isfinite(c_y) and math.isfinite(a_t) and c_t > 0 and c_y > 0):
                    continue
                amt_yi = a_t / 1e8
                if code.startswith(("688", "689")) and amt_yi > 100.0:
                    amt_yi /= 100.0
                pct_t = (c_t / c_y - 1.0) * 100.0
                if pct_t >= 2.0 and amt_yi >= PREFILTER_MIN_AMOUNT_YI and _quick_attack_prefilter(bundle, t_trig, j):
                    cand_indices.append((j, amt_yi))
            cand_indices.sort(key=lambda x: -x[1])

            for j, trig_amt_yi in cand_indices[:90]:
                code = codes[j]
                if code in seen_codes:
                    continue
                s0 = max(0, rel_t - 39)
                df_trig = pd.DataFrame({
                    "date": sub_dates[s0:rel_t + 1],
                    "open": O[s0:rel_t + 1, j],
                    "high": H[s0:rel_t + 1, j],
                    "low": L[s0:rel_t + 1, j],
                    "close": C[s0:rel_t + 1, j],
                    "volume": V[s0:rel_t + 1, j],
                    "amount": A[s0:rel_t + 1, j],
                }).dropna(subset=["open", "high", "low", "close", "volume"]).reset_index(drop=True)
                if len(df_trig) < 25:
                    continue
                pat = detect_attack_patterns(df_trig, code=code)
                if not pat.get("primary_pattern"):
                    continue
                seen_codes.add(code)

                # 计算后复权 -> 不复权真实价格折算比例
                adj_trig = 1.0
                if RC is not None:
                    rc_t = float(RC[rel_t, j])
                    c_t = float(C[rel_t, j])
                    if math.isfinite(rc_t) and rc_t > 0 and c_t > 0:
                        adj_trig = rc_t / c_t
                if not (0.001 < adj_trig <= 10.0):
                    continue

                raw_hits.append({
                    "j": j,
                    "code": code,
                    "days_ago": day_lag_idx + 1,
                    "trigger_date": sub_dates[rel_t],
                    "trigger_amt_yi": round(trig_amt_yi, 2),
                    "trigger_pct": pat["pct_t"],
                    "primary_pattern": pat["primary_pattern"],
                    "primary_label": pat["primary_label"],
                    "matched_patterns": pat["matched_patterns"],
                    "pattern_score": pat["pattern_score"],
                    "dip_zone_hf": pat["dip_zone"],
                    "defense_hf": pat["defense_price"],
                    "close_trig_hf": pat["close_t"],
                    "adj_trig": adj_trig,
                })

        raw_hits.sort(key=lambda x: (x["days_ago"], -x["pattern_score"], -x["trigger_amt_yi"]))
        raw_hits = raw_hits[:80]
        if not raw_hits:
            return [], 0

        # 补齐实时行情/中文名/流通市值
        meta_map: Dict[str, Dict[str, Any]] = {}
        if self.data_fetcher is not None:
            meta_map = self._fetch_quote_meta_batch([h["code"] for h in raw_hits])

        sh_pct = None
        for idx_item in (market_ctx.get("indices") or []):
            if idx_item.get("symbol") == "sh000001":
                sh_pct = _f(idx_item.get("today_pct"))
                break

        watchlist: List[Dict[str, Any]] = []
        broken_count = 0

        for h in raw_hits:
            j = h["j"]
            code = h["code"]
            m = meta_map.get(code) or {}
            ind_group = self.data_fetcher.get_stock_industry(code) if self.data_fetcher is not None else "高成交主线"
            stock_name = m.get("name") or name_map.get(code) or f"标的{code}"

            if mode == "live":
                price_now = _f(m.get("price"))
                low_now = _f(m.get("low")) or price_now
                pct_now = _f(m.get("pct"))
                amt_now_yi = _f(m.get("amount_yi")) or h["trigger_amt_yi"]
                float_yi = _f(m.get("float_yi"))
                if price_now is None or price_now <= 0:
                    continue
                adj = h["adj_trig"]
                prev_c_live = _f(m.get("prev_close"))
                trig_close_tmp = h["close_trig_hf"] * adj
                # 若昨日起爆后今日发生大幅除权分红(昨收与触发日不复权收盘差距 > 12%), 改用实时昨收与后复权收盘推算当日基准比例
                if h["days_ago"] == 1 and prev_c_live and prev_c_live > 0 and trig_close_tmp > 0 and abs(prev_c_live / trig_close_tmp - 1.0) > 0.12 and h["close_trig_hf"] > 0:
                    adj = prev_c_live / h["close_trig_hf"]
                dip_disp = [round(h["dip_zone_hf"][0] * adj, 2), round(h["dip_zone_hf"][1] * adj, 2)]
                def_disp = round(h["defense_hf"] * adj, 2)
                trig_close_disp = h["close_trig_hf"] * adj
                zone = classify_watchlist_zone(price_now, low_now, pct_now, dip_disp, def_disp)
                if zone is None:
                    broken_count += 1
                    continue
                since_pct = round((price_now / trig_close_disp - 1.0) * 100.0, 2) if trig_close_disp > 0 else None
            else:
                # 历史模式下统一在后复权空间评估破位与安全垫, 展示价按评估日不复权系数还原
                c_eval_hf = float(C[rel_eval, j])
                c_prev_hf = float(C[rel_eval - 1, j])
                l_eval_hf = float(L[rel_eval, j])
                a_eval = float(A[rel_eval, j])
                if not (math.isfinite(c_eval_hf) and math.isfinite(c_prev_hf) and c_eval_hf > 0 and c_prev_hf > 0):
                    continue
                pct_now = round((c_eval_hf / c_prev_hf - 1.0) * 100.0, 2)
                amt_now_yi = (a_eval / 1e8) if math.isfinite(a_eval) else h["trigger_amt_yi"]
                if code.startswith(("688", "689")) and amt_now_yi > 100.0:
                    amt_now_yi /= 100.0
                amt_now_yi = round(amt_now_yi, 2)

                zone = classify_watchlist_zone(c_eval_hf, l_eval_hf, pct_now, h["dip_zone_hf"], h["defense_hf"])
                if zone is None:
                    broken_count += 1
                    continue
                adj_end = h["adj_trig"]
                if RC is not None and math.isfinite(float(RC[rel_eval, j])) and float(RC[rel_eval, j]) > 0:
                    adj_end = float(RC[rel_eval, j]) / c_eval_hf
                price_now = round(c_eval_hf * adj_end, 2)
                dip_disp = [round(h["dip_zone_hf"][0] * adj_end, 2), round(h["dip_zone_hf"][1] * adj_end, 2)]
                def_disp = round(h["defense_hf"] * adj_end, 2)
                since_pct = round((c_eval_hf / h["close_trig_hf"] - 1.0) * 100.0, 2) if h["close_trig_hf"] > 0 else None

                float_yi = None
                f_now = _f(m.get("float_yi"))
                p_now_live = _f(m.get("price"))
                if f_now is not None:
                    if p_now_live and p_now_live > 0:
                        float_yi = round(f_now * (price_now / p_now_live), 1)
                    else:
                        float_yi = f_now

            excess_sh = round(float(pct_now) - float(sh_pct), 2) if (pct_now is not None and sh_pct is not None) else None
            watchlist.append({
                "code": code,
                "name": stock_name,
                "board_name": ind_group if ind_group != "主板" else "高容量主线",
                "days_ago": int(h["days_ago"]),
                "trigger_date": h["trigger_date"],
                "trigger_pct": float(h["trigger_pct"]),
                "primary_pattern": h["primary_pattern"],
                "primary_label": h["primary_label"],
                "matched_patterns": h["matched_patterns"],
                "pattern_score": float(h["pattern_score"]),
                "price": round(float(price_now), 2),
                "pct": round(float(pct_now), 2) if pct_now is not None else None,
                "since_trigger_pct": since_pct,
                "excess_vs_sh_pct": excess_sh,
                "amount_yi": round(float(amt_now_yi), 2),
                "float_yi": _r(float_yi, 1),
                "dip_zone": dip_disp,
                "defense_price": float(def_disp),
                "zone_code": zone["zone_code"],
                "zone_label": zone["zone_label"],
                "zone_hint": zone["zone_hint"],
                "dist_to_defense_pct": zone["dist_to_defense_pct"],
            })

        watchlist.sort(key=lambda x: (WATCHLIST_ZONE_ORDER.get(x["zone_code"], 9), -x["pattern_score"], -(x.get("amount_yi") or 0.0)))
        return watchlist, int(broken_count)

    def _compute_history(self, target_date: str) -> Dict[str, Any]:
        """历史交易日点时间零前视复盘: 严格按 <= target_date 截断指数与活跃股面板重算 1-1/2-2 图谱"""
        cutoff = str(target_date).strip()[:10]
        market_ctx = detect_market_rebound_window(self.index_engine, resonance_engine=None, target_date=cutoff)
        bt = compute_atlas_pit_backtest(self.panel_path)

        empty_res = {
            "mode": "history",
            "target_date": cutoff,
            "updated_at": cutoff,
            "index_turn_time": None,
            "market_context": market_ctx,
            "sectors": [],
            "pool": [],
            "backtest": bt,
            "history_note": f"历史复盘模式已严格截断至 {cutoff} 收盘，基于本地活跃股面板日K与当日成交额重算；流通市值为当前流通股本×历史收盘价近似估算（无盘中分时先手数据）。",
            "disclaimer": "历史复盘为严格点时间(Point-in-Time)规则重演，用于验证方法论逻辑，不代表未来收益保证。",
        }
        bundle = _load_panel_matrix_cached(self.panel_path)
        if not bundle:
            return empty_res

        dates = bundle["dates"]
        codes = bundle["codes"]
        valid_idx = [idx for idx, d in enumerate(dates) if d <= cutoff]
        if len(valid_idx) < 30:
            return empty_res
        t_end = valid_idx[-1]
        t_start = max(0, t_end - 79)
        sub_dates = dates[t_start:t_end + 1]
        O = bundle["O"][t_start:t_end + 1]
        H = bundle["H"][t_start:t_end + 1]
        L = bundle["L"][t_start:t_end + 1]
        C = bundle["C"][t_start:t_end + 1]
        V = bundle["V"][t_start:t_end + 1]
        A = bundle["A"][t_start:t_end + 1]
        RC = bundle["RC"][t_start:t_end + 1] if bundle["RC"] is not None else None

        name_map = self._get_name_map()
        last_i = len(sub_dates) - 1
        hist_rows: List[Tuple[int, int, float, float, Optional[float]]] = []
        for j in range(len(codes)):
            c_t = float(C[last_i, j])
            c_y = float(C[last_i - 1, j])
            a_t = float(A[last_i, j])
            if not (math.isfinite(c_t) and math.isfinite(c_y) and math.isfinite(a_t) and c_t > 0 and c_y > 0):
                continue
            code = codes[j]
            amt_yi = a_t / 1e8
            # 修正 factor_panel.npz 中科创板(688/689)成交量手/股混用导致的 100 倍成交额放大偏差
            if code.startswith(("688", "689")) and amt_yi > 100.0:
                amt_yi /= 100.0
            pct_t = (c_t / c_y - 1.0) * 100.0
            raw_c = float(RC[last_i, j]) if RC is not None and math.isfinite(float(RC[last_i, j])) else None
            is_pat_cand = 1 if _quick_attack_prefilter(bundle, t_end, j) else 0
            if amt_yi >= PREFILTER_MIN_AMOUNT_YI and (pct_t >= 0.8 or is_pat_cand == 1):
                hist_rows.append((is_pat_cand, j, amt_yi, pct_t, raw_c))
        # 优先保留通过 4 图谱矩阵初筛的标的，再按成交额降序补足至 60 只调用精细 IndicatorEngine
        hist_rows.sort(key=lambda x: (-x[0], -x[2]))

        raw_map: Dict[str, Optional[float]] = {}
        scored: List[Dict[str, Any]] = []
        for _, j, amt_yi, _, raw_c in hist_rows[:60]:
            df_j = pd.DataFrame({
                "date": sub_dates,
                "open": O[:, j],
                "high": H[:, j],
                "low": L[:, j],
                "close": C[:, j],
                "volume": V[:, j],
                "amount": A[:, j],
            }).dropna(subset=["open", "high", "low", "close", "volume"]).reset_index(drop=True)
            if len(df_j) < 25:
                continue
            code = codes[j]
            ind_group = self.data_fetcher.get_stock_industry(code) if self.data_fetcher is not None else "高成交主线"
            stock_name = name_map.get(code) or f"标的{code}"
            info = {
                "code": code,
                "name": stock_name,
                "board_name": ind_group if ind_group != "主板" else "高容量主线",
                "board_rank": 1,
                "amount_yi": round(amt_yi, 2),
                "float_yi": None,
            }
            cand = score_atlas_candidate(info, df_j, market_ctx, timing=None)
            if cand is not None:
                # 历史复盘统一将后复权展示价位折算为当日不复权真实价，与同页 watchlist_pool 保持一致量纲
                hfq_last = float(df_j["close"].iloc[-1])
                if raw_c is not None and np.isfinite(raw_c) and raw_c > 0 and hfq_last > 0:
                    ratio = float(raw_c) / hfq_last
                    self._scale_candidate_prices(cand, ratio)
                scored.append(cand)
                raw_map[code] = raw_c

        # 优先保留命中了攻击图谱的标的, 不足 80 只再用高分非图谱标的补足
        pattern_hits = [c for c in scored if c.get("matched_patterns")]
        others = [c for c in scored if not c.get("matched_patterns")]
        pattern_hits.sort(key=lambda x: (-x["score"], -(x.get("amount_yi") or 0.0)))
        others.sort(key=lambda x: (-x["score"], -(x.get("amount_yi") or 0.0)))
        candidates = (pattern_hits + others[:max(0, 80 - len(pattern_hits))])[:80]

        # 批量补齐中文名与基于历史不复权价的近似流通市值 (仅在实盘环境运行, 离线单测失败优雅跳过)
        if candidates and self.data_fetcher is not None:
            meta_map = self._fetch_quote_meta_batch([c["code"] for c in candidates])
            for c in candidates:
                m = meta_map.get(c["code"])
                if not m:
                    continue
                if m.get("name"):
                    c["name"] = m["name"]
                if m.get("float_yi") is not None:
                    f_now = m["float_yi"]
                    p_now = m.get("price")
                    rc_hist = raw_map.get(c["code"])
                    if p_now and p_now > 0 and rc_hist and rc_hist > 0:
                        c["float_yi"] = round(float(f_now) * (float(rc_hist) / float(p_now)), 1)
                    else:
                        c["float_yi"] = f_now

        _apply_sector_resonance_bonus(candidates)
        candidates.sort(key=lambda x: (-x["score"], -(x.get("amount_yi") or 0.0)))
        sec_counts: Dict[str, int] = {}
        for c in candidates:
            sec_counts[c["board_name"]] = sec_counts.get(c["board_name"], 0) + 1
        sectors_out = [{"name": k, "pct": None, "net_yi": None, "attack_score": v * 15}
                       for k, v in sorted(sec_counts.items(), key=lambda x: -x[1])[:6]]

        wl_items, wl_broken = self._build_divergence_watchlist(mode="history", market_ctx=market_ctx, cutoff_date=sub_dates[-1])
        empty_res["target_date"] = sub_dates[-1]
        empty_res["panel_asof_date"] = bundle.get("panel_asof_date")
        empty_res["panel_source"] = bundle.get("panel_source")
        empty_res["sectors"] = sectors_out
        empty_res["pool"] = candidates
        empty_res["watchlist_pool"] = wl_items
        empty_res["watchlist_broken_base"] = wl_broken
        return empty_res

    def _current_panel_sig(self) -> str:
        resolved = _resolve_panel_path(self.panel_path)
        if not resolved:
            return "none"
        try:
            return f"{os.path.basename(resolved)}:{os.path.getmtime(resolved):.3f}"
        except OSError:
            return "none"

    def _history_snapshot_path(self, cutoff: str) -> str:
        safe_date = re.sub(r"[^0-9\-]", "", str(cutoff))[:10]
        return os.path.join(self.snapshot_dir, f"{safe_date}.json")

    def _load_history_snapshot(self, cutoff: str) -> Optional[Dict[str, Any]]:
        if not self.snapshot_dir:
            return None
        path = self._history_snapshot_path(cutoff)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                snap = json.load(fh)
            if not isinstance(snap, dict):
                return None
            if snap.get("_schema") != HISTORY_SNAPSHOT_SCHEMA:
                return None
            if snap.get("_panel_sig") != self._current_panel_sig():
                return None
            snap["backtest"] = compute_atlas_pit_backtest(self.panel_path)
            return snap
        except Exception as e:
            logger.debug("load atlas history snapshot failed (%s): %s", cutoff, e)
            return None

    def _save_history_snapshot(self, cutoff: str, base: Dict[str, Any]) -> None:
        if not self.snapshot_dir or not isinstance(base, dict) or not base.get("target_date"):
            return
        try:
            os.makedirs(self.snapshot_dir, exist_ok=True)
            to_save = {k: v for k, v in base.items() if k != "backtest"}
            to_save["_schema"] = HISTORY_SNAPSHOT_SCHEMA
            to_save["_panel_sig"] = self._current_panel_sig()
            path = self._history_snapshot_path(cutoff)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(to_save, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            logger.debug("save atlas history snapshot failed (%s): %s", cutoff, e)

    def _load_live_snapshot(self) -> None:
        """冷启动毫秒级恢复最近一次实时图谱快照，配合 SWR 实现重启秒开"""
        path = self.live_snapshot_path
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                snap = json.load(fh)
            if not isinstance(snap, dict):
                return
            if snap.get("_schema") != HISTORY_SNAPSHOT_SCHEMA:
                return
            saved_at = float(snap.get("_saved_at") or 0.0)
            if saved_at <= 0 or (time.time() - saved_at) > LIVE_SNAPSHOT_MAX_AGE_SEC:
                return
            if not isinstance(snap.get("market_context"), dict):
                return
            # 跨交易日陈旧快照（例如一周前的推荐数据）严禁作为冷启动实时缓存直接展示
            snap_date = str(snap.get("target_date") or "")[:10]
            eff_date = _effective_live_trade_date()
            if not snap_date or _missing_cn_trading_days(snap_date, eff_date) > 0 or snap_date < str(latest_completed_cn_trade_date()):
                return
            clean = {k: v for k, v in snap.items() if k not in ("_schema", "_saved_at")}
            clean["backtest"] = compute_atlas_pit_backtest(self.panel_path)
            with self._lock:
                self._live_cache = (saved_at, clean)
        except Exception as e:
            logger.debug("load atlas live snapshot failed: %s", e)

    def _save_live_snapshot(self, base: Dict[str, Any]) -> None:
        """将有效实时图谱原子落盘，供下次重启秒开使用"""
        path = self.live_snapshot_path
        if not path or not isinstance(base, dict) or base.get("mode") != "live":
            return
        if not (base.get("pool") or base.get("watchlist_pool")):
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            to_save = {k: v for k, v in base.items() if k != "backtest"}
            to_save["_schema"] = HISTORY_SNAPSHOT_SCHEMA
            to_save["_saved_at"] = time.time()
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(to_save, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            logger.debug("save atlas live snapshot failed: %s", e)

    def _trigger_background_live_refresh(self) -> None:
        """单飞(Single-Flight)后台异步刷新实时图谱，绝不阻塞当前 HTTP 请求"""
        with self._lock:
            if self._building:
                return
            self._building = True
            ev = threading.Event()
            self._build_event = ev

        def _worker() -> None:
            try:
                with request_priority("background"):
                    base = self._compute_live()
                with self._lock:
                    self._live_cache = (time.time(), base)
                self._save_live_snapshot(base)
                realtime_hub.publish("atlas", updated_at=base.get("updated_at"))
            except Exception as e:
                logger.warning("atlas background refresh failed: %s", e)
            finally:
                with self._lock:
                    self._building = False
                    if self._build_event is ev:
                        self._build_event = None
                ev.set()

        threading.Thread(target=_worker, daemon=True, name="atlas-swr-refresh").start()

    def build(
        self,
        force: bool = False,
        target_date: Optional[str] = None,
        min_float_yi: float = DEFAULT_MIN_FLOAT_YI,
        min_amount_yi: float = DEFAULT_MIN_AMOUNT_YI,
        pattern: str = "ALL",
    ) -> Dict[str, Any]:
        cutoff = str(target_date).strip()[:10] if target_date else None
        is_stale_refreshing = False
        if cutoff:
            base = None if force else self._history_cache.get(cutoff)
            if base is None and not force:
                base = self._load_history_snapshot(cutoff)
                if base is not None:
                    self._history_cache[cutoff] = base
            if base is None:
                base = self._compute_history(cutoff)
                self._history_cache[cutoff] = base
                self._save_history_snapshot(cutoff, base)
            while len(self._history_cache) > 30:
                self._history_cache.pop(next(iter(self._history_cache)), None)
        else:
            ttl = self.TTL_TRADING if self._is_trading() else self.TTL_OFFHOURS
            cached = self._live_cache
            if cached and not force and (time.time() - cached[0]) < ttl:
                base = cached[1]
            elif cached and not force:
                # SWR: 先毫秒级返回磁盘/内存旧快照，同时后台单飞静默刷新
                base = cached[1]
                is_stale_refreshing = True
                self._trigger_background_live_refresh()
            else:
                wait_ev: Optional[threading.Event] = None
                my_ev: Optional[threading.Event] = None
                with self._lock:
                    if self._building and self._build_event is not None:
                        wait_ev = self._build_event
                    else:
                        self._building = True
                        my_ev = threading.Event()
                        self._build_event = my_ev
                if wait_ev is not None:
                    wait_ev.wait(timeout=90.0)
                    cached_after = self._live_cache
                    if cached_after:
                        base = cached_after[1]
                    else:
                        base = self._compute_live()
                        with self._lock:
                            self._live_cache = (time.time(), base)
                        self._save_live_snapshot(base)
                else:
                    try:
                        base = self._compute_live()
                        with self._lock:
                            self._live_cache = (time.time(), base)
                        self._save_live_snapshot(base)
                    finally:
                        with self._lock:
                            self._building = False
                            if self._build_event is my_ev:
                                self._build_event = None
                        if my_ev is not None:
                            my_ev.set()

        pool = base.get("pool") or []
        pat_u = str(pattern or "ALL").upper()
        filtered: List[Dict[str, Any]] = []
        for c in pool:
            f_yi = c.get("float_yi")
            a_yi = c.get("amount_yi")
            if min_float_yi > 0 and f_yi is not None and f_yi < min_float_yi:
                continue
            if min_amount_yi > 0 and a_yi is not None and a_yi < min_amount_yi:
                continue
            if pat_u != "ALL":
                if pat_u not in (c.get("matched_patterns") or []):
                    continue
            else:
                if not (c.get("matched_patterns") or []) and c.get("score", 0) < 55:
                    continue
            filtered.append(c)

        strict_hits = [c for c in filtered if c.get("primary_pattern")]
        graph = build_atlas_graph(base["market_context"], base.get("sectors") or [], filtered)
        pat_counts = {p: sum(1 for c in filtered if p in (c.get("matched_patterns") or [])) for p in PATTERN_ORDER}

        # 监控池同样按流通市值 / 成交额 / 图谱类型做一致性过滤
        wl_pool = base.get("watchlist_pool") or []
        wl_filtered: List[Dict[str, Any]] = []
        for w in wl_pool:
            wf = w.get("float_yi")
            wa = w.get("amount_yi")
            if min_float_yi > 0 and wf is not None and wf < min_float_yi:
                continue
            if min_amount_yi > 0 and wa is not None and wa < min_amount_yi:
                continue
            if pat_u != "ALL" and pat_u not in (w.get("matched_patterns") or []):
                continue
            wl_filtered.append(w)
        zone_counts = {
            zc: sum(1 for w in wl_filtered if w.get("zone_code") == zc)
            for zc in ("in_dip_zone", "near_dip_zone", "strong_run", "near_defense")
        }

        return {
            "mode": base.get("mode", "live"),
            "target_date": base.get("target_date"),
            "updated_at": base.get("updated_at"),
            "is_stale_refreshing": bool(is_stale_refreshing),
            "panel_asof_date": base.get("panel_asof_date"),
            "panel_source": base.get("panel_source"),
            "index_turn_time": base.get("index_turn_time"),
            "history_note": base.get("history_note"),
            "market_context": base.get("market_context"),
            "sectors": base.get("sectors") or [],
            "filters": {
                "min_float_yi": float(min_float_yi),
                "min_amount_yi": float(min_amount_yi),
                "pattern": pat_u,
            },
            "summary": {
                "total": len(filtered),
                "strict_pattern_count": len(strict_hits),
                "pattern_counts": pat_counts,
            },
            "graph": graph,
            "candidates": filtered,
            "watchlist": {
                "total": len(wl_filtered),
                "broken_count": int(base.get("watchlist_broken_base") or 0),
                "zone_counts": zone_counts,
                "items": wl_filtered,
            },
            "backtest": base.get("backtest"),
            "disclaimer": base.get("disclaimer"),
        }

    def _get_cached_base(self, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """只读获取已就绪的图谱内存缓存，绝不触发网络抓取或阻塞"""
        with self._lock:
            if target_date:
                key = str(target_date).strip()[:10]
                cached = self._history_cache.get(key)
                return cached if isinstance(cached, dict) else None
            if self._live_cache and isinstance(self._live_cache[1], dict):
                return self._live_cache[1]
            return None

    def lookup_stock_atlas_context(self, code: str, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        从图谱内存缓存中非阻塞查询单只股票的图谱起爆日、分歧低吸区与结构防守线，
        供个股看板主图叠加与状态徽章展示。
        """
        norm = _norm_code(code)
        if not norm:
            return None
        base = self._get_cached_base(target_date)
        if not base:
            return None

        pick_pool = base.get("pool") if base.get("pool") is not None else (base.get("candidates") or [])
        pick_match = next((c for c in pick_pool if _norm_code(c.get("code")) == norm), None)
        wl_match = next((w for w in (base.get("watchlist_pool") or []) if _norm_code(w.get("code")) == norm), None)
        if not pick_match and not wl_match:
            return None

        src = wl_match or pick_match
        t_date = (wl_match or {}).get("trigger_date") or (
            base.get("target_date") if pick_match and pick_match.get("primary_pattern") else None
        )
        return {
            "in_picks": bool(pick_match),
            "in_watchlist": bool(wl_match),
            "target_date": base.get("target_date"),
            "primary_pattern": src.get("primary_pattern") or (pick_match or {}).get("primary_pattern"),
            "primary_label": src.get("primary_label") or (pick_match or {}).get("primary_label"),
            "trigger_date": t_date,
            "days_ago": (wl_match or {}).get("days_ago", 0 if pick_match and pick_match.get("primary_pattern") else None),
            "zone_code": (wl_match or {}).get("zone_code"),
            "zone_label": (wl_match or {}).get("zone_label"),
            "dip_zone": src.get("dip_zone") or (pick_match or {}).get("dip_zone"),
            "defense_price": src.get("defense_price") if src.get("defense_price") is not None else (pick_match or {}).get("defense_price"),
            "dist_to_defense_pct": (wl_match or {}).get("dist_to_defense_pct"),
            "board_name": src.get("board_name") or (pick_match or {}).get("board_name"),
            "score": (pick_match or {}).get("score"),
        }

    def get_focus_summary(self, target_date: Optional[str] = None, limit: int = 8) -> Dict[str, Any]:
        """
        非阻塞提取「明日重点」所需的图谱主攻方向与分歧低吸监控摘要。
        若图谱缓存尚未就绪，返回 {"available": False}。
        """
        base = self._get_cached_base(target_date)
        if not base:
            return {"available": False}
        mc = base.get("market_context") or {}
        sectors = [
            {
                "name": s.get("name"),
                "pct": s.get("pct"),
                "attack_score": s.get("attack_score"),
            }
            for s in (base.get("sectors") or [])[:3]
        ]
        wl_pool = list(base.get("watchlist_pool") or [])
        wl_pool.sort(key=lambda w: (
            0 if w.get("zone_code") == "in_dip_zone" else (1 if w.get("zone_code") == "near_dip_zone" else 2),
            -(w.get("amount_yi") or 0.0),
        ))
        top_wl = []
        for w in wl_pool[:max(1, limit)]:
            top_wl.append({
                "code": w.get("code"),
                "name": w.get("name"),
                "primary_pattern": w.get("primary_pattern"),
                "primary_label": w.get("primary_label"),
                "trigger_date": w.get("trigger_date"),
                "days_ago": w.get("days_ago"),
                "price": w.get("price"),
                "pct": w.get("pct"),
                "dip_zone": w.get("dip_zone"),
                "defense_price": w.get("defense_price"),
                "zone_code": w.get("zone_code"),
                "zone_label": w.get("zone_label"),
                "dist_to_defense_pct": w.get("dist_to_defense_pct"),
            })
        return {
            "available": True,
            "target_date": base.get("target_date"),
            "stage_label": mc.get("window_label") or mc.get("stage_label"),
            "stage_advice": mc.get("window_desc") or mc.get("stage_advice"),
            "sectors": sectors,
            "watchlist_total": len(wl_pool),
            "broken_count": int(base.get("watchlist_broken_base") or 0),
            "watchlist_top": top_wl,
        }


    def get_backtest(self, force: bool = False) -> Dict[str, Any]:
        """获取图谱战法双口径点时间历史统计体检报告"""
        if force:
            with _PANEL_CACHE_LOCK:
                _BACKTEST_CACHE["key"] = None
                _BACKTEST_CACHE["data"] = None
        return compute_atlas_pit_backtest(self.panel_path, force=force)

    def warm_recent_history_snapshots(
        self,
        days: int = 15,
        pause_sec: float = 2.0,
        yield_during_trading: bool = True,
    ) -> int:
        """
        最低优先级后台静默预生成最近 N 个已完成交易日的图谱历史快照:
        - 单例非阻塞锁保证最多 1 路在跑;
        - 若实时图谱正在构建则主动等待让路;
        - 每生成 1 天主动休眠礼让 CPU/网络, 盘中交易时段加倍礼让 (>= 6s), 绝不影响实时同步。
        """
        if not self._history_warm_lock.acquire(blocking=False):
            return 0
        created = 0
        try:
            bundle = _load_panel_matrix_cached(self.panel_path)
            if not bundle:
                return 0
            today_str = now_cn().strftime("%Y-%m-%d")
            dates = [d for d in (bundle.get("dates") or []) if d < today_str]
            if len(dates) < 35:
                return 0
            target_dates = list(reversed(dates[-max(1, int(days)):]))
            for d in target_dates:
                if self._history_cache.get(d) is not None or self._load_history_snapshot(d) is not None:
                    continue
                if self._building:
                    time.sleep(3.0)
                try:
                    base = self._compute_history(d)
                    self._history_cache[d] = base
                    self._save_history_snapshot(d, base)
                    created += 1
                except Exception as e:
                    logger.debug("warm atlas history snapshot %s failed: %s", d, e)
                sleep_s = max(float(pause_sec), 6.0) if (yield_during_trading and self._is_trading()) else float(pause_sec)
                if sleep_s > 0:
                    time.sleep(sleep_s)
            if created > 0:
                logger.info("Atlas history warm finished: generated %d snapshots", created)
            return created
        finally:
            self._history_warm_lock.release()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Atlas Picker CLI")
    parser.add_argument("--backtest", action="store_true", help="运行图谱双口径历史统计体检并落盘")
    args = parser.parse_args()
    if args.backtest:
        rep = compute_atlas_pit_backtest(force=True, persist=True)
        print(json.dumps({
            "available": rep.get("available"),
            "sample_from": rep.get("sample_from"),
            "sample_to": rep.get("sample_to"),
            "sample_days": rep.get("sample_days"),
            "universe_size": rep.get("universe_size"),
            "dual_all": (rep.get("dual_comparison") or {}).get("all"),
        }, ensure_ascii=False, indent=2))
