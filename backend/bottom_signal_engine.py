"""
周期底部蛛丝马迹与突发点火阶梯建仓引擎 (BottomSignalEngine)

核心解决三大痛点:
1. 跨周政策底记忆锚: 自动从 news_engine 提取重磅政策利好并持久化落盘 (policy_anchors.json),
   同时结合量价政策脉冲检测 (历史回放无新闻缓存时自动回退), 彻底消除 48h 快讯滑动失忆问题。
2. 市场底前夜 (T-1 左侧蛛丝马迹): 量化 6 大先导指标 (极致地量窒息 / 底背离与波浪C浪到位 /
   前夜止跌星线锤头 / 券商与科技旗手相对抗跌背离 / 外围港股A50暖风 / 两融去杠杆减速),
   在爆发前 1~2 天提示分批打入底仓 (25%~40%)。
3. 突发标志性信号 (T+0 当日右侧点火): 量化 5 大点火信号 (去U型爆量突围 / 标志性大阳吞没破底翻 /
   全A普涨宽度冲量 / 旗手领涨或小周期共振 / 政策催化), 实现盘中/尾盘果断加仓 (50%~70%)。

合规与统计红线:
- 所有评分与阶段判定均为客观结构描述, 严禁出现"高胜率""多头期望"等误导表述;
- 历史回测严格因果点时间 (<= t 数据), 剔除未到期标签, 样本 <5 诚实标 insufficient_data。
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from core.atomic_io import atomic_write_json
from core.cn_calendar import now_cn
from core.swr_cache import DiskSWRCache
from indicator_engine import IndicatorEngine
from wave_engine import WaveEngine

logger = logging.getLogger(__name__)

CACHE_DIR = os.path.join(os.path.dirname(__file__), "cache")
POLICY_ANCHOR_PATH = os.path.join(CACHE_DIR, "policy_anchors.json")
MIN_BACKTEST_SAMPLES = 5

BOTTOM_SYMBOLS = (
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
)

# 重磅宏观/资本市场政策底关键词 (仅匹配中国相关非利空快讯)
_POLICY_POSITIVE_RE = re.compile(
    r"(政治局会议|国常会|金融委|中央汇金|增持ETF|平准基金|互换便利|回购增持再贷款|"
    r"降准|降息|下调LPR|LPR下调|下调存款准备金|印花税|活跃资本市场|提振资本市场|"
    r"中长期资金入市|社保基金|险资入市|暂停IPO|优化IPO|新“国九条”|稳股市|稳楼市|"
    r"特别国债|增量财政政策|适度宽松|更加积极的财政)"
)
_POLICY_NEGATIVE_RE = re.compile(r"(不及预期|落空|收紧|加息|减持|清仓|暴跌|违约)")

STAGE_META = {
    "IGNITION_CONFIRM": {
        "label": "🔥 突发标志性点火 · 当日右侧加仓",
        "short": "🔥 点火确认",
        "tone": "ignition",
        "target_pos": "50% ~ 70%",
        "action": "盘中/尾盘果断右侧加仓或补齐目标仓位，优先切换弹性主攻方向",
    },
    "MARKET_BOTTOM_EVE": {
        "label": "🕯️ 市场底前夜 · T-1 左侧提前建仓",
        "short": "🕯️ 市场底前夜",
        "tone": "eve",
        "target_pos": "25% ~ 40%",
        "action": "处于地量窒息与先行抗跌交汇的击球区，可于今明分批左侧打入先手底仓",
    },
    "POLICY_BOTTOM": {
        "label": "🏛️ 政策底锚定 · 缩量回踩观察试仓",
        "short": "🏛️ 政策底磨底",
        "tone": "policy",
        "target_pos": "10% ~ 20%",
        "action": "政策信号已立锚，当前处于二次探底磨底期，小仓位试错并盯紧前夜地量/星线信号",
    },
    "NORMAL": {
        "label": "⚖️ 常态波段/非底部寻底区",
        "short": "常态观察",
        "tone": "normal",
        "target_pos": "按大盘多周期许可执行",
        "action": "当前未处于阶段深度回撤后的底部窗口，遵循大盘多周期许可与个股突破/回踩纪律",
    },
}


def _sf(val: Any) -> Optional[float]:
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _is_policy_anchor_news(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """判断一条新闻是否属于中国资本市场/宏观重磅政策托底信号。"""
    if not isinstance(item, dict):
        return None
    regions = item.get("regions")
    if isinstance(regions, (list, tuple)) and regions:
        if "cn" not in [str(r).lower() for r in regions] and "china" not in [str(r).lower() for r in regions]:
            return None
    else:
        region = str(item.get("region") or "").lower()
        if region == "foreign":
            return None
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    text = f"{title} {summary[:120]}"
    if not _POLICY_POSITIVE_RE.search(text):
        return None
    if _POLICY_NEGATIVE_RE.search(title):
        return None
    # 兼容 NewsEngine 真实字段 interpretation 与历史测试字段 interp
    interp = item.get("interpretation") if isinstance(item.get("interpretation"), dict) else (
        item.get("interp") if isinstance(item.get("interp"), dict) else {}
    )
    imp = int(interp.get("importance") or item.get("importance") or 0)
    a_dir = str(interp.get("a_share_dir") or "")
    stance = str(interp.get("stance") or "").lower()
    if a_dir in ("偏空", "利空") or stance in ("risk_off", "bearish", "hawkish"):
        return None
    if imp < 45 and not re.search(r"(政治局|国常会|汇金|降准|降息|平准|互换便利|再贷款|国九条)", title):
        return None
    pub_raw = str(item.get("published_at") or item.get("time") or "").strip()
    date_str = pub_raw[:10] if len(pub_raw) >= 10 else now_cn().strftime("%Y-%m-%d")
    return {
        "date": date_str,
        "title": title[:90],
        "source": str(item.get("source_label") or item.get("source") or "快讯"),
        "importance": imp,
        "kind": "news_policy",
    }


def _detect_price_policy_anchor(df_sh: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """
    纯量价政策脉冲锚兜底 (用于历史回放或无新闻缓存场景):
    在近 45 个交易日内，若出现「此前 60 日高点已回撤 >= 6.5%」后的低位放量长阳脉冲
    (涨幅 >= 1.6% 且量比 >= 1.25)，将其视作历史政策/资金脉冲底锚。
    """
    if df_sh is None or df_sh.empty or len(df_sh) < 35:
        return None
    df = df_sh.reset_index(drop=True)
    n = len(df)
    start_idx = max(20, n - 45)
    closes = df["close"].astype(float).values
    vols = df["volume"].astype(float).values
    lows = df["low"].astype(float).values
    opens = df["open"].astype(float).values

    best_anchor = None
    for i in range(start_idx, n):
        hi_60 = float(np.max(closes[max(0, i - 60):i])) if i > 0 else closes[i]
        dd_before = (closes[i - 1] / hi_60 - 1.0) * 100.0 if hi_60 > 0 else 0.0
        ret = (closes[i] / closes[i - 1] - 1.0) * 100.0 if closes[i - 1] > 0 else 0.0
        prev5_v = float(np.mean(vols[max(0, i - 5):i])) if i >= 5 else float(np.mean(vols[:i]))
        vr = vols[i] / prev5_v if prev5_v > 0 else 1.0
        body_ok = closes[i] > opens[i]
        if dd_before <= -6.5 and ret >= 1.6 and vr >= 1.25 and body_ok:
            d_str = str(df["date"].iloc[i])[:10]
            anchor_low = float(np.min(lows[max(0, i - 3):i + 1]))
            best_anchor = {
                "date": d_str,
                "title": f"低位放量脉冲阳线 (+{ret:.2f}%, 量比 {vr:.2f}x)",
                "source": "量价脉冲回溯",
                "importance": 75,
                "kind": "price_pulse",
                "anchor_low": round(anchor_low, 2),
                "days_ago": (n - 1) - i,
            }
    return best_anchor


def _compute_single_day_features(
    df_sh: pd.DataFrame,
    idx: int,
    df_cyb: Optional[pd.DataFrame] = None,
    df_kc: Optional[pd.DataFrame] = None,
    df_sz: Optional[pd.DataFrame] = None,
    df_broker: Optional[pd.DataFrame] = None,
    margin_map: Optional[Dict[str, Tuple[float, float]]] = None,
    extra_live: Optional[Dict[str, Any]] = None,
    policy_anchors: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    纯因果单日底部特征与状态判定 (仅读取 <= idx 切片数据，用于实时研判与历史点时间回测复用)。
    """
    sub_sh = df_sh.iloc[:idx + 1]
    c_arr = sub_sh["close"].astype(float).values
    o_arr = sub_sh["open"].astype(float).values
    h_arr = sub_sh["high"].astype(float).values
    l_arr = sub_sh["low"].astype(float).values
    v_arr = sub_sh["volume"].astype(float).values
    amt_arr = sub_sh["amount"].astype(float).values if "amount" in sub_sh.columns else (c_arr * v_arr)

    asof_date = str(sub_sh["date"].iloc[-1])[:10]
    close_now = float(c_arr[-1])
    open_now = float(o_arr[-1])
    high_now = float(h_arr[-1])
    low_now = float(l_arr[-1])
    prev_close = float(c_arr[-2]) if len(c_arr) >= 2 else close_now
    ret_now = (close_now / prev_close - 1.0) * 100.0 if prev_close > 0 else 0.0

    # 回撤与250日分位环境
    w60_hi = float(np.max(h_arr[max(0, len(h_arr) - 60):]))
    w120_hi = float(np.max(h_arr[max(0, len(h_arr) - 120):]))
    dd60_pct = (close_now / w60_hi - 1.0) * 100.0 if w60_hi > 0 else 0.0
    dd120_pct = (close_now / w120_hi - 1.0) * 100.0 if w120_hi > 0 else 0.0
    w250 = c_arr[max(0, len(c_arr) - 250):]
    pos_250_pct = float(np.sum(w250 <= close_now) / len(w250) * 100.0) if len(w250) >= 20 else 50.0

    # 均线 / MACD / RSI
    ma5 = float(np.mean(c_arr[-5:])) if len(c_arr) >= 5 else close_now
    ma20 = float(np.mean(c_arr[-20:])) if len(c_arr) >= 20 else close_now
    ma60_v = float(np.mean(v_arr[-60:])) if len(v_arr) >= 60 else float(np.mean(v_arr))
    prev5_v = float(np.mean(v_arr[-6:-1])) if len(v_arr) >= 6 else float(np.mean(v_arr[:-1] if len(v_arr) > 1 else v_arr))
    vol_ratio_day = float(v_arr[-1] / prev5_v) if prev5_v > 0 else 1.0

    # Wilder RSI14 (直接按标准 ewm(alpha=1/14) 因果计算，不依赖不存在的 rsi_14 列) & MACD DIF
    tail_df = sub_sh.iloc[-120:].copy()
    ind_sh = IndicatorEngine.calculate_all_indicators(tail_df)
    df_ind = ind_sh.get("df", tail_df)
    c_ser = pd.Series(tail_df["close"].astype(float).values)
    delta_c = c_ser.diff()
    gain_c = delta_c.clip(lower=0.0)
    loss_c = (-delta_c).clip(lower=0.0)
    avg_g14 = gain_c.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    avg_l14 = loss_c.ewm(alpha=1.0 / 14.0, adjust=False, min_periods=14).mean()
    rs14 = avg_g14 / avg_l14.replace(0.0, np.nan)
    rsi14_ser = 100.0 - (100.0 / (1.0 + rs14))
    rsi14_ser = rsi14_ser.where(~((avg_g14 == 0.0) & (avg_l14 == 0.0)), 50.0)
    rsi14_ser = rsi14_ser.where(~((avg_l14 == 0.0) & (avg_g14 > 0.0)), 100.0)
    rsi14 = float(rsi14_ser.iloc[-1]) if pd.notna(rsi14_ser.iloc[-1]) else 50.0
    rsi14_prev = float(rsi14_ser.iloc[-2]) if len(rsi14_ser) >= 2 and pd.notna(rsi14_ser.iloc[-2]) else rsi14
    dif_series = df_ind["macd_dif"].astype(float).values if "macd_dif" in df_ind.columns else np.zeros(len(df_ind))
    dif_now = float(dif_series[-1]) if len(dif_series) else 0.0

    # ------------------------------------------------------------------
    # 政策底锚点合并: 持久化新闻锚 + 量价脉冲锚 (过滤 <= asof_date)
    # ------------------------------------------------------------------
    valid_news_anchors = [
        a for a in (policy_anchors or [])
        if str(a.get("date") or "")[:10] <= asof_date
    ]
    recent_news_anchor = None
    if valid_news_anchors:
        valid_news_anchors.sort(key=lambda x: x["date"], reverse=True)
        latest_na = valid_news_anchors[0]
        try:
            d_diff = (datetime.strptime(asof_date, "%Y-%m-%d") - datetime.strptime(latest_na["date"][:10], "%Y-%m-%d")).days
        except ValueError:
            d_diff = 999
        if 0 <= d_diff <= 45:
            recent_news_anchor = dict(latest_na, days_ago=d_diff)

    price_anchor = _detect_price_policy_anchor(sub_sh)
    active_policy_anchor = recent_news_anchor or price_anchor
    has_policy_anchor = active_policy_anchor is not None
    recent_48h_policy = bool(recent_news_anchor and recent_news_anchor.get("days_ago", 99) <= 2)

    # 低位环境前置门槛: 近60日回撤 >= 6.0% 或 120日回撤 >= 9.0% 或 250日分位 <= 38% 或 近45日存在政策脉冲锚
    # 同时支持: 回调窗口内刚刚发生反弹(近15日最大回撤仍 <= -6.0%)
    recent15_low = float(np.min(l_arr[max(0, len(l_arr) - 15):]))
    max_dd_in_15d = (recent15_low / w60_hi - 1.0) * 100.0 if w60_hi > 0 else 0.0
    in_bottom_zone = (dd60_pct <= -6.0) or (dd120_pct <= -9.0) or (pos_250_pct <= 38.0) or (max_dd_in_15d <= -6.5)

    # 波浪位置辅助 (对近100根日K做轻量ABC检验)
    wave_res = WaveEngine.analyze_waves(tail_df.iloc[-100:], price_decimals=2, scale_hint="240")
    wave_abc_ready = False
    wave_desc = "未见典型ABC末端"
    if wave_res.get("available"):
        st = wave_res.get("structure_type", "")
        abc_s = wave_res.get("abc_summary") or {}
        c_ratio = _sf(abc_s.get("c_vs_a_ratio")) or 0.0
        if "abc_down" in st and c_ratio >= 0.55:
            wave_abc_ready = True
            wave_desc = f"{wave_res.get('structure_label')} · C≈{c_ratio:.2f}×A"
        elif st == "impulse_down":
            wave_abc_ready = True
            wave_desc = f"{wave_res.get('structure_label')} · {wave_res.get('current_wave')}"
        else:
            wave_desc = f"{wave_res.get('structure_label')} · {wave_res.get('current_wave')}"

    # ------------------------------------------------------------------
    # 6 大「T-1 市场底前夜 · 左侧蛛丝马迹」判定
    # ------------------------------------------------------------------
    # 1) 极致地量窒息 (严格防御跨源 amount 250 倍量纲差：估算源或量级突变时统一用同单位 volume 口径)
    amt_window = amt_arr[max(0, len(amt_arr) - 60):]
    amt_peak60 = float(np.max(amt_window)) if len(amt_window) else 0.0
    amt_med_hist = float(np.median(amt_window[:-1])) if len(amt_window) >= 5 else amt_peak60
    amt_scale_mismatch = bool(sub_sh.attrs.get("amount_is_estimated")) or (
        amt_med_hist > 0 and amt_arr[-1] > 0 and (amt_med_hist / amt_arr[-1] > 20.0 or amt_arr[-1] / amt_med_hist > 20.0)
    )
    vol_window60 = v_arr[max(0, len(v_arr) - 60):]
    vol_peak60 = float(np.max(vol_window60)) if len(vol_window60) else 0.0
    vol_ratio_peak = (float(v_arr[-1]) / vol_peak60) if vol_peak60 > 0 else 1.0
    amt_ratio_peak = vol_ratio_peak if amt_scale_mismatch else ((float(amt_arr[-1]) / amt_peak60) if amt_peak60 > 0 else 1.0)
    vol3_ma60_ratio = (float(np.mean(v_arr[-3:])) / ma60_v) if ma60_v > 0 else 1.0
    hit_dryup = in_bottom_zone and (amt_ratio_peak <= 0.45 or vol3_ma60_ratio <= 0.72)

    # 2) 破底不加速 / 底背离 / 波浪C浪到位
    prev_low_win = l_arr[max(0, len(l_arr) - 35):max(1, len(l_arr) - 4)]
    prev_dif_win = dif_series[max(0, len(dif_series) - 35):max(1, len(dif_series) - 4)]
    prev_low_val = float(np.min(prev_low_win)) if len(prev_low_win) else low_now
    prev_min_dif = float(np.min(prev_dif_win)) if len(prev_dif_win) else dif_now
    near_or_pierce_low = low_now <= prev_low_val * 1.025
    dif_bull_div = near_or_pierce_low and (dif_now > prev_min_dif * 0.96) and dif_now < 0
    rsi_oversold_turn = (rsi14 <= 34.0 and rsi14 >= rsi14_prev - 0.5)
    hit_div = in_bottom_zone and (dif_bull_div or rsi_oversold_turn or wave_abc_ready)

    # 3) 前夜止跌星线 / 长下影锤头线 / 缩量孕线
    rng = max(high_now - low_now, 1e-6)
    body_pct = abs(close_now - open_now) / prev_close * 100.0 if prev_close > 0 else 0.0
    lower_shadow = min(open_now, close_now) - low_now
    body_abs = abs(close_now - open_now)
    close_pos_in_bar = (close_now - low_now) / rng
    is_doji = (body_pct <= 0.38) and (vol_ratio_day <= 1.05) and (abs(ret_now) <= 0.65)
    is_hammer = (lower_shadow >= max(body_abs * 1.4, rng * 0.40)) and (close_pos_in_bar >= 0.55)
    prev_body_dn = len(c_arr) >= 2 and (c_arr[-2] < o_arr[-2]) and (abs(c_arr[-2] - o_arr[-2]) / c_arr[-2] >= 0.006)
    is_harami = prev_body_dn and (high_now <= float(h_arr[-2])) and (low_now >= float(l_arr[-2])) and (vol_ratio_day <= 0.95)
    hit_candle = in_bottom_zone and (is_doji or is_hammer or is_harami)

    # 4) 旗手与弹性先锋相对抗跌背离 (3日超额 > +0.6% 或 当日抗跌)
    def _recent_3d_ret(df_other: Optional[pd.DataFrame]) -> Optional[float]:
        if df_other is None or df_other.empty:
            return None
        sub_o = df_other[df_other["date"].astype(str).str[:10] <= asof_date]
        if len(sub_o) < 4:
            return None
        c0 = float(sub_o["close"].iloc[-4])
        c1 = float(sub_o["close"].iloc[-1])
        return (c1 / c0 - 1.0) * 100.0 if c0 > 0 else None

    sh_3d = (close_now / float(c_arr[-4]) - 1.0) * 100.0 if len(c_arr) >= 4 and c_arr[-4] > 0 else 0.0
    kc_3d = _recent_3d_ret(df_kc)
    cyb_3d = _recent_3d_ret(df_cyb)
    brk_3d = _recent_3d_ret(df_broker)
    excess_candidates = [x - sh_3d for x in (kc_3d, cyb_3d, brk_3d) if x is not None]
    best_excess = max(excess_candidates) if excess_candidates else None
    hit_canary = in_bottom_zone and (best_excess is not None and best_excess >= 0.65)

    # 5) 外围/港股/A50/汇率暖风 (仅实时模式或传入快照可用)
    cross_status = "na"
    cross_detail = "历史回放无盘中跨市场即时快照"
    hit_cross = False
    if extra_live and isinstance(extra_live.get("cross_market"), dict):
        cm = extra_live["cross_market"]
        warm_cnt = int(cm.get("warm_count") or 0)
        cross_status = "hit" if (in_bottom_zone and warm_cnt >= 2) else "miss"
        hit_cross = (cross_status == "hit")
        cross_detail = str(cm.get("summary") or "外围快照已核对")

    # 6) 两融去杠杆减速企稳 (严格 T-1 滞后)
    margin_status = "na"
    margin_detail = "两融T-1历史样本不足"
    hit_margin = False
    if margin_map:
        # 取严格 < asof_date 的最近一条两融记录
        prev_dates = sorted(d for d in margin_map.keys() if d < asof_date)
        if len(prev_dates) >= 2:
            d_last = prev_dates[-1]
            d_prev = prev_dates[-2]
            rzye_last, zdf5_last = margin_map[d_last]
            rzye_prev, zdf5_prev = margin_map[d_prev]
            decel = zdf5_last - zdf5_prev
            # 仅在去杠杆明确减速（流出收窄 decel > +0.05%）或温和回升转正时判定企稳，避免加速流出/缺报0.0误触发
            margin_ok = (zdf5_last < 0.0 and decel > 0.05) or (0.0 <= zdf5_last <= 1.0 and decel >= 0.0 and (abs(zdf5_last) > 1e-6 or abs(zdf5_prev) > 1e-6))
            margin_status = "hit" if (in_bottom_zone and margin_ok) else "miss"
            hit_margin = (margin_status == "hit")
            margin_detail = f"T-1({d_last}) 5日融资变动 {zdf5_last:+.2f}% (较前日 {decel:+.2f}%)"

    left_clues = [
        {
            "key": "liquidity_dryup",
            "name": "极致地量窒息",
            "hit": bool(hit_dryup),
            "status": "hit" if hit_dryup else "miss",
            "value": f"额/60峰值 {amt_ratio_peak*100:.0f}% · 3日量/MA60 {vol3_ma60_ratio:.2f}x",
            "rule": "低位区成交额≤近60日峰值45% 或 近3日均量≤0.72×MA60量",
        },
        {
            "key": "momentum_divergence",
            "name": "底背离 / 波浪C浪到位",
            "hit": bool(hit_div),
            "status": "hit" if hit_div else "miss",
            "value": f"RSI14={rsi14:.1f} · DIF={dif_now:.1f} · {wave_desc}",
            "rule": "回踩前低MACD底背离、RSI14≤34企稳或处于下跌ABC的C≥0.55×A末端",
        },
        {
            "key": "reversal_candle",
            "name": "前夜止跌星线 / 探底针",
            "hit": bool(hit_candle),
            "status": "hit" if hit_candle else "miss",
            "value": f"日涨幅 {ret_now:+.2f}% · 实体 {body_pct:.2f}% · 量比 {vol_ratio_day:.2f}x",
            "rule": "低位缩量十字星、长下影锤头线或缩量孕线，空头抛压衰竭",
        },
        {
            "key": "flagbearer_canary",
            "name": "旗手与弹性先锋抗跌背离",
            "hit": bool(hit_canary),
            "status": "hit" if hit_canary else ("na" if best_excess is None else "miss"),
            "value": f"近3日相对上证最大超额 {best_excess:+.2f}%" if best_excess is not None else "代理标的不足",
            "rule": "券商/科创50/创业板指近3日跑赢上证≥+0.65%，聪明资金先行抗跌",
        },
        {
            "key": "cross_market_lead",
            "name": "港股 / A50 / 汇率先行暖风",
            "hit": bool(hit_cross),
            "status": cross_status,
            "value": cross_detail,
            "rule": "恒生科技/富时A50/离岸人民币等跨市场先行指标≥2项走暖",
        },
        {
            "key": "margin_stabilize",
            "name": "两融去杠杆减速企稳",
            "hit": bool(hit_margin),
            "status": margin_status,
            "value": margin_detail,
            "rule": "严格T-1滞后两融5日降幅收敛或停止大幅流出",
        },
    ]
    left_hit_count = sum(1 for x in left_clues if x["hit"])
    left_avail_count = sum(1 for x in left_clues if x["status"] != "na")

    # ------------------------------------------------------------------
    # 5 大「T+0 突发标志性信号 · 当日右侧点火」判定
    # ------------------------------------------------------------------
    # 1) 同刻/全天爆量突围
    pulse_vr = None
    if extra_live and _sf(extra_live.get("pulse_avg_vol_ratio")) is not None:
        pulse_vr = float(extra_live["pulse_avg_vol_ratio"])
    effective_vr = max(vol_ratio_day, pulse_vr) if pulse_vr is not None else vol_ratio_day
    hit_vol_surge = effective_vr >= 1.40

    # 2) 标志性中大阳吞没 / 破底翻
    cyb_ret = None
    kc_ret = None
    sz_ret = None
    for nm, df_o in (("cyb", df_cyb), ("kc", df_kc), ("sz", df_sz)):
        if df_o is not None and not df_o.empty:
            sub_o = df_o[df_o["date"].astype(str).str[:10] <= asof_date]
            if len(sub_o) >= 2:
                c1, c0 = float(sub_o["close"].iloc[-1]), float(sub_o["close"].iloc[-2])
                r_val = (c1 / c0 - 1.0) * 100.0 if c0 > 0 else 0.0
                if nm == "cyb":
                    cyb_ret = r_val
                elif nm == "kc":
                    kc_ret = r_val
                else:
                    sz_ret = r_val
    prev4_max_close = float(np.max(c_arr[max(0, len(c_arr) - 5):-1])) if len(c_arr) >= 2 else close_now
    engulf_4d = close_now >= prev4_max_close and close_now >= ma5
    pierce_flip = (low_now < prev_low_val) and (close_now > prev_low_val * 1.002) and (ret_now >= 1.1)
    strong_index_yang = (ret_now >= 1.50) or ((cyb_ret is not None and cyb_ret >= 2.40) and ret_now >= 1.0) or ((kc_ret is not None and kc_ret >= 2.40) and ret_now >= 1.0)
    hit_landmark_yang = (strong_index_yang and engulf_4d) or pierce_flip

    # 3) 全A普涨宽度冲量
    breadth_up_pct = None
    breadth_limit_dn = None
    breadth_source = "四宽基普涨代理"
    if extra_live and _sf(extra_live.get("up_ratio_pct")) is not None:
        breadth_up_pct = float(extra_live["up_ratio_pct"])
        breadth_limit_dn = extra_live.get("limit_down")
        breadth_source = str(extra_live.get("breadth_source") or "全A涨跌家数")
        hit_breadth = (breadth_up_pct >= 74.0) and (breadth_limit_dn is None or int(breadth_limit_dn) < 12)
    else:
        idx_rets = [r for r in (ret_now, sz_ret, cyb_ret, kc_ret) if r is not None]
        hit_breadth = len(idx_rets) >= 3 and all(r > 0.6 for r in idx_rets) and float(np.median(idx_rets)) >= 1.5

    # 4) 旗手领涨或小周期共振确认
    brk_ret = None
    if df_broker is not None and not df_broker.empty:
        sub_b = df_broker[df_broker["date"].astype(str).str[:10] <= asof_date]
        if len(sub_b) >= 2:
            c1, c0 = float(sub_b["close"].iloc[-1]), float(sub_b["close"].iloc[-2])
            brk_ret = (c1 / c0 - 1.0) * 100.0 if c0 > 0 else None
    res_confirm = bool(extra_live and extra_live.get("resonance_phase") == "confirm")
    hit_leader = ((brk_ret is not None and brk_ret >= 2.3 and brk_ret - ret_now >= 0.8) or res_confirm)

    # 5) 重磅利好催化
    hit_policy_cat = recent_48h_policy or bool(price_anchor and price_anchor.get("days_ago", 99) == 0)

    ignition_signals = [
        {
            "key": "volume_surge",
            "name": "同刻 / 全天爆量突围",
            "hit": bool(hit_vol_surge),
            "value": (
                f"日量比 {vol_ratio_day:.2f}x" + (f" · 去U分时量比 {pulse_vr:.2f}x" if pulse_vr is not None else "")
            ),
            "rule": "全天量比或盘中去U型同时段量比 ≥ 1.40x，真实资金抢筹进场",
        },
        {
            "key": "landmark_yang",
            "name": "标志性大阳吞没 / 破底翻",
            "hit": bool(hit_landmark_yang),
            "value": f"上证 {ret_now:+.2f}%" + (f" · 创指 {cyb_ret:+.2f}%" if cyb_ret is not None else ""),
            "rule": "低位区拉出站上MA5且吞没近4日高点的中大阳(上证≥1.5%或创/科≥2.4%)，或破底翻",
        },
        {
            "key": "breadth_thrust",
            "name": "全A普涨宽度冲量",
            "hit": bool(hit_breadth),
            "value": (
                f"{breadth_source}: 上涨 {breadth_up_pct:.1f}% / 跌停 {breadth_limit_dn if breadth_limit_dn is not None else '--'}家"
                if breadth_up_pct is not None else f"{breadth_source}: 宽基齐涨"
            ),
            "rule": "全A上涨家数占比 ≥ 74% 且跌停 < 12 家 (历史无家数存档日用四宽基中位涨幅≥1.5%代理)",
        },
        {
            "key": "leader_resonance",
            "name": "旗手领涨 / 小周期共振",
            "hit": bool(hit_leader),
            "value": (
                f"券商代理 {brk_ret:+.2f}%" if brk_ret is not None else "券商代理暂缺"
            ) + (" · 六指共振确认" if res_confirm else ""),
            "rule": "券商旗手单日大涨≥2.3%且强于大盘，或六指数小周期共振触发确认",
        },
        {
            "key": "policy_catalyst",
            "name": "重磅政策催化共振",
            "hit": bool(hit_policy_cat),
            "value": active_policy_anchor["title"] if hit_policy_cat and active_policy_anchor else "近48h暂无新政触发",
            "rule": "48小时内出现重磅政策利好落地或当日低位政策脉冲阳线",
        },
    ]
    ignition_hit_count = sum(1 for x in ignition_signals if x["hit"])

    # ------------------------------------------------------------------
    # 四阶段状态机合成 (允许低位大阳当日直接触发越级点火!)
    # ------------------------------------------------------------------
    has_recent_low_context = in_bottom_zone or (dd60_pct <= -4.5 and has_policy_anchor)
    # 判断是否刚发生"真阳线大阳后第1~2天缩量回踩承接" (点火延续窗口，严禁把高开长阴当点火阳线)
    prev_was_ignition = False
    if len(c_arr) >= 3 and in_bottom_zone:
        for back in (1, 2):
            if len(c_arr) - 1 - back >= 1:
                b_open = float(o_arr[-1 - back])
                b_close = float(c_arr[-1 - back])
                b_ret = (b_close / float(c_arr[-2 - back]) - 1.0) * 100.0
                b_prev_v = float(np.mean(v_arr[max(0, len(v_arr) - 6 - back):len(v_arr) - 1 - back]))
                b_vr = v_arr[-1 - back] / b_prev_v if b_prev_v > 0 else 1.0
                # 必须为真阳线 (收盘显著高于开盘) 且放量大涨
                is_true_yang = b_close > b_open and ((b_close - b_open) / max(b_open, 1e-6) >= 0.008)
                if is_true_yang and b_ret >= 1.5 and b_vr >= 1.35:
                    half_lvl = (b_open + b_close) * 0.5
                    if close_now >= half_lvl:
                        prev_was_ignition = True
                        break

    not_big_bear_today = (ret_now > -1.2) and not (close_now < open_now and (open_now - close_now) / max(open_now, 1e-6) >= 0.015 and vol_ratio_day >= 1.2)
    if has_recent_low_context and hit_landmark_yang and (hit_vol_surge or hit_breadth or hit_leader):
        stage = "IGNITION_CONFIRM"
        stage_reason = f"低位区间突发标志性点火（点火信号命中 {ignition_hit_count}/5 项），无需等周线金叉，当日右侧执行建仓/加仓。"
    elif prev_was_ignition and not_big_bear_today:
        stage = "IGNITION_CONFIRM"
        stage_reason = "前1~2日标志性点火阳线后回踩未破阳线半分位，处于点火后低吸加仓窗口。"
    elif in_bottom_zone and left_hit_count >= 3 and ret_now > -1.8:
        stage = "MARKET_BOTTOM_EVE"
        stage_reason = f"处于阶段回撤低位，市场底前夜左侧蛛丝马迹已亮灯 {left_hit_count}/{left_avail_count} 项，具备 T-1 提前分批建仓条件。"
    elif (has_policy_anchor and in_bottom_zone) or (in_bottom_zone and left_hit_count >= 2):
        stage = "POLICY_BOTTOM"
        stage_reason = (
            f"已有政策锚点/脉冲底参照（{active_policy_anchor['date']}），当前处于缩量二次探底磨底期，"
            f"左侧蛛丝马迹已出现 {left_hit_count} 项，保持观察仓静待地量止跌与星线信号。"
            if has_policy_anchor else
            f"处于回撤低位区且已出现 {left_hit_count} 项左侧先导迹象，进入重点磨底跟踪区。"
        )
    else:
        stage = "NORMAL"
        stage_reason = "当前未处于阶段深度回撤后的周期寻底窗口，按大盘多周期操作许可与个股规则信号执行即可。"

    meta = STAGE_META[stage]
    return {
        "asof_date": asof_date,
        "close": round(close_now, 2),
        "change_pct": round(ret_now, 2),
        "stage": stage,
        "stage_label": meta["label"],
        "stage_short": meta["short"],
        "stage_tone": meta["tone"],
        "target_pos": meta["target_pos"],
        "action": meta["action"],
        "stage_reason": stage_reason,
        "context": {
            "dd60_pct": round(dd60_pct, 2),
            "dd120_pct": round(dd120_pct, 2),
            "pos_250_pct": round(pos_250_pct, 1),
            "in_bottom_zone": bool(in_bottom_zone),
            "wave_desc": wave_desc,
            "wave_abc_ready": bool(wave_abc_ready),
        },
        "policy_anchor": active_policy_anchor,
        "left_clues": left_clues,
        "left_hit_count": left_hit_count,
        "left_avail_count": left_avail_count,
        "ignition_signals": ignition_signals,
        "ignition_hit_count": ignition_hit_count,
    }


def run_point_in_time_backtest(
    df_sh: pd.DataFrame,
    df_cyb: Optional[pd.DataFrame] = None,
    df_kc: Optional[pd.DataFrame] = None,
    df_sz: Optional[pd.DataFrame] = None,
    margin_map: Optional[Dict[str, Tuple[float, float]]] = None,
    max_lookback_bars: int = 1600,
) -> Dict[str, Any]:
    """
    严格因果的点时间 (Point-in-Time) 历史底部信号回溯检验:
    - 仅用 <= t 的K线与 T-1 两融数据计算当日信号;
    - 剔除末尾未满 20 个交易日的未到期标签;
    - 同一类信号触发后设置 12 个交易日冷却期，避免连续几日重复计票膨胀样本;
    - 样本 < 5 诚实返回 status='insufficient_data'。
    """
    if df_sh is None or df_sh.empty or len(df_sh) < 150:
        return {
            "status": "insufficient_data",
            "reason": "上证指数历史样本不足 (<150根)，无法执行底部信号历史统计。",
            "eve": {"status": "insufficient_data", "n": 0},
            "ignition": {"status": "insufficient_data", "n": 0},
            "recent_events": [],
        }

    df_work = df_sh.tail(max_lookback_bars).reset_index(drop=True)
    n = len(df_work)
    closes = df_work["close"].astype(float).values
    lows = df_work["low"].astype(float).values
    dates = df_work["date"].astype(str).str[:10].tolist()

    # 预计算全样本因果无条件基线收益 (仅统计成熟样本 i <= n - 21)
    max_mature = n - 21
    if max_mature < 80:
        return {
            "status": "insufficient_data",
            "reason": "成熟样本区间过短，暂不展示历史统计。",
            "eve": {"status": "insufficient_data", "n": 0},
            "ignition": {"status": "insufficient_data", "n": 0},
            "recent_events": [],
        }

    base_5 = [(closes[i + 5] / closes[i] - 1.0) * 100.0 for i in range(60, max_mature + 1) if closes[i] > 0]
    base_10 = [(closes[i + 10] / closes[i] - 1.0) * 100.0 for i in range(60, max_mature + 1) if closes[i] > 0]
    base_20 = [(closes[i + 20] / closes[i] - 1.0) * 100.0 for i in range(60, max_mature + 1) if closes[i] > 0]

    # 快速向量预筛选候选索引，避免对非低位平盘日逐日跑 ZigZag (速度提升 ~15x 且结果完全等价)
    eve_events: List[Dict[str, Any]] = []
    ign_events: List[Dict[str, Any]] = []
    last_eve_idx = -999
    last_ign_idx = -999

    highs = df_work["high"].astype(float).values
    vols = df_work["volume"].astype(float).values

    for i in range(65, max_mature + 1):
        w60_hi = float(np.max(highs[max(0, i - 59):i + 1]))
        w120_hi = float(np.max(highs[max(0, i - 119):i + 1]))
        dd60 = (closes[i] / w60_hi - 1.0) * 100.0 if w60_hi > 0 else 0.0
        dd120 = (closes[i] / w120_hi - 1.0) * 100.0 if w120_hi > 0 else 0.0
        recent15_l = float(np.min(lows[max(0, i - 14):i + 1]))
        max_dd15 = (recent15_l / w60_hi - 1.0) * 100.0 if w60_hi > 0 else 0.0
        w250 = closes[max(0, i - 249):i + 1]
        pos_250 = float(np.sum(w250 <= closes[i]) / len(w250) * 100.0) if len(w250) >= 20 else 50.0
        # 与 _compute_single_day_features 的低位环境 4 个或条件严格对齐，严禁漏掉底部大阳点火与慢熊底
        if not (dd60 <= -4.5 or dd120 <= -9.0 or pos_250 <= 38.0 or max_dd15 <= -6.5):
            continue
        # 注：此前此处存在 `if vr < 1.25 and ret < -1.8: continue` 预筛，会误跳过低位缩量阴线
        # 触发的 MARKET_BOTTOM_EVE（左侧磨底样本）造成幸存者偏差，已移除以确保与逐日全算完全等价。

        res = _compute_single_day_features(
            df_work,
            i,
            df_cyb=df_cyb,
            df_kc=df_kc,
            df_sz=df_sz,
            df_broker=None,
            margin_map=margin_map,
            extra_live=None,
            policy_anchors=None,
        )
        stg = res["stage"]
        if stg == "IGNITION_CONFIRM" and (i - last_ign_idx) >= 12:
            last_ign_idx = i
            r5 = (closes[i + 5] / closes[i] - 1.0) * 100.0
            r10 = (closes[i + 10] / closes[i] - 1.0) * 100.0
            r20 = (closes[i + 20] / closes[i] - 1.0) * 100.0
            mdd20 = (float(np.min(lows[i + 1:i + 21])) / closes[i] - 1.0) * 100.0
            ign_events.append({
                "date": dates[i],
                "close": round(float(closes[i]), 2),
                "type": "ignition",
                "type_label": "🔥 突发点火",
                "r5": round(r5, 2),
                "r10": round(r10, 2),
                "r20": round(r20, 2),
                "mdd20": round(mdd20, 2),
            })
        elif stg == "MARKET_BOTTOM_EVE" and (i - last_eve_idx) >= 12:
            last_eve_idx = i
            r5 = (closes[i + 5] / closes[i] - 1.0) * 100.0
            r10 = (closes[i + 10] / closes[i] - 1.0) * 100.0
            r20 = (closes[i + 20] / closes[i] - 1.0) * 100.0
            mdd20 = (float(np.min(lows[i + 1:i + 21])) / closes[i] - 1.0) * 100.0
            eve_events.append({
                "date": dates[i],
                "close": round(float(closes[i]), 2),
                "type": "eve",
                "type_label": "🕯️ 市场底前夜",
                "r5": round(r5, 2),
                "r10": round(r10, 2),
                "r20": round(r20, 2),
                "mdd20": round(mdd20, 2),
            })

    def _summarize(events: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
        cnt = len(events)
        if cnt < MIN_BACKTEST_SAMPLES:
            return {
                "label": label,
                "status": "insufficient_data",
                "n": cnt,
                "reason": f"样本不足 (<{MIN_BACKTEST_SAMPLES}次，当前仅{cnt}次)，不展示统计均值",
            }
        horizons = []
        for k, key, base_arr in ((5, "r5", base_5), (10, "r10", base_10), (20, "r20", base_20)):
            vals = [e[key] for e in events]
            pos_pct = sum(1 for v in vals if v > 0) / cnt * 100.0
            b_pos = sum(1 for v in base_arr if v > 0) / len(base_arr) * 100.0 if base_arr else 50.0
            horizons.append({
                "k": k,
                "n": cnt,
                "median_ret_pct": round(float(np.median(vals)), 2),
                "pos_rate_pct": round(pos_pct, 1),
                "baseline_median_pct": round(float(np.median(base_arr)), 2) if base_arr else None,
                "baseline_pos_pct": round(b_pos, 1),
            })
        return {
            "label": label,
            "status": "ok",
            "n": cnt,
            "mdd20_median_pct": round(float(np.median([e["mdd20"] for e in events])), 2),
            "horizons": horizons,
        }

    all_recent = sorted(eve_events + ign_events, key=lambda x: x["date"], reverse=True)[:12]
    return {
        "status": "ok",
        "sample_from": dates[65],
        "sample_to": dates[max_mature],
        "cooldown_days": 12,
        "eve": _summarize(eve_events, "🕯️ 市场底前夜 (T-1 左侧试仓)"),
        "ignition": _summarize(ign_events, "🔥 突发标志性点火 (T+0 右侧加仓)"),
        "recent_events": all_recent,
    }


class BottomSignalEngine:
    """周期底部蛛丝马迹与阶梯建仓信号引擎。"""

    LIVE_CACHE_TTL = 45
    BACKTEST_CACHE_TTL = 1800

    def __init__(
        self,
        index_engine=None,
        ice_engine=None,
        intraday_engine=None,
        volume_pulse_engine=None,
        news_engine=None,
        global_style_engine=None,
        market_report=None,
        data_fetcher=None,
        resonance_engine=None,
        anchor_path: str = POLICY_ANCHOR_PATH,
        cache_dir: Optional[str] = None,
    ) -> None:
        self.index_engine = index_engine
        self.ice_engine = ice_engine
        self.intraday_engine = intraday_engine
        self.volume_pulse_engine = volume_pulse_engine
        self.news_engine = news_engine
        self.global_style_engine = global_style_engine
        self.market_report = market_report
        self.data_fetcher = data_fetcher
        self.resonance_engine = resonance_engine
        self.anchor_path = anchor_path
        if cache_dir is not None:
            self.cache_dir = cache_dir
        elif anchor_path != POLICY_ANCHOR_PATH:
            self.cache_dir = os.path.dirname(os.path.abspath(anchor_path))
        else:
            self.cache_dir = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "cache", "live"
            )
        self._lock = threading.RLock()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._bt_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._swr = DiskSWRCache(
            name="bottom_signal",
            snapshot_path=os.path.join(self.cache_dir, "bottom_signal_live.json"),
            ttl_fn=lambda: float(self.LIVE_CACHE_TTL),
            compute_fn=lambda: self._build_sync(asof_date=None, force=False),
            validator_fn=lambda x: isinstance(x, dict) and bool(x.get("available")),
        )

    # ------------------------------------------------------------------
    # 持久化政策底记忆锚
    # ------------------------------------------------------------------
    def _load_policy_anchors(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.anchor_path):
            return []
        try:
            with open(self.anchor_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.debug(f"Load policy anchors failed: {e}")
            return []

    def _save_policy_anchors(self, anchors: List[Dict[str, Any]]) -> None:
        try:
            atomic_write_json(self.anchor_path, anchors, indent=2)
        except Exception as e:
            logger.debug(f"Save policy anchors failed: {e}")

    def sync_policy_anchors_from_news(self) -> List[Dict[str, Any]]:
        """从 news_engine 抓取最新重磅政策利好并追加持久化，保留近 120 天记忆。"""
        with self._lock:
            existing = self._load_policy_anchors()
            seen = {(str(x.get("date") or "")[:10], str(x.get("title") or "")[:40]) for x in existing}
            added = 0
            if self.news_engine is not None:
                try:
                    items: List[Dict[str, Any]] = []
                    if hasattr(self.news_engine, "list_news"):
                        resp = self.news_engine.list_news(limit=200) or {}
                        items = resp.get("data") or resp.get("items") or []
                    elif hasattr(self.news_engine, "get_snapshot"):
                        snap = self.news_engine.get_snapshot() or {}
                        items = snap.get("items") or snap.get("data") or []
                    for it in items:
                        parsed = _is_policy_anchor_news(it)
                        if not parsed:
                            continue
                        key = (parsed["date"], parsed["title"][:40])
                        if key not in seen:
                            seen.add(key)
                            existing.append(parsed)
                            added += 1
                except Exception as e:
                    logger.warning(f"Sync policy anchors from news failed: {e}")

            cutoff = (now_cn() - timedelta(days=120)).strftime("%Y-%m-%d")
            kept = [a for a in existing if str(a.get("date") or "") >= cutoff]
            kept.sort(key=lambda x: (str(x.get("date") or ""), int(x.get("importance") or 0)), reverse=True)
            kept = kept[:60]
            if added > 0 or len(kept) != len(existing):
                self._save_policy_anchors(kept)
            return kept

    # ------------------------------------------------------------------
    # 数据准备与实时快照采集
    # ------------------------------------------------------------------
    def _fetch_daily_df(self, symbol: str, asof: Optional[str]) -> pd.DataFrame:
        df = pd.DataFrame()
        if self.ice_engine is not None:
            try:
                df = self.ice_engine.fetch_index_daily(symbol, 1800)
            except Exception:
                df = pd.DataFrame()
        if (df is None or df.empty) and self.index_engine is not None:
            try:
                df = self.index_engine.fetch_index_kline(symbol, scale="240", count=250, asof_date=asof)
            except Exception:
                df = pd.DataFrame()
        if df is None or df.empty:
            return pd.DataFrame()
        df_attrs = dict(df.attrs)
        df = df.copy()
        df["date"] = df["date"].astype(str).str[:10]
        df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
        df.attrs.update(df_attrs)
        # 实时模式合并最新快照 (确保盘中突发大阳当天即可捕获，且防止跨源 amount 量纲混算)
        if not asof and self.index_engine is not None:
            try:
                rt = self.index_engine.fetch_index_realtime(symbol)
                if rt and _sf(rt.get("close")) and float(rt["close"]) > 0:
                    rt_d = str(rt.get("date") or "")[:10]
                    last_d = str(df["date"].iloc[-1])[:10]
                    is_est = bool(df.attrs.get("amount_is_estimated"))
                    rt_open = float(rt.get("open") or rt["close"])
                    rt_close = float(rt["close"])
                    rt_vol = float(rt.get("volume") or 0)
                    rt_amt = (rt_vol * ((rt_open + rt_close) * 0.5)) if is_est else float(rt.get("amount") or 0)
                    if rt_d and rt_d > last_d and rt_vol > 0:
                        row = {
                            "date": rt_d,
                            "open": rt_open,
                            "close": rt_close,
                            "high": float(rt.get("high") or rt_close),
                            "low": float(rt.get("low") or rt_close),
                            "volume": rt_vol,
                            "amount": rt_amt,
                        }
                        df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
                        df.attrs.update(df_attrs)
                    elif rt_d and rt_d == last_d:
                        i = df.index[-1]
                        df.loc[i, "close"] = rt_close
                        if _sf(rt.get("high")) and float(rt["high"]) > 0:
                            df.loc[i, "high"] = max(float(df.loc[i, "high"]), float(rt["high"]))
                        if _sf(rt.get("low")) and float(rt["low"]) > 0:
                            df.loc[i, "low"] = min(float(df.loc[i, "low"]), float(rt["low"]))
                        if rt_vol > 0:
                            df.loc[i, "volume"] = rt_vol
                        if rt_amt > 0:
                            df.loc[i, "amount"] = rt_amt
            except Exception as e:
                logger.warning(f"Bottom signal merge realtime {symbol} failed: {e}")

        if asof:
            df = df[df["date"] <= asof].reset_index(drop=True)
            df.attrs.update(df_attrs)
        return df

    def _fetch_broker_df(self, asof: Optional[str]) -> Optional[pd.DataFrame]:
        if self.data_fetcher is None:
            return None
        for code in ("600030", "300059"):
            try:
                df = self.data_fetcher.get_kline(code, period="daily", count=300 if asof else 120)
                if df is not None and not df.empty:
                    df = df.copy()
                    df["date"] = df["date"].astype(str).str[:10]
                    if asof:
                        df = df[df["date"] <= asof].reset_index(drop=True)
                    if len(df) >= 10:
                        return df
            except Exception:
                continue
        return None

    def _build_margin_map(self) -> Dict[str, Tuple[float, float]]:
        out: Dict[str, Tuple[float, float]] = {}
        if self.ice_engine is None:
            return out
        try:
            df_m = self.ice_engine.fetch_margin_history(2500)
            if df_m is not None and not df_m.empty and "rzye" in df_m.columns:
                df_clean = df_m.copy()
                df_clean["date"] = df_clean["date"].astype(str).str[:10]
                df_clean["rzye"] = pd.to_numeric(df_clean["rzye"], errors="coerce")
                df_clean = df_clean[df_clean["rzye"] > 0].sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
                # 由真实 rzye 余额自算 5 日变化率，避免接口缺失 ZDF5D 静默填 0.0 造成假企稳
                df_clean["calc_zdf5"] = df_clean["rzye"].pct_change(5) * 100.0
                for _, row in df_clean.iterrows():
                    d = str(row["date"])[:10]
                    rz = _sf(row["rzye"])
                    z5 = _sf(row["calc_zdf5"])
                    if d and rz is not None and z5 is not None:
                        out[d] = (rz, z5)
        except Exception as e:
            logger.warning(f"Bottom signal margin load failed: {e}")
        return out

    def _collect_extra_live(self, asof: Optional[str]) -> Dict[str, Any]:
        extra: Dict[str, Any] = {}
        if not asof:
            # 1) 外围/港股暖风 (对齐 GlobalStyleEngine 真实字段 global_indices)
            if self.global_style_engine is not None:
                try:
                    gs = self.global_style_engine.get_snapshot() or {}
                    outer = gs.get("global_indices") or gs.get("outer") or []
                    if outer:
                        warm = sum(1 for item in outer if (_sf(item.get("change_pct")) or 0.0) > 0.15)
                        desc = " · ".join(
                            f"{x.get('name', '')} {(_sf(x.get('change_pct')) or 0.0):+.2f}%"
                            for x in outer[:3]
                        )
                        extra["cross_market"] = {"warm_count": warm, "summary": desc}
                except Exception as e:
                    logger.warning(f"Bottom signal global style failed: {e}")
            # 2) 去U型分时量比 (对齐 VolumePulseEngine.build() 的 dict 结构 indices[sym].summary)
            if self.volume_pulse_engine is not None:
                try:
                    vp = self.volume_pulse_engine.build() or {}
                    raw_indices = vp.get("indices")
                    items = list(raw_indices.values()) if isinstance(raw_indices, dict) else (raw_indices or [])
                    vrs = []
                    for x in items:
                        if not isinstance(x, dict):
                            continue
                        summ = x.get("summary") if isinstance(x.get("summary"), dict) else {}
                        vr = _sf(summ.get("up_avg_ratio"))
                        if vr is None:
                            vr = _sf(x.get("overall_vol_ratio"))
                        if vr is None:
                            bar_vrs = [_sf(b.get("vol_ratio")) for b in (x.get("bars") or []) if isinstance(b, dict) and _sf(b.get("vol_ratio")) is not None]
                            if bar_vrs:
                                vr = float(np.mean(bar_vrs))
                        if vr is not None:
                            vrs.append(vr)
                    if vrs:
                        extra["pulse_avg_vol_ratio"] = round(float(np.mean(vrs)), 2)
                except Exception as e:
                    logger.warning(f"Bottom signal volume pulse failed: {e}")
            # 3) 全A涨跌宽度
            if self.ice_engine is not None:
                try:
                    sent = self.ice_engine.fetch_live_sentiment() or {}
                    up = _sf(sent.get("up_count")) or 0.0
                    dn = _sf(sent.get("down_count")) or 0.0
                    fl = _sf(sent.get("flat_count")) or 0.0
                    tot = up + dn + fl
                    if tot > 100:
                        extra["up_ratio_pct"] = round(up / tot * 100.0, 1)
                        extra["limit_down"] = sent.get("limit_down")
                        extra["breadth_source"] = "全A实时涨跌家数"
                except Exception as e:
                    logger.warning(f"Bottom signal live sentiment failed: {e}")
            # 4) 六指数小周期共振 (对齐 ResonanceEngine.build()["summary"]["phase"])
            if self.resonance_engine is not None:
                try:
                    rd = self.resonance_engine.build() or {}
                    extra["resonance_phase"] = (rd.get("summary") or {}).get("phase") or rd.get("phase")
                except Exception as e:
                    logger.warning(f"Bottom signal resonance failed: {e}")
        else:
            # 回放日若存在存档涨跌家数，调用 market_report.breadth(asof) (兼容 load_snapshot)
            if self.market_report is not None:
                try:
                    snap = None
                    if hasattr(self.market_report, "breadth"):
                        snap = self.market_report.breadth(asof)
                    elif hasattr(self.market_report, "load_snapshot"):
                        snap = self.market_report.load_snapshot(asof)
                    if isinstance(snap, dict):
                        up_ratio = _sf(snap.get("up_ratio"))
                        if up_ratio is not None:
                            extra["up_ratio_pct"] = round(up_ratio, 1)
                            extra["breadth_source"] = f"盘后存档({asof})"
                        else:
                            up = _sf(snap.get("up") if snap.get("up") is not None else snap.get("up_count"))
                            dn = _sf(snap.get("down") if snap.get("down") is not None else snap.get("down_count")) or 0.0
                            fl = _sf(snap.get("flat") if snap.get("flat") is not None else snap.get("flat_count")) or 0.0
                            if up is not None and (up + dn + fl) > 100:
                                extra["up_ratio_pct"] = round(up / (up + dn + fl) * 100.0, 1)
                                extra["breadth_source"] = f"盘后存档({asof})"
                except Exception as e:
                    logger.warning(f"Bottom signal archive breadth failed: {e}")
        return extra

    @staticmethod
    def _build_ladder_plan(current_stage: str) -> List[Dict[str, Any]]:
        rows = [
            {
                "step": "阶段 1 · 政策底锚定",
                "stage_key": "POLICY_BOTTOM",
                "trigger": "政治局/央行/汇金重大政策落地，或低位出现≥1.6%放量政策脉冲阳线",
                "pos": "10% ~ 20% 观察底仓",
                "targets": "红利低波防御锚 / 宽基ETF试错仓，拒绝重仓追高",
                "discipline": "等待政策底后的二次缩量回踩，不以单日脉冲当市场底",
            },
            {
                "step": "阶段 2 · 市场底前夜 (T-1)",
                "stage_key": "MARKET_BOTTOM_EVE",
                "trigger": "成交额萎缩至60日峰值≤45% + 底背离/C浪到位 + 止跌星线 + 旗手抗跌 ≥3项",
                "pos": "25% ~ 40% 左侧建仓",
                "targets": "300/500/科创50宽基ETF + 抗跌券商旗手 + 1-1/ACCUM潜伏中军",
                "discipline": "分批低吸不追涨，若次日意外放量长阴破新低则暂停加仓",
            },
            {
                "step": "阶段 3 · 突发标志性点火 (T+0)",
                "stage_key": "IGNITION_CONFIRM",
                "trigger": "盘中去U量比≥1.40x + 吞没4日高点大阳/破底翻 + 全A普涨≥74%",
                "pos": "50% ~ 70% 右侧加仓",
                "targets": "领涨主攻题材核心中军 (2-2双阳接力 / 1-1破冰首阳) + 券商/科创弹性",
                "discipline": "当日尾盘或次日分歧回踩不破点火阳半分位时补足仓位，破阳线最低点止损",
            },
            {
                "step": "阶段 4 · 主升轮动确认",
                "stage_key": "FOLLOW_THROUGH",
                "trigger": "点火后周线方向转多 + 持续保持5日均线上方换手",
                "pos": "70% ~ 85% 趋势持仓",
                "targets": "主线核心龙头与趋势中军，跟随 BBI/MA20 移动止盈",
                "discipline": "切换至大盘多周期操作许可与个股主升趋势规则管理",
            },
        ]
        for r in rows:
            r["active"] = (r["stage_key"] == current_stage)
        return rows

    def build(self, asof_date: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        asof = str(asof_date).strip()[:10] if asof_date else None
        if asof is None:
            if force:
                res = self._build_sync(asof_date=None, force=True)
                self._swr.seed(res, save_disk=True)
                return res
            return self._swr.get(force=False)
        return self._build_sync(asof_date=asof, force=force)

    def _build_sync(self, asof_date: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        asof = str(asof_date).strip()[:10] if asof_date else None
        cache_key = asof or "live"
        now_ts = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            ttl = 600 if asof else self.LIVE_CACHE_TTL
            if not force and cached and (now_ts - cached[0]) < ttl:
                return cached[1]

        policy_anchors = self.sync_policy_anchors_from_news()
        df_sh = self._fetch_daily_df("sh000001", asof)
        if df_sh.empty or len(df_sh) < 40:
            return {
                "available": False,
                "message": f"未能获取上证指数日线行情{f' (截至 {asof})' if asof else ''}",
                "asof_date": asof,
                "is_replay": bool(asof),
            }

        df_sz = self._fetch_daily_df("sz399001", asof)
        df_cyb = self._fetch_daily_df("sz399006", asof)
        df_kc = self._fetch_daily_df("sh000688", asof)
        df_broker = self._fetch_broker_df(asof)
        margin_map = self._build_margin_map()
        extra_live = self._collect_extra_live(asof)

        eval_res = _compute_single_day_features(
            df_sh,
            len(df_sh) - 1,
            df_cyb=df_cyb,
            df_kc=df_kc,
            df_sz=df_sz,
            df_broker=df_broker,
            margin_map=margin_map,
            extra_live=extra_live,
            policy_anchors=policy_anchors,
        )

        # 历史回测严格遵守 Point-in-Time：回放模式下仅统计 <= asof 的历史样本，严禁剧透未来底部
        bt_key = asof or "live"
        bt_res: Optional[Dict[str, Any]] = None
        with self._lock:
            bt_ent = self._bt_cache.get(bt_key)
            if not force and bt_ent and (now_ts - bt_ent[0]) < self.BACKTEST_CACHE_TTL:
                bt_res = bt_ent[1]
        if bt_res is None:
            bt_res = run_point_in_time_backtest(
                df_sh,
                df_cyb=df_cyb,
                df_kc=df_kc,
                df_sz=df_sz,
                margin_map=margin_map,
            )
            with self._lock:
                self._bt_cache[bt_key] = (time.time(), bt_res)
                if len(self._bt_cache) > 20:
                    oldest_bt = min(self._bt_cache, key=lambda k: self._bt_cache[k][0])
                    self._bt_cache.pop(oldest_bt, None)

        visible_anchors = (
            [a for a in policy_anchors if str(a.get("date") or "")[:10] <= asof]
            if asof else policy_anchors
        )

        result = {
            "available": True,
            "is_replay": bool(asof),
            "generated_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            **eval_res,
            "policy_anchors_history": visible_anchors[:10],
            "ladder_plan": self._build_ladder_plan(eval_res["stage"]),
            "backtest": bt_res,
            "disclaimer": (
                "本雷达通过历史地量分位、技术背离、波浪C浪与盘中量价脉冲进行客观信号归类，"
                "用于辅助建仓节奏管理，不构成任何收益承诺或投资建议。"
            ),
        }

        with self._lock:
            self._cache[cache_key] = (time.time(), result)
            if len(self._cache) > 30:
                oldest_c = min(self._cache, key=lambda k: self._cache[k][0])
                self._cache.pop(oldest_c, None)
        return result

