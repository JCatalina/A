"""
机构资金建仓 / 出逃侦测与四维交叉预警引擎 (SmartMoneyEngine)

数据来源（全部免 Token 公开接口，严格区分代理估算与官方席位）：
1. 新浪个股分档资金流 (MoneyFlow.ssl_qsfx_lscjfb):
   - r0_net (超大单净额), r1_net (大单净额), r2_net (中单净额), r3_net (小单净额)
   - 注: 分档资金流本质为主动买卖挂单规模代理估算，并非真实机构账户持仓。
2. 东财交易所龙虎榜「机构专用」席位明细 (RPT_ORGANIZATION_TRADE_DETAILS):
   - 官方真实机构专用席位买入/卖出/净买额与上榜次数。
3. 东财大宗交易明细 (RPT_DATA_BLOCKTRADE):
   - 官方大宗成交额、折溢价率与买卖方机构专用席位标识。
4. 威科夫量价位置结构 (基于日K收盘/高低/成交量):
   - 60/120日价格位置分位、高位放量滞涨/长阴、低位缩量抗跌与 OBV 趋势背离。

严格合规与点时间纪律：
- 历史回放模式下严格按 <= asof_date 截断所有数据流、K线、龙虎榜与大宗交易，杜绝前视泄漏；
- 所有 HTTP Session 均设 trust_env=False 并配合线程锁与 throttled_request。
"""
from __future__ import annotations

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
import requests

from core.atomic_io import atomic_write_json
from core.cn_calendar import is_cn_trading_day, latest_completed_cn_trade_date, now_cn
from core.http_client import ThreadLocalHttpClient, get_request_priority, request_priority, throttled_request
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

DISCLAIMER_TEXT = (
    "口径声明：分档大单（超大单+大单）属于公开逐笔成交规模的代理估算，存在拆单与对倒噪音；"
    "龙虎榜「机构专用」与大宗交易为交易所官方披露数据。本模块仅做客观资金行为归类与风险提示，不构成投资建议。"
)

STATE_META: Dict[str, Tuple[str, str]] = {
    "HEAVY_EXIT": ("🚨 机构大幅出逃", "danger"),
    "DISTRIBUTION_WARN": ("⚠️ 高位派发 / 诱多预警", "warn"),
    "ACCUM_CONFIRMED": ("🟢 明确建仓 / 机构扫货", "bull"),
    "STEALTH_ACCUM": ("🧲 隐蔽吸筹 / 潜伏建仓", "stealth"),
    "WASH_OUT": ("🔄 震荡洗盘 / 筹码换手", "wash"),
    "NEUTRAL": ("⚖️ 资金均衡 / 无明显机构动作", "neutral"),
}


def _sf(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(x: Optional[float], n: int = 2) -> Optional[float]:
    return None if x is None else round(float(x), n)


def _norm_code(code: Any) -> str:
    s = str(code or "").strip().lower()
    for p in ("sh", "sz", "bj"):
        if s.startswith(p) and len(s) >= 8:
            s = s[2:]
    return s[:6]


def _is_multi_day_lhb(reason: Any) -> bool:
    s = str(reason or "")
    return ("连续" in s) or ("累计" in s) or ("三个交易日" in s) or ("三日" in s)


def _sina_symbol(code: str) -> str:
    c = _norm_code(code)
    if c.startswith(("4", "8", "92")):
        return f"bj{c}"
    if c.startswith(("6", "9", "5")):
        return f"sh{c}"
    return f"sz{c}"


def _calc_kline_context(kline_rows: List[Dict[str, Any]], asof_date: Optional[str] = None) -> Dict[str, Any]:
    """从日K线提取 60/120 日价格位置分位、5日涨跌、放量滞涨、低位抗跌与 OBV 趋势背离"""
    rows = [
        r for r in (kline_rows or [])
        if r.get("date") and (not asof_date or str(r["date"])[:10] <= asof_date)
    ]
    rows.sort(key=lambda x: str(x["date"])[:10])
    if len(rows) < 10:
        return {"available": False}

    closes = np.array([float(r.get("close") or 0.0) for r in rows], dtype=float)
    opens = np.array([float(r.get("open") or r.get("close") or 0.0) for r in rows], dtype=float)
    highs = np.array([float(r.get("high") or r.get("close") or 0.0) for r in rows], dtype=float)
    lows = np.array([float(r.get("low") or r.get("close") or 0.0) for r in rows], dtype=float)
    vols = np.array([float(r.get("volume") or 0.0) for r in rows], dtype=float)

    n = len(closes)
    c_last = float(closes[-1])
    w120 = closes[-min(120, n):]
    hi120, lo120 = float(np.max(w120)), float(np.min(w120))
    pos_120 = ((c_last - lo120) / (hi120 - lo120) * 100.0) if hi120 > lo120 else 50.0

    w60 = closes[-min(60, n):]
    hi60, lo60 = float(np.max(w60)), float(np.min(w60))
    pos_60 = ((c_last - lo60) / (hi60 - lo60) * 100.0) if hi60 > lo60 else 50.0

    ret_5d = ((c_last / float(closes[-6]) - 1.0) * 100.0) if n >= 6 and closes[-6] > 0 else 0.0
    ret_1d = ((c_last / float(closes[-2]) - 1.0) * 100.0) if n >= 2 and closes[-2] > 0 else 0.0

    # 近5日量价形态: 放量滞涨 / 巨量长阴 / 低位长下影抗跌
    # 剔除近5日自身以消除连续放量对20日均量基线的自包含稀释
    vol_base_slice = vols[-min(25, n):-5] if n >= 10 else (vols[:-1] if n > 1 else vols)
    vol_ma20 = float(np.mean(vol_base_slice)) if len(vol_base_slice) > 0 else float(np.mean(vols))
    vol_ma5 = float(np.mean(vols[-min(5, n):]))
    vol_ratio_5_20 = (vol_ma5 / vol_ma20) if vol_ma20 > 0 else 1.0

    stagnant_high_vol = False
    long_bear_heavy_vol = False
    lower_shadow_support = False
    for i in range(max(1, n - 5), n):
        span = max(highs[i] - lows[i], 1e-6)
        upper_shadow = (highs[i] - max(opens[i], closes[i])) / span
        lower_shadow = (min(opens[i], closes[i]) - lows[i]) / span
        day_ret = (closes[i] / closes[i - 1] - 1.0) * 100.0 if closes[i - 1] > 0 else 0.0
        vr = (vols[i] / vol_ma20) if vol_ma20 > 0 else 1.0
        if vr >= 1.45 and (upper_shadow >= 0.38 or (-0.8 <= day_ret <= 1.2 and closes[i] < opens[i])):
            stagnant_high_vol = True
        if vr >= 1.50 and day_ret <= -3.0 and closes[i] < opens[i]:
            long_bear_heavy_vol = True
        if lower_shadow >= 0.42 and day_ret >= -1.5:
            lower_shadow_support = True

    # 简易 OBV 近20日斜率 vs 价格20日涨跌背离
    obv = np.zeros(n, dtype=float)
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            obv[i] = obv[i - 1] + vols[i]
        elif closes[i] < closes[i - 1]:
            obv[i] = obv[i - 1] - vols[i]
        else:
            obv[i] = obv[i - 1]

    obv_bull_div = False
    obv_bear_div = False
    if n >= 20 and closes[-20] > 0:
        px_chg20 = (c_last / float(closes[-20]) - 1.0) * 100.0
        obv_recent = float(np.mean(obv[-5:]))
        obv_prior = float(np.mean(obv[-20:-10]))
        if px_chg20 <= -3.0 and obv_recent > obv_prior:
            obv_bull_div = True
        elif px_chg20 >= 6.0 and obv_recent < obv_prior:
            obv_bear_div = True

    ma20 = float(np.mean(closes[-min(20, n):]))
    above_ma20 = c_last >= ma20

    return {
        "available": True,
        "pos_120_pct": _r(pos_120, 1),
        "pos_60_pct": _r(pos_60, 1),
        "ret_5d_pct": _r(ret_5d, 2),
        "ret_1d_pct": _r(ret_1d, 2),
        "vol_ratio_5_20": _r(vol_ratio_5_20, 2),
        "stagnant_high_vol": stagnant_high_vol,
        "long_bear_heavy_vol": long_bear_heavy_vol,
        "lower_shadow_support": lower_shadow_support,
        "obv_bull_div": obv_bull_div,
        "obv_bear_div": obv_bear_div,
        "above_ma20": above_ma20,
    }


def evaluate_smart_money_state(
    code: str,
    flow_rows: List[Dict[str, Any]],
    kline_rows: Optional[List[Dict[str, Any]]] = None,
    lhb_rows: Optional[List[Dict[str, Any]]] = None,
    block_rows: Optional[List[Dict[str, Any]]] = None,
    asof_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    纯函数：四维交叉评估个股机构资金建仓/出逃行为状态（严格按 asof_date 截断，无网络 IO）。
    """
    norm = _norm_code(code)
    asof = str(asof_date).strip()[:10] if asof_date else None

    flows = [
        dict(r) for r in (flow_rows or [])
        if r.get("date") and (not asof or str(r["date"])[:10] <= asof)
    ]
    flows.sort(key=lambda x: str(x["date"])[:10])

    lhb = [
        dict(r) for r in (lhb_rows or [])
        if r.get("date") and (not asof or str(r["date"])[:10] <= asof)
    ]
    lhb.sort(key=lambda x: str(x["date"])[:10], reverse=True)

    blocks = [
        dict(r) for r in (block_rows or [])
        if r.get("date") and (not asof or str(r["date"])[:10] <= asof)
    ]
    blocks.sort(key=lambda x: str(x["date"])[:10], reverse=True)

    k_ctx = _calc_kline_context(kline_rows or [], asof_date=asof)

    if not flows and not lhb and not blocks:
        return {
            "available": False,
            "code": norm,
            "asof_date": asof,
            "is_replay": bool(asof),
            "state": "NEUTRAL",
            "state_label": STATE_META["NEUTRAL"][0],
            "alert_level": STATE_META["NEUTRAL"][1],
            "score": 0.0,
            "headline": "暂无该标的的分档资金流或机构席位披露数据",
            "action_hint": "请稍后重试或参考 K 线成交量与支撑压力位结构",
            "evidences": [],
            "metrics": {},
            "series": [],
            "lhb_records": [],
            "block_records": [],
            "disclaimer": DISCLAIMER_TEXT,
        }

    eff_asof = (
        flows[-1]["date"] if flows
        else (lhb[0]["date"] if lhb else blocks[0]["date"])
    )

    # 限制龙虎榜与大宗交易仅统计近 30 个自然日（相对 eff_asof）
    try:
        ref_dt = datetime.strptime(eff_asof[:10], "%Y-%m-%d")
        cut_30 = (ref_dt - timedelta(days=30)).strftime("%Y-%m-%d")
        lhb = [r for r in lhb if str(r["date"])[:10] >= cut_30]
        blocks = [r for r in blocks if str(r["date"])[:10] >= cut_30]
    except ValueError:
        pass

    # 同股同日多条上榜原因去重：优先保留单日异动记录；同类型则取净额绝对值更大者
    if lhb:
        lhb_by_day: Dict[str, Dict[str, Any]] = {}
        for r in lhb:
            d_key = str(r.get("date") or "")[:10]
            if not d_key:
                continue
            cur = lhb_by_day.get(d_key)
            if cur is None:
                lhb_by_day[d_key] = r
                continue
            cur_multi = _is_multi_day_lhb(cur.get("reason"))
            new_multi = _is_multi_day_lhb(r.get("reason"))
            if cur_multi and not new_multi:
                lhb_by_day[d_key] = r
            elif cur_multi == new_multi:
                if abs(float(r.get("net_buy_wan") or 0.0)) > abs(float(cur.get("net_buy_wan") or 0.0)):
                    lhb_by_day[d_key] = r
        lhb = sorted(lhb_by_day.values(), key=lambda x: str(x["date"])[:10], reverse=True)

    # --- 维度 A: 分档资金流指标 ---
    def _sum_slice(n_days: int, key: str) -> float:
        sl = flows[-n_days:] if flows else []
        return sum(float(x.get(key) or 0.0) for x in sl)

    main_1d_wan = _sum_slice(1, "main_net_wan")
    main_5d_wan = _sum_slice(5, "main_net_wan")
    main_10d_wan = _sum_slice(10, "main_net_wan")
    main_20d_wan = _sum_slice(20, "main_net_wan")
    super_5d_wan = _sum_slice(5, "super_net_wan")
    retail_5d_wan = _sum_slice(5, "retail_net_wan")
    total_5d_wan = _sum_slice(5, "total_amt_wan")
    total_20d_wan = _sum_slice(20, "total_amt_wan")

    main_ratio_5d = (main_5d_wan / total_5d_wan * 100.0) if total_5d_wan > 0 else 0.0
    main_ratio_20d = (main_20d_wan / total_20d_wan * 100.0) if total_20d_wan > 0 else 0.0

    inflow_days_5d = sum(1 for x in flows[-5:] if float(x.get("main_net_wan") or 0.0) > 0)
    outflow_days_5d = sum(1 for x in flows[-5:] if float(x.get("main_net_wan") or 0.0) < 0)

    streak = 0
    for x in reversed(flows):
        v = float(x.get("main_net_wan") or 0.0)
        if v > 0 and streak >= 0:
            streak += 1
        elif v < 0 and streak <= 0:
            streak -= 1
        else:
            break

    # 主力 vs 散户剪刀差背离（近5日任一日缺失小单 r3_net 时不触发剪刀差，避免口径混杂误判）
    has_retail_5d = bool(flows) and all(x.get("retail_net_wan") is not None for x in flows[-5:])
    scissor_bull = has_retail_5d and main_5d_wan > 0 and retail_5d_wan < 0 and main_ratio_5d >= 1.5
    scissor_bear = has_retail_5d and main_5d_wan < 0 and retail_5d_wan > 0 and main_ratio_5d <= -1.5

    # --- 维度 C: 龙虎榜机构专用 & 大宗交易 ---
    # 跨日多日累计榜防重复累加（覆盖节假日长间隔；若机构反手导致多日累计与前置单日反向，则剥离前置单日保留真实净变）
    flow_date_idx = {str(x.get("date") or "")[:10]: idx for idx, x in enumerate(flows)}
    single_day_entries: List[Tuple[str, Optional[datetime], float]] = []
    for r in lhb:
        if not _is_multi_day_lhb(r.get("reason")):
            d_str = str(r.get("date") or "")[:10]
            try:
                sdt = datetime.strptime(d_str, "%Y-%m-%d")
            except ValueError:
                sdt = None
            single_day_entries.append((d_str, sdt, float(r.get("net_buy_wan") or 0.0)))

    lhb_effective: List[Dict[str, Any]] = []
    lhb_org_net_wan = 0.0
    for r in lhb:
        net_val = float(r.get("net_buy_wan") or 0.0)
        if _is_multi_day_lhb(r.get("reason")) and single_day_entries:
            d_str = str(r.get("date") or "")[:10]
            try:
                rdt = datetime.strptime(d_str, "%Y-%m-%d")
            except ValueError:
                rdt = None
            r_idx = flow_date_idx.get(d_str)
            overlaps: List[float] = []
            for sd_str, sdt, s_net in single_day_entries:
                s_idx = flow_date_idx.get(sd_str)
                if r_idx is not None and s_idx is not None:
                    if 0 < (r_idx - s_idx) <= 3:
                        overlaps.append(s_net)
                elif rdt is not None and sdt is not None:
                    if 0 < (rdt - sdt).days <= 12:
                        overlaps.append(s_net)
            if overlaps:
                overlap_sum = sum(overlaps)
                if net_val * overlap_sum >= 0:
                    # 同向重叠：若多日累计绝对值未超过前置单日重叠和，说明无新增同向净额则剔除；
                    # 若超过（如前日+5000万、三日累计+8000万），剥离重叠后保留真实增量(+3000万)，使总和=8000万
                    if abs(net_val) <= abs(overlap_sum):
                        r["excluded_overlap"] = True
                        continue
                    net_val = net_val - overlap_sum
                else:
                    net_val = net_val - overlap_sum
        lhb_effective.append(r)
        lhb_org_net_wan += net_val

    lhb_buy_times = sum(int(r.get("buy_times") or 0) for r in lhb_effective)
    lhb_sell_times = sum(int(r.get("sell_times") or 0) for r in lhb_effective)

    org_block_buy_wan = 0.0
    org_block_sell_wan = 0.0
    org_block_prems: List[float] = []
    for b in blocks:
        amt = float(b.get("deal_amt_wan") or 0.0)
        prem = _sf(b.get("premium_pct"))
        buyer_org = "机构" in str(b.get("buyer") or "")
        seller_org = "机构" in str(b.get("seller") or "")
        if buyer_org and not seller_org:
            org_block_buy_wan += amt
            if prem is not None:
                org_block_prems.append(prem)
        elif seller_org and not buyer_org:
            org_block_sell_wan += amt
            if prem is not None:
                org_block_prems.append(prem)
        elif buyer_org and seller_org:
            if prem is not None:
                org_block_prems.append(prem)

    avg_block_prem = (sum(org_block_prems) / len(org_block_prems)) if org_block_prems else None

    # --- 四维交叉综合打分 (-100 ~ +100) ---
    score = 0.0
    evidences: List[Dict[str, str]] = []

    # 1) 资金流占比 & 持续性分 (±45)
    if flows:
        flow_score = max(-35.0, min(35.0, main_ratio_5d * 5.0))
        if main_ratio_20d >= 2.0 and main_ratio_5d > 0:
            flow_score += 6.0
        elif main_ratio_20d <= -2.0 and main_ratio_5d < 0:
            flow_score -= 6.0
        if streak >= 3:
            flow_score += 6.0
        elif streak <= -3:
            flow_score -= 6.0
        if scissor_bull:
            flow_score += 6.0
            evidences.append({
                "dim": "资金剪刀差",
                "tone": "bull",
                "text": f"近5日主力净流入 {main_5d_wan:+.0f}万（占比 {main_ratio_5d:+.2f}%），同期小单净流出 {retail_5d_wan:+.0f}万，大资金集中吸筹。",
            })
        elif scissor_bear:
            flow_score -= 6.0
            evidences.append({
                "dim": "资金剪刀差",
                "tone": "danger",
                "text": f"近5日主力净流出 {main_5d_wan:+.0f}万（占比 {main_ratio_5d:+.2f}%），而散户小单净接盘 {retail_5d_wan:+.0f}万，典型筹码派发结构。",
            })
        else:
            evidences.append({
                "dim": "分档资金流",
                "tone": "bull" if main_5d_wan > 0 else ("warn" if main_5d_wan < 0 else "neutral"),
                "text": f"近5日主力净额 {main_5d_wan:+.0f}万（净占比 {main_ratio_5d:+.2f}%），连续{'流入' if streak >= 0 else '流出'} {abs(streak)} 日。",
            })
        score += max(-45.0, min(45.0, flow_score))

    # 2) 威科夫量价位置结构分 (±28)
    pos_120 = float(k_ctx.get("pos_120_pct") or 50.0) if k_ctx.get("available") else 50.0
    ret_5d = float(k_ctx.get("ret_5d_pct") or 0.0) if k_ctx.get("available") else 0.0
    if k_ctx.get("available"):
        wy_score = 0.0
        if pos_120 >= 65.0 and (k_ctx.get("stagnant_high_vol") or k_ctx.get("long_bear_heavy_vol")):
            wy_score -= 18.0
            evidences.append({
                "dim": "量价警示",
                "tone": "danger",
                "text": f"股价处于近120日 {pos_120:.0f}% 高位区间，出现{'放量长阴' if k_ctx.get('long_bear_heavy_vol') else '放量滞涨/上影抛压'}，警惕派发。",
            })
        elif pos_120 <= 45.0 and (k_ctx.get("lower_shadow_support") or k_ctx.get("obv_bull_div")):
            wy_score += 16.0
            evidences.append({
                "dim": "量价吸筹",
                "tone": "bull",
                "text": f"股价处于近120日 {pos_120:.0f}% 低位区间，出现{'OBV底背离' if k_ctx.get('obv_bull_div') else '长下影探底承接'}，存在隐蔽吸筹痕迹。",
            })
        if k_ctx.get("obv_bear_div"):
            wy_score -= 10.0
            evidences.append({
                "dim": "OBV背离",
                "tone": "warn",
                "text": "近20日股价上行但 OBV 能量潮走低，量价存在顶背离隐患。",
            })
        elif k_ctx.get("obv_bull_div") and pos_120 > 45.0:
            wy_score += 8.0
        score += max(-28.0, min(28.0, wy_score))

    # 3) 官方龙虎榜「机构专用」硬证据 (±25)
    if lhb:
        if lhb_org_net_wan >= 1500.0:
            lhb_score = min(25.0, 12.0 + lhb_org_net_wan / 800.0)
            score += lhb_score
            evidences.append({
                "dim": "龙虎榜机构",
                "tone": "bull",
                "text": f"近30日龙虎榜「机构专用」席位净买入 {lhb_org_net_wan:+.0f}万（买{lhb_buy_times}次/卖{lhb_sell_times}次），官方机构真金白银介入。",
            })
        elif lhb_org_net_wan <= -1500.0:
            lhb_score = max(-25.0, -12.0 + lhb_org_net_wan / 800.0)
            score += lhb_score
            evidences.append({
                "dim": "龙虎榜机构",
                "tone": "danger",
                "text": f"近30日龙虎榜「机构专用」席位净卖出 {lhb_org_net_wan:+.0f}万（买{lhb_buy_times}次/卖{lhb_sell_times}次），官方机构明确兑现出逃。",
            })
        else:
            evidences.append({
                "dim": "龙虎榜机构",
                "tone": "neutral",
                "text": f"近30日龙虎榜机构专用净额 {lhb_org_net_wan:+.0f}万（买{lhb_buy_times}次/卖{lhb_sell_times}次），多空分歧换手。",
            })

    # 4) 官方大宗交易机构动向 (±12)
    if org_block_buy_wan > 0 or org_block_sell_wan > 0:
        if org_block_sell_wan > org_block_buy_wan * 1.5 and (avg_block_prem is None or avg_block_prem <= -5.0):
            score -= 10.0
            evidences.append({
                "dim": "大宗交易",
                "tone": "danger",
                "text": f"近30日机构大宗净卖出 {org_block_sell_wan:.0f}万（均折溢价 {avg_block_prem:+.1f}%），折价甩卖承压。" if avg_block_prem is not None else f"近30日机构大宗净卖出 {org_block_sell_wan:.0f}万。",
            })
        elif org_block_buy_wan > org_block_sell_wan * 1.5 and (avg_block_prem is None or avg_block_prem >= -2.5):
            score += 10.0
            evidences.append({
                "dim": "大宗交易",
                "tone": "bull",
                "text": f"近30日机构专用席位大宗平/溢价承接 {org_block_buy_wan:.0f}万（均折溢价 {avg_block_prem:+.1f}%）。" if avg_block_prem is not None else f"近30日机构专用大宗买入 {org_block_buy_wan:.0f}万。",
            })

    score = round(max(-100.0, min(100.0, score)), 1)

    # --- 六级行为状态判定 ---
    if (
        score <= -42.0
        or (pos_120 >= 65.0 and main_ratio_5d <= -3.5 and (k_ctx.get("stagnant_high_vol") or k_ctx.get("long_bear_heavy_vol") or scissor_bear))
        or (lhb_org_net_wan <= -3000.0 and main_5d_wan < 0)
    ):
        state = "HEAVY_EXIT"
        headline = "高位大单持续撤离或官方机构席位大额兑现，存在机构大幅出逃风险"
        action_hint = "建议严控仓位、不盲目抄底接飞刀，若持仓则借反弹逢高减仓并盯紧防守位。"
    elif (
        score <= -18.0
        or (pos_120 >= 60.0 and main_ratio_5d <= -2.0 and (ret_5d >= 2.0 or k_ctx.get("obv_bear_div") or k_ctx.get("stagnant_high_vol")))
        or (main_ratio_5d <= -4.5 and ret_5d <= -5.0 and main_1d_wan < 0)
    ):
        state = "DISTRIBUTION_WARN"
        headline = "股价处于中高位或弱势放量阶段且主力大单大幅净流出，警惕拉高派发与筹码兑现风险"
        action_hint = "不宜追高加仓，建议上移移动止盈位，观察后续能否重新放量回补大单。"
    elif (
        score >= 38.0
        or (score >= 12.0 and lhb_org_net_wan > -1500.0 and pos_120 <= 70.0 and main_ratio_5d >= 3.0 and inflow_days_5d >= 3)
        or (lhb_org_net_wan >= 3000.0 and main_5d_wan > 0)
    ):
        state = "ACCUM_CONFIRMED"
        headline = "大单连续净流入（或获官方机构席位净买入印证），机构呈现明确建仓扫货特征"
        action_hint = "资金共识偏强，可结合支撑位与分歧低吸区顺势跟踪，避免脱离均线过远追涨。"
    elif (
        (score >= 16.0 and (main_5d_wan >= 0 or (lhb_org_net_wan >= 1500.0 and main_ratio_5d > -2.0)))
        or (
            score >= 5.0
            and pos_120 <= 45.0
            and ret_5d <= 1.5
            and main_ratio_5d > -1.5
            and (main_5d_wan > 0 or main_10d_wan > 0 or k_ctx.get("obv_bull_div") or org_block_buy_wan >= 1500.0)
        )
    ):
        state = "STEALTH_ACCUM"
        headline = (
            "中高位区间主力大单仍维持温和净流入，筹码承接偏强"
            if pos_120 > 60.0
            else "低位区间大单温和回流或呈现量价底背离，疑似资金暗中隐蔽吸筹"
        )
        action_hint = "尚处于潜伏建仓阶段，建议纳入观察池等待放量突破确认后再右侧加仓。"
    elif k_ctx.get("available") and ret_5d < -1.0 and main_ratio_5d > -1.2 and k_ctx.get("above_ma20") and not k_ctx.get("long_bear_heavy_vol"):
        state = "WASH_OUT"
        headline = "股价短线回踩但未见大单恐慌撤离，筹码换手偏向良性震荡洗盘"
        action_hint = "盯紧 MA20 / 结构防守线承接强度，未破位前不盲目恐慌割肉。"
    else:
        state = "NEUTRAL"
        headline = "分档资金流与量价结构总体均衡，暂无显著机构单边建仓或出逃信号"
        action_hint = "按常规技术结构与大盘多周期许可执行。"

    state_label, alert_level = STATE_META[state]
    series_out = [
        {
            "date": x["date"],
            "main_net_wan": _r(x.get("main_net_wan"), 1),
            "super_net_wan": _r(x.get("super_net_wan"), 1),
            "retail_net_wan": _r(x.get("retail_net_wan"), 1),
            "main_ratio_pct": _r(x.get("main_ratio_pct"), 2),
        }
        for x in flows[-20:]
    ]

    return {
        "available": True,
        "code": norm,
        "asof_date": eff_asof,
        "is_replay": bool(asof),
        "state": state,
        "state_label": state_label,
        "alert_level": alert_level,
        "score": score,
        "headline": headline,
        "action_hint": action_hint,
        "evidences": evidences,
        "metrics": {
            "main_net_1d_wan": _r(main_1d_wan, 1),
            "main_net_5d_wan": _r(main_5d_wan, 1),
            "main_net_10d_wan": _r(main_10d_wan, 1),
            "main_net_20d_wan": _r(main_20d_wan, 1),
            "super_net_5d_wan": _r(super_5d_wan, 1),
            "retail_net_5d_wan": _r(retail_5d_wan, 1),
            "main_ratio_5d_pct": _r(main_ratio_5d, 2),
            "main_ratio_20d_pct": _r(main_ratio_20d, 2),
            "inflow_days_5d": inflow_days_5d,
            "outflow_days_5d": outflow_days_5d,
            "streak_days": streak,
            "pos_120_pct": k_ctx.get("pos_120_pct"),
            "ret_5d_pct": k_ctx.get("ret_5d_pct"),
            "lhb_org_net_30d_wan": _r(lhb_org_net_wan, 1),
            "lhb_buy_times_30d": lhb_buy_times,
            "lhb_sell_times_30d": lhb_sell_times,
            "org_block_buy_30d_wan": _r(org_block_buy_wan, 1),
            "org_block_sell_30d_wan": _r(org_block_sell_wan, 1),
        },
        "series": series_out,
        "lhb_records": lhb[:5],
        "block_records": blocks[:5],
        "disclaimer": DISCLAIMER_TEXT,
    }


def aggregate_market_org_leaderboard(
    raw_rows: List[Dict[str, Any]],
    target_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    纯函数：将东财龙虎榜机构专用明细列表聚合成当日「机构重仓扫货 TOP10 vs 机构大幅出逃 TOP10」。
    """
    asof = str(target_date).strip()[:10] if target_date else None
    valid: List[Dict[str, Any]] = []
    for item in raw_rows or []:
        if not isinstance(item, dict):
            continue
        d = str(item.get("TRADE_DATE") or item.get("date") or "").strip()[:10]
        if not d:
            continue
        if asof and d > asof:
            continue
        valid.append((d, item))

    if not valid:
        return {
            "available": False,
            "trade_date": asof,
            "is_replay": bool(asof),
            "org_buy_top": [],
            "org_sell_top": [],
            "total_org_net_yi": 0.0,
            "buy_count": 0,
            "sell_count": 0,
            "reason": "暂无符合日期口径的龙虎榜机构专用席位披露数据",
        }

    latest_date = max(d for d, _ in valid)
    day_items = [it for d, it in valid if d == latest_date]

    by_code: Dict[str, Dict[str, Any]] = {}
    for it in day_items:
        code = _norm_code(it.get("SECURITY_CODE") or it.get("code"))
        if not code:
            continue
        name = str(it.get("SECURITY_NAME_ABBR") or it.get("name") or f"标的{code}").strip()
        net_amt = _sf(it.get("NET_BUY_AMT")) or 0.0
        buy_amt = _sf(it.get("BUY_AMT")) or 0.0
        sell_amt = _sf(it.get("SELL_AMT")) or 0.0
        buy_t = int(it.get("BUY_TIMES") or 0)
        sell_t = int(it.get("SELL_TIMES") or 0)
        close_p = _sf(it.get("CLOSE_PRICE"))
        chg = _sf(it.get("CHANGE_RATE"))
        reason = str(it.get("EXPLANATION") or it.get("reason") or "").strip()
        is_multi = _is_multi_day_lhb(reason)

        cur = by_code.get(code)
        should_replace = False
        if cur is None:
            should_replace = True
        elif cur["is_multi_day"] and not is_multi:
            should_replace = True
        elif cur["is_multi_day"] == is_multi and abs(net_amt) > abs(cur["net_buy_yuan"]):
            should_replace = True

        if should_replace:
            by_code[code] = {
                "code": code,
                "name": name,
                "net_buy_yuan": net_amt,
                "buy_yuan": buy_amt,
                "sell_yuan": sell_amt,
                "buy_times": buy_t,
                "sell_times": sell_t,
                "close": close_p,
                "change_pct": chg,
                "reason": reason,
                "is_multi_day": is_multi,
            }

    rows = []
    total_net_yuan = 0.0
    single_day_net_yuan = 0.0
    buy_cnt = 0
    sell_cnt = 0
    single_day_buy_cnt = 0
    single_day_sell_cnt = 0
    multi_day_cnt = 0
    for r in by_code.values():
        net_yuan = r["net_buy_yuan"]
        total_net_yuan += net_yuan
        if net_yuan > 0:
            buy_cnt += 1
        elif net_yuan < 0:
            sell_cnt += 1
        if r["is_multi_day"]:
            multi_day_cnt += 1
        else:
            single_day_net_yuan += net_yuan
            if net_yuan > 0:
                single_day_buy_cnt += 1
            elif net_yuan < 0:
                single_day_sell_cnt += 1
        rows.append({
            "code": r["code"],
            "name": r["name"],
            "net_buy_wan": round(net_yuan / 1e4, 1),
            "buy_wan": round(r["buy_yuan"] / 1e4, 1),
            "sell_wan": round(r["sell_yuan"] / 1e4, 1),
            "buy_times": r["buy_times"],
            "sell_times": r["sell_times"],
            "close": _r(r["close"], 2),
            "change_pct": _r(r["change_pct"], 2),
            "reason": r["reason"],
            "is_multi_day": r["is_multi_day"],
        })

    buy_top = sorted([x for x in rows if x["net_buy_wan"] > 0], key=lambda x: -x["net_buy_wan"])[:10]
    sell_top = sorted([x for x in rows if x["net_buy_wan"] < 0], key=lambda x: x["net_buy_wan"])[:10]

    return {
        "available": True,
        "trade_date": latest_date,
        "is_replay": bool(asof),
        "org_buy_top": buy_top,
        "org_sell_top": sell_top,
        "total_org_net_yi": round(total_net_yuan / 1e8, 2),
        "buy_count": buy_cnt,
        "sell_count": sell_cnt,
        "single_day_org_net_yi": round(single_day_net_yuan / 1e8, 2),
        "single_day_buy_count": single_day_buy_cnt,
        "single_day_sell_count": single_day_sell_cnt,
        "multi_day_count": multi_day_cnt,
        "disclaimer": "交易所盘后披露之龙虎榜「机构专用」席位真实汇总（仅含上榜异动标的，已按同股同日多原因去重）。",
    }


def _detect_intraday_kline_shape(bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]], trade_date: str) -> Dict[str, Any]:
    """基于 30 分钟指数 K 线判定日内是否呈现 45° 阶梯单边出逃或单边逼空抢筹形态"""
    if not bars_by_code or not trade_date:
        return {"available": False, "shape": "normal", "shape_label": "常规震荡", "slope_45_exit": False, "slope_45_rally": False}

    details: List[Dict[str, Any]] = []
    exit_hits = 0
    rally_hits = 0
    for code, rows in bars_by_code.items():
        day_bars = [b for b in (rows or []) if str(b.get("date") or "").startswith(trade_date)]
        if len(day_bars) < 4:
            continue
        day_bars.sort(key=lambda x: str(x.get("date") or ""))
        hi = max(float(b.get("high") or b.get("close") or 0.0) for b in day_bars)
        lo = min(float(b.get("low") or b.get("close") or 0.0) for b in day_bars)
        o0 = float(day_bars[0].get("open") or day_bars[0].get("close") or 0.0)
        c_last = float(day_bars[-1].get("close") or 0.0)
        if hi <= lo or o0 <= 0:
            continue
        close_pos = (c_last - lo) / (hi - lo) * 100.0
        intraday_chg = (c_last / o0 - 1.0) * 100.0
        c0 = float(day_bars[0].get("close") or o0)
        down_steps = (1 if c0 < o0 else 0) + sum(
            1 for i in range(1, len(day_bars))
            if float(day_bars[i].get("close") or 0.0) < float(day_bars[i - 1].get("close") or 0.0)
        )
        up_steps = (1 if c0 > o0 else 0) + sum(
            1 for i in range(1, len(day_bars))
            if float(day_bars[i].get("close") or 0.0) > float(day_bars[i - 1].get("close") or 0.0)
        )
        n_steps = len(day_bars)
        total_path = abs(c0 - o0) + sum(
            abs(float(day_bars[i].get("close") or 0.0) - float(day_bars[i - 1].get("close") or 0.0))
            for i in range(1, len(day_bars))
        )
        path_eff = (abs(c_last - o0) / total_path) if total_path > 1e-6 else 0.0
        # 区分高波动双创指数与主板宽基的日内单边涨跌幅阈值
        is_high_beta = str(code).lower() in ("sz399006", "sh000688", "399006", "000688")
        exit_chg_th = -1.6 if is_high_beta else -0.9
        rally_chg_th = 2.0 if is_high_beta else 1.2
        is_exit = close_pos <= 22.0 and intraday_chg <= exit_chg_th and (down_steps / n_steps) >= 0.55 and path_eff >= 0.45
        is_rally = close_pos >= 78.0 and intraday_chg >= rally_chg_th and (up_steps / n_steps) >= 0.55 and path_eff >= 0.45
        if is_exit:
            exit_hits += 1
        if is_rally:
            rally_hits += 1
        details.append({
            "code": code,
            "close_pos_pct": round(close_pos, 1),
            "intraday_chg_pct": round(intraday_chg, 2),
            "down_steps": down_steps,
            "up_steps": up_steps,
            "path_efficiency": round(path_eff, 2),
            "bars": len(day_bars),
        })

    if not details:
        return {"available": False, "shape": "normal", "shape_label": "常规震荡", "slope_45_exit": False, "slope_45_rally": False}

    # 多指数方向相反时判定为剧烈分化，避免单指数一票否决
    slope_45_exit = exit_hits >= 1 and rally_hits == 0
    slope_45_rally = rally_hits >= 1 and exit_hits == 0
    if slope_45_exit:
        shape = "slope_45_exit"
        label = "📉 日内 45° 阶梯单边下砸出逃"
    elif slope_45_rally:
        shape = "slope_45_rally"
        label = "🚀 日内单边逼空抢筹推升"
    elif exit_hits >= 1 and rally_hits >= 1:
        shape = "divergent"
        label = "🔀 日内指数风格剧烈分化"
    else:
        shape = "normal"
        label = "⚖️ 日内常规震荡分化"
    return {
        "available": True,
        "shape": shape,
        "shape_label": label,
        "slope_45_exit": slope_45_exit,
        "slope_45_rally": slope_45_rally,
        "indices": details,
    }


def parse_ths_industry_flow_html(html: str) -> List[Dict[str, Any]]:
    """解析同花顺数据中心行业资金流 HTML 表格行（提取行业、涨跌幅、流入/流出/净额亿元及公司家数）"""
    if not html:
        return []
    ths = [re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", x)) for x in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]
    idx_in = next((i for i, h in enumerate(ths) if "流入资金" in h or "流入" in h), 4)
    idx_out = next((i for i, h in enumerate(ths) if "流出资金" in h or "流出" in h), 5)
    idx_net = next((i for i, h in enumerate(ths) if "净额" in h), 6)
    idx_cnt = next((i for i, h in enumerate(ths) if "公司家数" in h or "家数" in h), 7)
    idx_pct = next((i for i, h in enumerate(ths) if "涨跌幅" in h), 3)

    rows: List[Dict[str, Any]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        tds = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(tds) <= max(idx_net, idx_in, idx_out) or not tds[0].isdigit():
            continue
        name = tds[1]
        if not name:
            continue
        in_v = _sf(tds[idx_in])
        out_v = _sf(tds[idx_out])
        net_v = _sf(tds[idx_net])
        if net_v is None:
            continue
        pct_s = tds[idx_pct].replace("%", "") if idx_pct < len(tds) else ""
        cnt_v = int(tds[idx_cnt]) if (idx_cnt < len(tds) and tds[idx_cnt].isdigit()) else 0
        rows.append({
            "name": name,
            "change_pct": _r(_sf(pct_s), 2),
            "in_yi": round(in_v or 0.0, 2),
            "out_yi": round(out_v or 0.0, 2),
            "net_yi": round(net_v, 2),
            "stock_count": cnt_v,
        })
    return rows


def merge_ths_industry_pages(
    pages_rows: List[List[Dict[str, Any]]],
    trade_date: str,
    min_industries: int = 1,
) -> Dict[str, Any]:
    """合并同花顺行业资金流降序/升序双页，去重覆盖全部 90 个行业（~5600+ 只全A股票）"""
    by_name: Dict[str, Dict[str, Any]] = {}
    for page in pages_rows or []:
        for it in page or []:
            nm = str(it.get("name") or "").strip()
            if nm:
                by_name[nm] = dict(it)

    if not by_name or len(by_name) < max(1, int(min_industries)):
        return {
            "available": False,
            "trade_date": trade_date,
            "total_industries": len(by_name),
            "reason": f"同花顺行业覆盖不足 ({len(by_name)}/{min_industries})",
        }

    vals = list(by_name.values())
    tot_in = round(sum(x.get("in_yi", 0.0) for x in vals), 2)
    tot_out = round(sum(x.get("out_yi", 0.0) for x in vals), 2)
    tot_net = round(sum(x.get("net_yi", 0.0) for x in vals), 2)
    tot_stocks = sum(int(x.get("stock_count") or 0) for x in vals)
    in_inds = sum(1 for x in vals if x.get("net_yi", 0.0) > 0)
    out_inds = sum(1 for x in vals if x.get("net_yi", 0.0) < 0)

    top_in = sorted([x for x in vals if x.get("net_yi", 0.0) > 0], key=lambda x: -x["net_yi"])[:8]
    top_out = sorted([x for x in vals if x.get("net_yi", 0.0) < 0], key=lambda x: x["net_yi"])[:8]

    return {
        "available": True,
        "trade_date": trade_date,
        "source": "ths_90_industries",
        "total_industries": len(vals),
        "total_stocks": tot_stocks,
        "total_in_yi": tot_in,
        "total_out_yi": tot_out,
        "total_net_yi": tot_net,
        "inflow_industries": in_inds,
        "outflow_industries": out_inds,
        "top_inflow_industries": top_in,
        "top_outflow_industries": top_out,
    }


def aggregate_core_market_flow(
    stock_flows: List[Dict[str, Any]],
    target_date: Optional[str] = None,
    index_bars: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ths_history: Optional[Dict[str, Dict[str, Any]]] = None,
    em_history: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    纯函数：聚合全 A 行业全覆盖资金流（同花顺 90 行业 ~5666 只主口径）+ 东方财富历史大盘资金流（em_full）+ 核心活跃 240 股结构（辅助）。
    严格按 <= target_date 截断。
    """
    asof = str(target_date).strip()[:10] if target_date else None
    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for st in stock_flows or []:
        code = _norm_code(st.get("code"))
        name = str(st.get("name") or code).strip()
        for row in st.get("flows") or []:
            d = str(row.get("date") or "").strip()[:10]
            if not d or (asof and d > asof):
                continue
            by_date.setdefault(d, []).append({
                "code": code,
                "name": name,
                "main_net_wan": float(row.get("main_net_wan") or 0.0),
                "super_net_wan": float(row.get("super_net_wan") or 0.0),
                "retail_net_wan": float(row.get("retail_net_wan") or 0.0),
                "total_amt_wan": float(row.get("total_amt_wan") or 0.0),
                "change_pct": _sf(row.get("change_pct")),
            })

    ths_map = ths_history or {}
    em_map = em_history or {}
    archive_dates = sorted({
        *(k for k, v in ths_map.items() if isinstance(v, dict) and v.get("available") and (not asof or k <= asof)),
        *(k for k, v in em_map.items() if isinstance(v, dict) and v.get("main_yi") is not None and (not asof or k <= asof)),
    })

    if not by_date and not archive_dates:
        return {
            "available": False,
            "trade_date": asof,
            "is_replay": bool(asof),
            "reason": "暂无全市场核心主战场分档资金流数据",
        }

    sorted_dates = sorted(set(by_date.keys()) | set(archive_dates))
    latest_date = sorted_dates[-1]
    prev_date = sorted_dates[-2] if len(sorted_dates) >= 2 else None

    def _summarize_day(d: str) -> Dict[str, Any]:
        pts = by_date.get(d) or []
        cnt = len(pts)
        main_yi = sum(p["main_net_wan"] for p in pts) / 1e4
        super_yi = sum(p["super_net_wan"] for p in pts) / 1e4
        retail_yi = sum(p["retail_net_wan"] for p in pts) / 1e4
        amt_yi = sum(p["total_amt_wan"] for p in pts) / 1e4
        in_cnt = sum(1 for p in pts if p["main_net_wan"] > 0)
        out_cnt = sum(1 for p in pts if p["main_net_wan"] < 0)
        vals = sorted(p["main_net_wan"] for p in pts)
        if not cnt:
            mid = 0.0
        elif cnt % 2 == 1:
            mid = vals[cnt // 2]
        else:
            mid = (vals[cnt // 2 - 1] + vals[cnt // 2]) / 2.0
        chgs = [p["change_pct"] for p in pts if p["change_pct"] is not None]
        avg_chg = (sum(chgs) / len(chgs)) if chgs else None
        return {
            "date": d,
            "sample_count": cnt,
            "total_amt_yi": round(amt_yi, 1),
            "main_net_yi": round(main_yi, 2),
            "super_net_yi": round(super_yi, 2),
            "retail_net_yi": round(retail_yi, 2),
            "main_ratio_pct": round((main_yi / amt_yi * 100.0) if amt_yi > 0 else 0.0, 2),
            "inflow_count": in_cnt,
            "outflow_count": out_cnt,
            "inflow_breadth_pct": round((in_cnt / cnt * 100.0) if cnt > 0 else 0.0, 1),
            "median_main_wan": round(mid, 1),
            "avg_change_pct": _r(avg_chg, 2),
        }

    series = [_summarize_day(d) for d in sorted_dates[-10:]]
    for pt in series:
        td = pt["date"]
        ths_d = ths_map.get(td) if isinstance(ths_map.get(td), dict) and ths_map.get(td).get("available") else None
        em_d = em_map.get(td) if isinstance(em_map.get(td), dict) and em_map.get(td).get("main_yi") is not None else None
        if ths_d is not None:
            pt["ths_net_yi"] = ths_d.get("total_net_yi")
            pt["em_net_yi"] = em_d.get("main_yi") if em_d is not None else None
            pt["display_net_yi"] = ths_d.get("total_net_yi")
            pt["net_source"] = "ths_full"
        elif em_d is not None:
            pt["ths_net_yi"] = None
            pt["em_net_yi"] = em_d.get("main_yi")
            pt["display_net_yi"] = em_d.get("main_yi")
            pt["net_source"] = "em_full"
        else:
            pt["ths_net_yi"] = None
            pt["em_net_yi"] = None
            pt["display_net_yi"] = pt["main_net_yi"]
            pt["net_source"] = "core_240"

    cur = series[-1]
    prev_s = series[-2] if len(series) >= 2 else {}
    day_pts = by_date.get(latest_date) or []
    ths_cur = ths_map.get(latest_date) if isinstance(ths_map.get(latest_date), dict) and ths_map.get(latest_date).get("available") else None
    ths_prev = ths_map.get(prev_date) if (prev_date and isinstance(ths_map.get(prev_date), dict) and ths_map.get(prev_date).get("available")) else None
    em_raw_cur = em_map.get(latest_date) if isinstance(em_map.get(latest_date), dict) and em_map.get(latest_date).get("main_yi") is not None else None
    em_cur = (
        {**em_raw_cur, "available": True, "total_net_yi": em_raw_cur.get("main_yi")}
        if em_raw_cur is not None else None
    )
    em_prev = em_map.get(prev_date) if (prev_date and isinstance(em_map.get(prev_date), dict) and em_map.get(prev_date).get("main_yi") is not None) else None
    # 若 prev_date 恰好无全A存档，向前查找最近一个全A历史存档供环比展示
    prev_full_net_yi = (
        ths_prev.get("total_net_yi") if ths_prev
        else (em_prev.get("main_yi") if em_prev else None)
    )
    if prev_full_net_yi is None:
        earlier_arch = [d for d in archive_dates if d < latest_date]
        if earlier_arch:
            ed = earlier_arch[-1]
            if isinstance(ths_map.get(ed), dict) and ths_map[ed].get("available"):
                prev_full_net_yi = ths_map[ed].get("total_net_yi")
            elif isinstance(em_map.get(ed), dict) and em_map[ed].get("main_yi") is not None:
                prev_full_net_yi = em_map[ed].get("main_yi")

    top_inflow = [
        {
            "code": p["code"],
            "name": p["name"],
            "main_net_wan": round(p["main_net_wan"], 1),
            "main_net_yi": round(p["main_net_wan"] / 1e4, 2),
            "total_amt_yi": round(p["total_amt_wan"] / 1e4, 2),
            "change_pct": _r(p["change_pct"], 2),
        }
        for p in sorted(day_pts, key=lambda x: -x["main_net_wan"])[:8]
    ]
    top_outflow = [
        {
            "code": p["code"],
            "name": p["name"],
            "main_net_wan": round(p["main_net_wan"], 1),
            "main_net_yi": round(p["main_net_wan"] / 1e4, 2),
            "total_amt_yi": round(p["total_amt_wan"] / 1e4, 2),
            "change_pct": _r(p["change_pct"], 2),
        }
        for p in sorted(day_pts, key=lambda x: x["main_net_wan"])[:8]
    ]

    shape_info = _detect_intraday_kline_shape(index_bars, latest_date)
    main_yi = cur["main_net_yi"]
    main_ratio = cur["main_ratio_pct"]
    breadth = cur["inflow_breadth_pct"]
    med_w = cur["median_main_wan"]
    slope_exit = bool(shape_info.get("slope_45_exit"))
    slope_rally = bool(shape_info.get("slope_45_rally"))

    # 主判定优先采纳「同花顺全A 90行业全覆盖资金流」（消除新浪分档流系统性正向偏置，兼顾绝对额与成交占比归一化）
    if ths_cur is not None:
        t_net = float(ths_cur.get("total_net_yi") or 0.0)
        t_in_amt = float(ths_cur.get("total_in_yi") or 0.0)
        t_out_amt = float(ths_cur.get("total_out_yi") or 0.0)
        t_turnover = t_in_amt + t_out_amt
        t_ratio = (t_net / t_turnover * 100.0) if t_turnover > 0 else 0.0
        t_in_i = int(ths_cur.get("inflow_industries") or 0)
        t_out_i = int(ths_cur.get("outflow_industries") or 0)
        t_inds = int(ths_cur.get("total_industries") or 90)
        t_stocks = int(ths_cur.get("total_stocks") or 5600)
        avg_c = cur["avg_change_pct"]
        avg_c_txt = (
            f"，核心股均{'涨' if avg_c >= 0 else '跌'} {avg_c:+.2f}%"
            if avg_c is not None else ""
        )
        if (
            t_net <= -150.0
            or (t_turnover > 0 and t_ratio <= -1.8 and t_net <= -60.0)
            or (t_net <= -80.0 and (slope_exit or t_out_i > t_in_i))
        ):
            m_state, m_label, m_level = "UNILATERAL_EXIT", "🚨 全A主力大幅净流出", "danger"
            m_headline = (
                f"同花顺全A（{t_inds}行业 / {t_stocks}股）主力资金大幅净流出 {t_net:+.2f} 亿"
                f"（流入 {t_in_i} 行业 / 流出 {t_out_i} 行业）{avg_c_txt}，"
                "全市场呈现显著抛压兑现态势。"
            )
        elif t_net <= -40.0 or (t_net < 0 and t_out_i >= t_in_i):
            m_state, m_label, m_level = "MILD_OUTFLOW", "⚠️ 全A主力偏空净流出", "warn"
            m_headline = (
                f"同花顺全A（{t_inds}行业 / {t_stocks}股）主力净流出 {t_net:+.2f} 亿"
                f"（流入 {t_in_i} 行业 / 流出 {t_out_i} 行业），整体资金偏谨慎承压。"
            )
        elif (
            t_net >= 150.0
            or (t_turnover > 0 and t_ratio >= 1.8 and t_net >= 60.0)
            or (t_net >= 80.0 and (slope_rally or t_in_i > t_out_i))
        ):
            m_state, m_label, m_level = "BROAD_ACCUM", "🟢 全A主力大幅净流入", "bull"
            m_headline = (
                f"同花顺全A（{t_inds}行业 / {t_stocks}股）主力大幅净流入 {t_net:+.2f} 亿"
                f"（流入 {t_in_i} 行业 / 流出 {t_out_i} 行业），市场呈资金积极买入态势。"
            )
        elif t_net >= 40.0 or (t_net > 0 and t_in_i > t_out_i):
            m_state, m_label, m_level = "MILD_INFLOW", "🟡 全A主力温和净流入", "bull"
            m_headline = (
                f"同花顺全A（{t_inds}行业 / {t_stocks}股）主力温和净流入 {t_net:+.2f} 亿"
                f"（流入 {t_in_i} 行业 / 流出 {t_out_i} 行业），资金小幅占优。"
            )
        else:
            m_state, m_label, m_level = "BALANCED", "⚖️ 全A资金均衡拉锯", "neutral"
            m_headline = (
                f"同花顺全A（{t_inds}行业 / {t_stocks}股）主力净额 {t_net:+.2f} 亿"
                f"（流入 {t_in_i} 行业 / 流出 {t_out_i} 行业），板块结构轮动为主。"
            )
    elif em_cur is not None:
        e_net = float(em_cur.get("main_yi") or 0.0)
        e_sup = em_cur.get("super_yi")
        sup_txt = f"（超大单 {float(e_sup):+.1f} 亿）" if e_sup is not None else ""
        if e_net <= -200.0 or (e_net <= -100.0 and slope_exit):
            m_state, m_label, m_level = "UNILATERAL_EXIT", "🚨 东财沪深主力大幅净流出", "danger"
            m_headline = f"东方财富沪深两市主力大幅净流出 {e_net:+.2f} 亿{sup_txt}，市场抛压沉重。"
        elif e_net <= -50.0:
            m_state, m_label, m_level = "MILD_OUTFLOW", "⚠️ 东财沪深主力净流出", "warn"
            m_headline = f"东方财富沪深两市主力净流出 {e_net:+.2f} 亿{sup_txt}，大资金偏谨慎。"
        elif e_net >= 200.0 or (e_net >= 100.0 and slope_rally):
            m_state, m_label, m_level = "BROAD_ACCUM", "🟢 东财沪深主力大幅净流入", "bull"
            m_headline = f"东方财富沪深两市主力大幅净流入 {e_net:+.2f} 亿{sup_txt}，大资金共振买入。"
        elif e_net >= 50.0:
            m_state, m_label, m_level = "MILD_INFLOW", "🟡 东财沪深主力温和净流入", "bull"
            m_headline = f"东方财富沪深两市主力净流入 {e_net:+.2f} 亿{sup_txt}，资金小幅占优。"
        else:
            m_state, m_label, m_level = "BALANCED", "⚖️ 东财沪深资金震荡拉锯", "neutral"
            m_headline = f"东方财富沪深两市主力净额 {e_net:+.2f} 亿{sup_txt}，整体均衡。"
    elif (breadth >= 65.0 and (main_yi >= 200.0 or main_ratio >= 5.0)) or ((main_yi >= 120.0 or main_ratio >= 3.5) and slope_rally):
        m_state, m_label, m_level = "BROAD_ACCUM", "🟢 主战场全线共振抢筹", "bull"
        m_headline = (
            f"核心 {cur['sample_count']} 股主力大幅净流入 {main_yi:+.1f} 亿，"
            f"{cur['inflow_count']} 只净流入（占比 {breadth:.1f}%），单股中位 {med_w:+.0f} 万，呈现大资金共振扫货态势。"
        )
    elif (slope_exit and cur["outflow_count"] > cur["inflow_count"] and (main_yi < 0 or med_w <= -4000.0)) or (
        breadth <= 40.0 and (main_yi <= -100.0 or main_ratio <= -3.5)
    ):
        m_state, m_label, m_level = "UNILATERAL_EXIT", "🚨 主战场放量单边出逃", "danger"
        m_headline = (
            f"核心 {cur['sample_count']} 股主力净流出 {main_yi:+.1f} 亿，"
            f"{cur['outflow_count']} 只出逃（仅 {breadth:.1f}% 流入），单股中位 {med_w:+.0f} 万"
            + ("，叠加大盘 30m 阶梯 45° 下砸结构，警示筹码集中兑现。" if slope_exit else "，核心权重明显失血。")
        )
    elif breadth <= 40.0 and med_w <= -3500.0:
        m_state, m_label, m_level = "WEIGHT_MASKED_EXIT", "⚠️ 权重护盘掩盖多数失血", "warn"
        m_headline = (
            f"虽然热门股净额为 {main_yi:+.1f} 亿，但核心池仅 {breadth:.1f}% 股票流入（单股中位 {med_w:+.0f} 万），"
            "存在少数大票托指数、多数核心标的派发风险。"
        )
    elif breadth >= 52.0 and (main_yi >= 40.0 or main_ratio >= 1.2):
        m_state, m_label, m_level = "MILD_INFLOW", "🟡 主战场温和净流入", "bull"
        m_headline = f"核心 {cur['sample_count']} 股主力温和净流入 {main_yi:+.1f} 亿（流入占比 {breadth:.1f}%），资金小幅占优。"
    elif (main_yi <= -40.0 or main_ratio <= -1.2) or (breadth <= 42.0 and med_w < 0):
        m_state, m_label, m_level = "MILD_OUTFLOW", "⚠️ 主战场震荡偏弱流出", "warn"
        m_headline = f"核心 {cur['sample_count']} 股主力净流出 {main_yi:+.1f} 亿（流入占比 {breadth:.1f}%），资金偏谨慎。"
    else:
        m_state, m_label, m_level = "BALANCED", "⚖️ 主战场结构均衡拉锯", "neutral"
        m_headline = f"核心 {cur['sample_count']} 股主力净额 {main_yi:+.1f} 亿（流入 {cur['inflow_count']} / 流出 {cur['outflow_count']}），板块轮动为主。"

    ths_history_list = []
    ledger_by_date: Dict[str, Dict[str, Any]] = {}
    if ths_map:
        for td_k in sorted(ths_map.keys(), reverse=True):
            if td_k > latest_date:
                continue
            item = ths_map.get(td_k)
            if isinstance(item, dict) and item.get("available"):
                row_obj = {
                    "trade_date": td_k,
                    "net_source": "ths_full",
                    "source_label": "同花顺全A",
                    "total_net_yi": item.get("total_net_yi"),
                    "total_in_yi": item.get("total_in_yi"),
                    "total_out_yi": item.get("total_out_yi"),
                    "total_industries": item.get("total_industries"),
                    "total_stocks": item.get("total_stocks"),
                    "inflow_industries": item.get("inflow_industries"),
                    "outflow_industries": item.get("outflow_industries"),
                    "top_in_name": (item.get("top_inflow_industries") or [{}])[0].get("name"),
                    "top_in_net_yi": (item.get("top_inflow_industries") or [{}])[0].get("net_yi"),
                    "top_out_name": (item.get("top_outflow_industries") or [{}])[0].get("name"),
                    "top_out_net_yi": (item.get("top_outflow_industries") or [{}])[0].get("net_yi"),
                    "is_final_close": bool(item.get("is_final_close")),
                    "closed_at": item.get("closed_at"),
                }
                if len(ths_history_list) < 30:
                    ths_history_list.append(row_obj)
                ledger_by_date[td_k] = row_obj

    if em_map:
        for td_k in sorted(em_map.keys(), reverse=True):
            if td_k > latest_date:
                continue
            em_it = em_map.get(td_k)
            if not isinstance(em_it, dict) or em_it.get("main_yi") is None:
                continue
            if td_k in ledger_by_date:
                ledger_by_date[td_k]["em_net_yi"] = em_it.get("main_yi")
                continue
            ledger_by_date[td_k] = {
                "trade_date": td_k,
                "net_source": "em_full",
                "source_label": "东财沪深",
                "total_net_yi": em_it.get("main_yi"),
                "super_yi": em_it.get("super_yi"),
                "small_yi": em_it.get("small_yi"),
                "is_final_close": True,
                "closed_at": em_it.get("source") or "东财历史档案",
            }

    history_ledger = [ledger_by_date[k] for k in sorted(ledger_by_date.keys(), reverse=True)[:40]]

    return {
        "available": True,
        "trade_date": latest_date,
        "prev_date": prev_date,
        "is_replay": bool(asof),
        "primary_source": "ths_full" if ths_cur is not None else ("em_full" if em_cur is not None else "core_240"),
        "ths_flow": ths_cur,
        "em_flow": em_cur,
        "ths_history_list": ths_history_list,
        "history_ledger": history_ledger,
        "prev_ths_net_yi": prev_full_net_yi,
        "sample_count": cur["sample_count"],
        "total_amt_yi": cur["total_amt_yi"],
        "main_net_yi": main_yi,
        "super_net_yi": cur["super_net_yi"],
        "retail_net_yi": cur["retail_net_yi"],
        "main_ratio_pct": cur["main_ratio_pct"],
        "inflow_count": cur["inflow_count"],
        "outflow_count": cur["outflow_count"],
        "inflow_breadth_pct": breadth,
        "median_main_wan": med_w,
        "avg_change_pct": cur["avg_change_pct"],
        "prev_main_net_yi": prev_s.get("main_net_yi"),
        "prev_super_net_yi": prev_s.get("super_net_yi"),
        "intraday_shape": shape_info,
        "market_state": m_state,
        "market_state_label": m_label,
        "market_alert_level": m_level,
        "headline": m_headline,
        "top_inflow": top_inflow,
        "top_outflow": top_outflow,
        "daily_series": series,
        "disclaimer": (
            "主口径说明：全市场净流入优先采用同花顺数据中心全部 90 个行业汇总（覆盖 ~5600+ 只全A标的，逐日自动存档）；"
            "新浪前 240 只热门股分档流存在系统性正向偏置，仅作局部权重结构参考。"
        ),
    }


class SmartMoneyEngine:
    """机构资金建仓 / 出逃分析与全市场龙虎榜机构榜引擎"""

    def __init__(
        self,
        data_fetcher=None,
        ths_store_path: Optional[str] = None,
        em_store_path: Optional[str] = None,
        intraday_dir: Optional[str] = None,
        pool_store_path: Optional[str] = None,
    ) -> None:
        self.data_fetcher = data_fetcher
        cache_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
        self._ths_store_path = ths_store_path or os.path.join(cache_root, "ths_market_flow_history.json")
        self._em_store_path = em_store_path or os.path.join(cache_root, "em_market_flow_history.json")
        self._intraday_dir = intraday_dir or os.path.join(cache_root, "intraday")
        self._pool_store_path = pool_store_path or os.path.join(cache_root, "core_pool_history.json")
        self._http = ThreadLocalHttpClient(
            pool_size=16,
            default_timeout=8.0,
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
                "Referer": "https://data.eastmoney.com/",
            },
        )
        self._cache_lock = threading.RLock()
        self._disk_lock = threading.RLock()
        self._stock_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._lhb_board_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._core_flow_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._hist_pool_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._rt_map_cache: Tuple[float, str, Dict[str, Dict[str, Any]]] = (0.0, "", {})
        self._ths_cache: Tuple[float, Dict[str, Any]] = (0.0, {})
        self._em_sync_fail_ts: float = 0.0
        self._swr_lock = threading.Lock()
        self._swr_inflight: set = set()
        self._live_dir = os.path.join(cache_root, "live")
        self._core_flow_snapshot_path = os.path.join(self._live_dir, "smart_money_core_flow.json")
        self._lhb_snapshot_path = os.path.join(self._live_dir, "smart_money_org_lhb.json")
        self._hydrate_live_snapshots()

    def _hydrate_live_snapshots(self) -> None:
        now_ts = time.time()
        for path, cache_dict, key in (
            (self._core_flow_snapshot_path, self._core_flow_cache, "live:240"),
            (self._lhb_snapshot_path, self._lhb_board_cache, "live"),
        ):
            if not os.path.exists(path):
                continue
            try:
                if (now_ts - os.path.getmtime(path)) > 7 * 86400:
                    continue
                with open(path, "r", encoding="utf-8") as fh:
                    obj = json.load(fh)
                if isinstance(obj, dict) and obj.get("available"):
                    # ts=0.0 标记冷启动磁盘快照：首次请求秒返并触发后台刷新
                    cache_dict[key] = (0.0, obj)
            except Exception:
                pass

    def _save_live_snapshot(self, path: str, obj: Dict[str, Any]) -> None:
        if not isinstance(obj, dict) or not obj.get("available") or obj.get("is_replay"):
            return
        try:
            atomic_write_json(path, obj, ensure_ascii=False)
        except Exception as e:
            logger.debug("smart_money live snapshot save failed %s: %s", path, e)

    def _run_bg_singleflight(self, key: str, fn) -> None:
        with self._swr_lock:
            if key in self._swr_inflight:
                return
            self._swr_inflight.add(key)

        def _worker() -> None:
            try:
                with request_priority("background"):
                    fn()
            except Exception as e:
                logger.debug("smart_money bg refresh failed %s: %s", key, e)
            finally:
                with self._swr_lock:
                    self._swr_inflight.discard(key)

        threading.Thread(target=_worker, daemon=True, name=f"sm-swr-{key[:24]}").start()

    def _get_json(self, url: str, timeout: float = 7.0, headers: Optional[Dict[str, str]] = None) -> Optional[Any]:
        try:
            sess = self._http.get_session()
            with throttled_request(url) as probe:
                resp = sess.get(url, timeout=timeout, headers=headers)
                if resp.status_code != 200:
                    probe.mark_error(f"HTTP {resp.status_code}")
                    return None
                return resp.json()
        except Exception as e:
            logger.debug("smart_money_engine HTTP error %s: %s", url[:80], e)
            return None

    def _get_text(self, url: str, timeout: float = 8.0, encoding: str = "gbk", headers: Optional[Dict[str, str]] = None) -> Optional[str]:
        try:
            sess = self._http.get_session()
            with throttled_request(url) as probe:
                resp = sess.get(url, timeout=timeout, headers=headers)
                if resp.status_code != 200:
                    probe.mark_error(f"HTTP {resp.status_code}")
                    return None
                resp.encoding = encoding
                return resp.text
        except Exception as e:
            logger.debug("smart_money_engine text HTTP error %s: %s", url[:80], e)
            return None

    def _load_core_pool_history(self) -> Dict[str, List[Dict[str, str]]]:
        with self._disk_lock:
            if not os.path.exists(self._pool_store_path):
                return {}
            try:
                with open(self._pool_store_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

    def _save_core_pool_day(self, trade_date: str, items: List[Dict[str, Any]]) -> None:
        td = str(trade_date or "")[:10]
        if len(td) != 10 or not items:
            return
        compact = [
            {"code": _norm_code(x.get("code")), "name": str(x.get("name") or "").strip()}
            for x in items[:240]
            if _norm_code(x.get("code"))
        ]
        if not compact:
            return
        with self._disk_lock:
            hist = self._load_core_pool_history()
            hist[td] = compact
            if len(hist) > 500:
                for old_k in sorted(hist.keys())[:-500]:
                    hist.pop(old_k, None)
            try:
                os.makedirs(os.path.dirname(self._pool_store_path), exist_ok=True)
                tmp = self._pool_store_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(hist, fh, ensure_ascii=False)
                os.replace(tmp, self._pool_store_path)
            except Exception as e:
                logger.debug("core pool history save failed: %s", e)

    def _load_ths_history(self) -> Dict[str, Dict[str, Any]]:
        with self._disk_lock:
            if not os.path.exists(self._ths_store_path):
                return {}
            try:
                with open(self._ths_store_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

    def _save_ths_history_day(
        self,
        day_obj: Dict[str, Any],
        allow_overwrite_locked: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        td = str(day_obj.get("trade_date") or "")[:10]
        if not td or not day_obj.get("available"):
            return self._load_ths_history()
        with self._disk_lock:
            hist = self._load_ths_history()
            existing = hist.get(td)
            if (
                not allow_overwrite_locked
                and isinstance(existing, dict)
                and existing.get("is_final_close")
                and existing.get("available")
            ):
                return hist
            hist[td] = day_obj
            if len(hist) > 500:
                for old_k in sorted(hist.keys())[:-500]:
                    hist.pop(old_k, None)
            try:
                os.makedirs(os.path.dirname(self._ths_store_path), exist_ok=True)
                tmp = self._ths_store_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(hist, fh, ensure_ascii=False)
                os.replace(tmp, self._ths_store_path)
            except Exception as e:
                logger.debug("ths history save failed: %s", e)
            return hist

    def get_ths_flow_history(self, days: int = 60, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """返回按交易日倒序排列的同花顺全A + 东财历史融合大盘主力资金台账"""
        asof = str(asof_date).strip()[:10] if asof_date else None
        ths_hist = self._load_ths_history()
        em_hist = self._load_em_history()
        merged_by_day: Dict[str, Dict[str, Any]] = {}

        for td_k, item in em_hist.items():
            td = str(td_k)[:10]
            if not td or (asof and td > asof):
                continue
            if not isinstance(item, dict) or item.get("main_yi") is None:
                continue
            merged_by_day[td] = {
                "trade_date": td,
                "net_source": "em_full",
                "source_label": "东财沪深",
                "total_net_yi": item.get("main_yi"),
                "super_yi": item.get("super_yi"),
                "small_yi": item.get("small_yi"),
                "is_final_close": True,
                "closed_at": item.get("source") or "东财历史档案",
            }

        for td_k, item in ths_hist.items():
            td = str(td_k)[:10]
            if not td or (asof and td > asof):
                continue
            if not isinstance(item, dict) or not item.get("available"):
                continue
            merged_by_day[td] = {
                "trade_date": td,
                "net_source": "ths_full",
                "source_label": "同花顺全A",
                **item,
            }

        ordered = [merged_by_day[k] for k in sorted(merged_by_day.keys(), reverse=True)]
        return ordered[:max(1, int(days))]

    def fetch_ths_full_market_flow(
        self,
        force: bool = False,
        mark_final: Optional[bool] = None,
        allow_overwrite_locked: bool = False,
    ) -> Dict[str, Any]:
        """抓取同花顺数据中心全部 90 个行业资金流（覆盖 5,600+ 只全A股票），盘后自动锁定留存历史"""
        now = now_cn()
        in_session = is_cn_trading_day(now.date()) and (dtime(9, 25) <= now.time() <= dtime(15, 15))
        ttl = 45.0 if in_session else 300.0
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                ts_c, cached = self._ths_cache
                if cached and cached.get("available") and (now_ts - ts_c) < ttl:
                    return cached

        trade_date = (
            now.strftime("%Y-%m-%d")
            if (is_cn_trading_day(now.date()) and now.time() >= dtime(9, 25))
            else latest_completed_cn_trade_date(now, cutoff_time=dtime(9, 25))
        )

        # 若目标日已有盘后永久锁定记录且未显式允许覆写（例如次日盘前），直接返回本地存档不触网覆盖
        if not allow_overwrite_locked:
            hist = self._load_ths_history()
            locked = hist.get(trade_date)
            if isinstance(locked, dict) and locked.get("available") and locked.get("is_final_close"):
                with self._cache_lock:
                    self._ths_cache = (time.time(), locked)
                return locked

        hdrs = {"Referer": "https://data.10jqka.com.cn/funds/hyzjl/"}
        urls = [
            "https://data.10jqka.com.cn/funds/hyzjl/",
            "https://data.10jqka.com.cn/funds/hyzjl/field/tradezdf/order/asc/",
        ]
        pages_rows: List[List[Dict[str, Any]]] = []
        for u in urls:
            html = self._get_text(u, timeout=8.0, encoding="gbk", headers=hdrs)
            if html:
                rows = parse_ths_industry_flow_html(html)
                if rows:
                    pages_rows.append(rows)

        merged = (
            merge_ths_industry_pages(pages_rows, trade_date=trade_date, min_industries=80)
            if len(pages_rows) == len(urls)
            else {"available": False, "trade_date": trade_date, "reason": f"同花顺双页抓取不完整 ({len(pages_rows)}/{len(urls)})"}
        )
        if merged.get("available"):
            should_lock = bool(
                mark_final
                if mark_final is not None
                else ((not is_cn_trading_day(now.date())) or now.time() < dtime(9, 25) or now.time() >= dtime(15, 2))
            )
            if should_lock:
                merged["is_final_close"] = True
                merged["closed_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            else:
                merged["is_final_close"] = False
            self._save_ths_history_day(merged, allow_overwrite_locked=allow_overwrite_locked)
            with self._cache_lock:
                self._ths_cache = (time.time(), merged)
        return merged

    def archive_postclose_market_flow(self, force: bool = False) -> Dict[str, Any]:
        """盘后锁定存档：抓取并永久固化同花顺全A当日收盘净流入"""
        now = now_cn()
        if is_cn_trading_day(now.date()) and now.time() >= dtime(15, 0):
            trade_date = now.strftime("%Y-%m-%d")
        else:
            if not force:
                return {"archived": False, "available": False, "is_final_close": False, "reason": "非盘后锁定时间段"}
            trade_date = latest_completed_cn_trade_date(now, cutoff_time=dtime(15, 0))

        if not force:
            existing = self._load_ths_history().get(trade_date)
            if isinstance(existing, dict) and existing.get("is_final_close") and existing.get("available"):
                return {
                    "archived": True,
                    "available": True,
                    "is_final_close": True,
                    "already_locked": True,
                    "trade_date": trade_date,
                    "total_net_yi": existing.get("total_net_yi"),
                }

        res = self.fetch_ths_full_market_flow(force=True, mark_final=True, allow_overwrite_locked=True)
        if self.data_fetcher is not None:
            try:
                pool = [x for x in (self.data_fetcher.get_stock_list() or []) if not x.get("is_demo")][:240]
                if pool:
                    self._save_core_pool_day(res.get("trade_date") or trade_date, pool)
            except Exception:
                pass
        with self._cache_lock:
            self._core_flow_cache.clear()
        ok = bool(res.get("available"))
        return {
            "archived": ok,
            "available": ok,
            "is_final_close": bool(res.get("is_final_close")),
            "trade_date": res.get("trade_date") or trade_date,
            "total_net_yi": res.get("total_net_yi"),
        }

    def _fetch_realtime_market_map(self, max_items: int = 320, force: bool = False) -> Tuple[str, Dict[str, Dict[str, Any]]]:
        """
        拉取新浪盘中实时全 A 个股分档资金流排行榜 (MoneyFlow.ssl_bkzj_ssggzj&bankuai=hs_a)。
        解决 ssl_qsfx_lscjfb 盘中不返回当日数据的延迟盲区，3~4 次请求即可秒级覆盖盘中前 240~320 股。
        """
        now = now_cn()
        if not is_cn_trading_day(now.date()) or now.time() < dtime(9, 25):
            return "", {}
        today_str = now.strftime("%Y-%m-%d")
        now_ts = time.time()
        with self._cache_lock:
            ts_cached, d_cached, map_cached = self._rt_map_cache
            if (not force) and d_cached == today_str and map_cached and (now_ts - ts_cached) < 40.0 and len(map_cached) >= min(int(max_items), 240):
                return d_cached, map_cached

        pages = max(3, min(6, (int(max_items) + 79) // 80))
        out: Dict[str, Dict[str, Any]] = {}
        hs_hdr = {"Referer": "https://finance.sina.com.cn/"}
        for p in range(1, pages + 1):
            url = (
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                f"MoneyFlow.ssl_bkzj_ssggzj?page={p}&num=80&sort=amount&asc=0&bankuai=hs_a"
            )
            js = self._get_json(url, timeout=6.0, headers=hs_hdr)
            if not isinstance(js, list) or not js:
                break
            for item in js:
                if not isinstance(item, dict):
                    continue
                code = _norm_code(item.get("symbol"))
                if not code or code in out:
                    continue
                r0_n = _sf(item.get("r0_net")) or 0.0
                r1_raw = _sf(item.get("r1_net"))
                r2_raw = _sf(item.get("r2_net"))
                r3_raw = _sf(item.get("r3_net"))
                net_amt = _sf(item.get("netamount"))
                if r1_raw is not None:
                    large_n = r1_raw
                    main_n = r0_n + r1_raw
                elif net_amt is not None and r2_raw is not None and r3_raw is not None:
                    large_n = net_amt - r0_n - r2_raw - r3_raw
                    main_n = r0_n + large_n
                else:
                    # ssl_bkzj_ssggzj 未拆分 r1/r2 时仅取 r0_net，避免把中单/小单混入主力净额
                    large_n = 0.0
                    main_n = r0_n
                total = _sf(item.get("amount")) or 0.0
                chg = _sf(item.get("changeratio"))
                out[code] = {
                    "code": code,
                    "name": str(item.get("name") or code).strip(),
                    "date": today_str,
                    "close": _sf(item.get("trade")),
                    "change_pct": _r(chg * 100.0, 2) if chg is not None else None,
                    "main_net_wan": main_n / 1e4,
                    "super_net_wan": r0_n / 1e4,
                    "large_net_wan": large_n / 1e4,
                    "retail_net_wan": (r3_raw / 1e4) if r3_raw is not None else None,
                    "total_amt_wan": total / 1e4,
                    "main_ratio_pct": (main_n / total * 100.0) if total > 0 else 0.0,
                    "is_realtime": True,
                }
            if len(out) >= int(max_items):
                break

        if out:
            with self._cache_lock:
                self._rt_map_cache = (time.time(), today_str, out)
        return today_str, out

    def _fetch_stock_history_flow_only(self, code: str, days: int = 40, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
        sym = _sina_symbol(code)
        url = (
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num={max(20, int(days))}&sort=opendate&asc=0&daima={sym}"
        )
        js = self._get_json(url, headers={"Referer": "https://finance.sina.com.cn/"})
        if not isinstance(js, list):
            return []
        asof = str(asof_date).strip()[:10] if asof_date else None
        rows: List[Dict[str, Any]] = []
        for item in js:
            if not isinstance(item, dict):
                continue
            d = str(item.get("opendate") or "").strip()[:10]
            if not d or (asof and d > asof):
                continue
            r0 = _sf(item.get("r0")) or 0.0
            r1 = _sf(item.get("r1")) or 0.0
            r2 = _sf(item.get("r2")) or 0.0
            r3 = _sf(item.get("r3")) or 0.0
            r0_n = _sf(item.get("r0_net")) or 0.0
            r1_n = _sf(item.get("r1_net")) or 0.0
            r3_n = _sf(item.get("r3_net")) or 0.0
            total = r0 + r1 + r2 + r3
            main_n = r0_n + r1_n
            chg = _sf(item.get("changeratio"))
            rows.append({
                "date": d,
                "close": _sf(item.get("trade")),
                "change_pct": _r(chg * 100.0, 2) if chg is not None else None,
                "main_net_wan": main_n / 1e4,
                "super_net_wan": r0_n / 1e4,
                "large_net_wan": r1_n / 1e4,
                "retail_net_wan": r3_n / 1e4,
                "total_amt_wan": total / 1e4,
                "main_ratio_pct": (main_n / total * 100.0) if total > 0 else 0.0,
            })
        rows.sort(key=lambda x: x["date"])
        return rows

    def fetch_stock_money_flow(self, code: str, days: int = 40, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = self._fetch_stock_history_flow_only(code, days=days, asof_date=asof_date)
        if asof_date is None and rows:
            now = now_cn()
            if is_cn_trading_day(now.date()) and now.time() >= dtime(9, 25):
                today_str = now.strftime("%Y-%m-%d")
                if rows[-1]["date"] < today_str:
                    rt_d, rt_map = self._fetch_realtime_market_map(max_items=400)
                    rt_row = rt_map.get(_norm_code(code)) if rt_d == today_str else None
                    if rt_row:
                        rows = rows + [{k: v for k, v in rt_row.items() if k not in ("code", "name")}]
        return rows

    def fetch_stock_lhb_org(self, code: str, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
        norm = _norm_code(code)
        asof = str(asof_date).strip()[:10] if asof_date else None
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPT_ORGANIZATION_TRADE_DETAILS"
            "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,NET_BUY_AMT,BUY_AMT,SELL_AMT,BUY_TIMES,SELL_TIMES,CLOSE_PRICE,CHANGE_RATE,EXPLANATION"
            f"&filter=(SECURITY_CODE%3D%22{norm}%22)"
            "&pageNumber=1&pageSize=30&sortColumns=TRADE_DATE&sortTypes=-1&source=WEB&client=WEB"
        )
        js = self._get_json(url)
        data = ((js or {}).get("result") or {}).get("data") or []
        out: List[Dict[str, Any]] = []
        for it in data:
            d = str(it.get("TRADE_DATE") or "")[:10]
            if not d or (asof and d > asof):
                continue
            out.append({
                "date": d,
                "net_buy_wan": _r((_sf(it.get("NET_BUY_AMT")) or 0.0) / 1e4, 1),
                "buy_wan": _r((_sf(it.get("BUY_AMT")) or 0.0) / 1e4, 1),
                "sell_wan": _r((_sf(it.get("SELL_AMT")) or 0.0) / 1e4, 1),
                "buy_times": int(it.get("BUY_TIMES") or 0),
                "sell_times": int(it.get("SELL_TIMES") or 0),
                "change_pct": _r(_sf(it.get("CHANGE_RATE")), 2),
                "reason": str(it.get("EXPLANATION") or "").strip(),
            })
        return out

    def fetch_stock_block_trades(self, code: str, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
        norm = _norm_code(code)
        asof = str(asof_date).strip()[:10] if asof_date else None
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPT_DATA_BLOCKTRADE"
            "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,DEAL_AMT,PREMIUM_RATIO,BUYER_NAME,SELLER_NAME"
            f"&filter=(SECURITY_CODE%3D%22{norm}%22)"
            "&pageNumber=1&pageSize=30&sortColumns=TRADE_DATE&sortTypes=-1&source=WEB&client=WEB"
        )
        js = self._get_json(url)
        data = ((js or {}).get("result") or {}).get("data") or []
        out: List[Dict[str, Any]] = []
        for it in data:
            d = str(it.get("TRADE_DATE") or "")[:10]
            if not d or (asof and d > asof):
                continue
            prem = _sf(it.get("PREMIUM_RATIO"))
            out.append({
                "date": d,
                "deal_amt_wan": _r((_sf(it.get("DEAL_AMT")) or 0.0) / 1e4, 1),
                "premium_pct": _r(prem * 100.0, 2) if prem is not None else None,
                "buyer": str(it.get("BUYER_NAME") or "").strip(),
                "seller": str(it.get("SELLER_NAME") or "").strip(),
            })
        return out

    def analyze_stock(
        self,
        code: str,
        asof_date: Optional[str] = None,
        kline_rows: Optional[List[Dict[str, Any]]] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        norm = _norm_code(code)
        if not norm:
            return {"available": False, "reason": "无效股票代码"}
        asof = str(asof_date).strip()[:10] if asof_date else None
        ck = f"{norm}:{asof or 'live'}"
        ttl = 600.0 if asof else 120.0
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                hit = self._stock_cache.get(ck)
            if hit:
                if (now_ts - hit[0]) < ttl:
                    return hit[1]
                # 过期 SWR：有历史缓存先秒返旧值，后台单飞刷新并通知前端
                if asof is None and kline_rows is None:
                    self._run_bg_singleflight(
                        f"stock:{ck}",
                        lambda: self.analyze_stock(norm, asof_date=None, force=True),
                    )
                    return hit[1]

        prio = get_request_priority()

        def _fetch_kl() -> List[Dict[str, Any]]:
            with request_priority(prio):
                if kline_rows is not None:
                    return kline_rows
                if self.data_fetcher is None:
                    return []
                try:
                    df = self.data_fetcher.get_kline(norm, period="daily", count=300 if asof else 150)
                    if df is None or df.empty:
                        return []
                    return df[["date", "open", "close", "high", "low", "volume"]].to_dict("records")
                except Exception:
                    return []

        def _wrap(fn, *args):
            with request_priority(prio):
                return fn(*args)

        with ThreadPoolExecutor(max_workers=4) as ex:
            f_flow = ex.submit(_wrap, self.fetch_stock_money_flow, norm, 60 if asof else 35, asof)
            f_lhb = ex.submit(_wrap, self.fetch_stock_lhb_org, norm, asof)
            f_blk = ex.submit(_wrap, self.fetch_stock_block_trades, norm, asof)
            f_kl = ex.submit(_fetch_kl)
            flow_rows = f_flow.result()
            lhb_rows = f_lhb.result()
            blk_rows = f_blk.result()
            kl_rows = f_kl.result()

        res = evaluate_smart_money_state(
            code=norm,
            flow_rows=flow_rows,
            kline_rows=kl_rows,
            lhb_rows=lhb_rows,
            block_rows=blk_rows,
            asof_date=asof,
        )
        if res.get("available"):
            with self._cache_lock:
                self._stock_cache[ck] = (time.time(), res)
                if len(self._stock_cache) > 300:
                    oldest = min(self._stock_cache, key=lambda k: self._stock_cache[k][0])
                    self._stock_cache.pop(oldest, None)
            if asof is None:
                realtime_hub.publish(f"stock:{norm}")
        return res

    @staticmethod
    def _format_watchlist_badge(res: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not res or not res.get("available"):
            return None
        m = res.get("metrics") or {}
        return {
            "available": True,
            "state": res["state"],
            "state_label": res["state_label"],
            "alert_level": res["alert_level"],
            "score": res["score"],
            "main_net_5d_wan": m.get("main_net_5d_wan"),
            "main_ratio_5d_pct": m.get("main_ratio_5d_pct"),
            "lhb_org_net_30d_wan": m.get("lhb_org_net_30d_wan"),
        }

    def get_watchlist_badge(self, code: str, non_blocking: bool = False) -> Optional[Dict[str, Any]]:
        """供自选盯盘池调用的轻量级机构行为徽章（复用 300s 缓存；non_blocking=True 时绝不阻塞请求）"""
        norm = _norm_code(code)
        if not norm:
            return None
        ck = f"{norm}:live"
        now_ts = time.time()
        with self._cache_lock:
            hit = self._stock_cache.get(ck)
        if hit and (now_ts - hit[0]) < 300.0:
            return self._format_watchlist_badge(hit[1])
        if non_blocking:
            def _bg_badge() -> None:
                res_bg = self.analyze_stock(norm, force=True)
                if res_bg and res_bg.get("available"):
                    realtime_hub.publish("watchlist")
            self._run_bg_singleflight(f"wl_badge:{norm}", _bg_badge)
            return self._format_watchlist_badge(hit[1]) if hit else None
        res = self.analyze_stock(norm, force=False)
        return self._format_watchlist_badge(res)

    def get_market_org_leaderboard(self, target_date: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        """全市场每日龙虎榜「机构专用」席位净买 TOP10 vs 净卖 TOP10（实时模式 SWR 秒返）"""
        asof = str(target_date).strip()[:10] if target_date else None
        ck = asof or "live"
        ttl = 1800.0 if asof else 180.0
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                hit = self._lhb_board_cache.get(ck)
            if hit:
                if hit[0] > 0.0 and (now_ts - hit[0]) < ttl:
                    return hit[1]
                if asof is None:
                    self._run_bg_singleflight(
                        "org_leaderboard",
                        lambda: self.get_market_org_leaderboard(target_date=None, force=True),
                    )
                    out = dict(hit[1])
                    out["stale_refreshing"] = True
                    return out

        filter_q = f"&filter=(TRADE_DATE%3C%3D'{asof}')" if asof else ""
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPT_ORGANIZATION_TRADE_DETAILS"
            "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,NET_BUY_AMT,BUY_AMT,SELL_AMT,BUY_TIMES,SELL_TIMES,CLOSE_PRICE,CHANGE_RATE,EXPLANATION"
            f"{filter_q}&pageNumber=1&pageSize=250&sortColumns=TRADE_DATE&sortTypes=-1&source=WEB&client=WEB"
        )
        js = self._get_json(url, timeout=8.0)
        raw_rows = ((js or {}).get("result") or {}).get("data") or []
        res = aggregate_market_org_leaderboard(raw_rows, target_date=asof)
        res["generated_at"] = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        if res.get("available"):
            with self._cache_lock:
                self._lhb_board_cache[ck] = (time.time(), res)
            if asof is None:
                self._save_live_snapshot(self._lhb_snapshot_path, res)
                realtime_hub.publish("org_leaderboard", updated_at=res.get("generated_at"))
        elif asof is None:
            # 盘中尚未披露龙虎榜时短时负缓存 45s，避免每次切 Tab 重复撞东财接口
            with self._cache_lock:
                self._lhb_board_cache[ck] = (time.time() - (ttl - 45.0), res)
        return res

    def _fetch_index_30m_bars(self, symbol: str = "sh000001", count: int = 80) -> List[Dict[str, Any]]:
        """获取指数 30 分钟 K 线（腾讯 mkline），用于识别日内 45° 单边出逃或抢筹斜率"""
        url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol},m30,,{int(count)}"
        js = self._get_json(url, timeout=6.0, headers={"Referer": "https://gu.qq.com/"})
        raw = (((js or {}).get("data") or {}).get(symbol) or {}).get("m30") or []
        out: List[Dict[str, Any]] = []
        for r in raw:
            if not isinstance(r, list) or len(r) < 5:
                continue
            dt_s = str(r[0])
            if len(dt_s) >= 12 and dt_s.isdigit():
                dt_fmt = f"{dt_s[:4]}-{dt_s[4:6]}-{dt_s[6:8]} {dt_s[8:10]}:{dt_s[10:12]}:00"
            else:
                dt_fmt = dt_s
            o, c, h, l = _sf(r[1]), _sf(r[2]), _sf(r[3]), _sf(r[4])
            if c is None:
                continue
            out.append({"date": dt_fmt, "open": o, "close": c, "high": h, "low": l})
        return out

    def _load_em_history(self) -> Dict[str, Dict[str, Any]]:
        """加载东方财富历史大盘资金流（合并 em_market_flow_history.json 与盘中 prev_close_*.json 存档）"""
        merged: Dict[str, Dict[str, Any]] = {}
        with self._disk_lock:
            if os.path.isdir(self._intraday_dir):
                try:
                    for fn in sorted(os.listdir(self._intraday_dir)):
                        if not (fn.startswith("prev_close_") and fn.endswith(".json")):
                            continue
                        td = fn[len("prev_close_"):-len(".json")][:10]
                        if len(td) != 10:
                            continue
                        with open(os.path.join(self._intraday_dir, fn), "r", encoding="utf-8") as fh:
                            arc = json.load(fh)
                        cf = (arc or {}).get("capital_flow") or {}
                        m_yi = _sf(cf.get("main_yi"))
                        if m_yi is not None and cf.get("source") != "ths_full":
                            merged[td] = {
                                "trade_date": td,
                                "main_yi": round(m_yi, 2),
                                "super_yi": _r(_sf(cf.get("super_yi")), 2),
                                "small_yi": _r(_sf(cf.get("small_yi")), 2),
                                "source": "prev_close_archive",
                            }
                except Exception:
                    pass
            if os.path.exists(self._em_store_path):
                try:
                    with open(self._em_store_path, "r", encoding="utf-8") as fh:
                        raw = json.load(fh)
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            if isinstance(v, dict) and v.get("main_yi") is not None:
                                merged[str(k)[:10]] = v
                except Exception:
                    pass
        return merged

    def sync_eastmoney_market_history(self, force: bool = False, lmt: int = 60) -> Dict[str, Any]:
        """尝试从东财 push2his 节点低频补拉沪深两市近 60 日真实主力资金流并永久落盘"""
        now_ts = time.time()
        if (not force) and (now_ts - self._em_sync_fail_ts) < 120.0:
            hist = self._load_em_history()
            return {"synced": False, "reason": "东财节点冷却中", "count": len(hist)}

        hosts = (
            ("16.push2his.eastmoney.com", "82.push2his.eastmoney.com", "65.push2his.eastmoney.com", "push2his.eastmoney.com")
            if force else ("16.push2his.eastmoney.com", "82.push2his.eastmoney.com")
        )
        ut = "b2884a393a59ad64002292a3e90d46a5"
        hdr = {"Referer": "https://data.eastmoney.com/zjlx/dpzjlx.html"}
        klines: List[str] = []
        used_host = None
        for host in hosts:
            url = (
                f"https://{host}/api/qt/stock/fflow/daykline/get"
                f"?lmt={int(lmt)}&klt=101&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56"
                f"&ut={ut}&secid=1.000001&secid2=0.399001"
            )
            js = self._get_json(url, timeout=6.0, headers=hdr)
            kl = ((js or {}).get("data") or {}).get("klines") or []
            if kl:
                klines = kl
                used_host = host
                break

        if not klines:
            self._em_sync_fail_ts = time.time()
            hist = self._load_em_history()
            return {"synced": False, "reason": "当前网络直连东财 push2his 节点被远端断连，已保留现有历史存档", "count": len(hist)}

        with self._disk_lock:
            existing: Dict[str, Dict[str, Any]] = {}
            if os.path.exists(self._em_store_path):
                try:
                    with open(self._em_store_path, "r", encoding="utf-8") as fh:
                        raw = json.load(fh)
                    if isinstance(raw, dict):
                        existing = raw
                except Exception:
                    existing = {}
            added = 0
            for line in klines:
                p = str(line).split(",")
                if len(p) < 6:
                    continue
                td = p[0].strip()[:10]
                m_v, s_v, med_v, l_v, sup_v = (_sf(x) for x in p[1:6])
                if len(td) != 10 or m_v is None:
                    continue
                if td not in existing:
                    added += 1
                existing[td] = {
                    "trade_date": td,
                    "main_yi": round(m_v / 1e8, 2),
                    "small_yi": _r(s_v / 1e8 if s_v is not None else None, 2),
                    "medium_yi": _r(med_v / 1e8 if med_v is not None else None, 2),
                    "large_yi": _r(l_v / 1e8 if l_v is not None else None, 2),
                    "super_yi": _r(sup_v / 1e8 if sup_v is not None else None, 2),
                    "source": used_host or "eastmoney",
                }
            if len(existing) > 500:
                for old_k in sorted(existing.keys())[:-500]:
                    existing.pop(old_k, None)
            try:
                os.makedirs(os.path.dirname(self._em_store_path), exist_ok=True)
                tmp = self._em_store_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(existing, fh, ensure_ascii=False)
                os.replace(tmp, self._em_store_path)
            except Exception as e:
                logger.debug("em history save failed: %s", e)

        with self._cache_lock:
            self._core_flow_cache.clear()
        return {"synced": True, "added": added, "total": len(existing), "host": used_host}

    def get_market_core_flow(
        self,
        target_date: Optional[str] = None,
        limit: int = 240,
        force: bool = False,
    ) -> Dict[str, Any]:
        """全市场成交额前 N 只核心主战场股票分档主力资金流汇总（盘中自动融合实时榜单，含日内 45° 出逃与近 10 日序列）"""
        asof = str(target_date).strip()[:10] if target_date else None
        now = now_cn()
        today_str = now.strftime("%Y-%m-%d")
        is_rt_day = (asof is None) and is_cn_trading_day(now.date()) and (now.time() >= dtime(9, 25))
        in_session = is_rt_day and (now.time() <= dtime(15, 10))
        ck = f"{asof or 'live'}:{int(limit)}"
        ttl = 1800.0 if asof else (45.0 if in_session else 180.0)
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                hit = self._core_flow_cache.get(ck)
            if hit:
                if hit[0] > 0.0 and (now_ts - hit[0]) < ttl:
                    return hit[1]
                if asof is None:
                    self._run_bg_singleflight(
                        f"core_flow:{int(limit)}",
                        lambda: self.get_market_core_flow(target_date=None, limit=limit, force=True),
                    )
                    out = dict(hit[1])
                    out["stale_refreshing"] = True
                    return out

        # 1) 优先复用 30 分钟历史基底缓存（盘中轮询零耗时重抓历史 240 只）
        base_key = f"{asof or f'live:{today_str}'}:{int(limit)}"
        hist_flows: Optional[List[Dict[str, Any]]] = None
        if not (force and asof is None and now.time() >= dtime(15, 15)):
            with self._cache_lock:
                bhit = self._hist_pool_cache.get(base_key)
                if bhit and (now_ts - bhit[0]) < 1800.0:
                    hist_flows = bhit[1]

        pool_is_pit = not bool(asof)
        if hist_flows is None:
            archived_pool = self._load_core_pool_history().get(asof) if asof else None
            if not archived_pool and asof:
                try:
                    from core.pit_store import get_default_pit_store
                    pit_items = get_default_pit_store().get_day_universe(asof, top_n=max(20, int(limit)))
                    if pit_items:
                        archived_pool = [{"code": x["code"], "name": x.get("name") or x["code"]} for x in pit_items]
                except Exception as e:
                    logger.debug("PIT day universe lookup failed (%s): %s", asof, e)
            if archived_pool:
                items = list(archived_pool)[:max(20, int(limit))]
                pool_is_pit = True
            else:
                pool = self.data_fetcher.get_stock_list() if self.data_fetcher is not None else []
                items = [x for x in (pool or []) if not x.get("is_demo")][:max(20, int(limit))]
                if not asof and items and is_cn_trading_day(now.date()) and now.time() >= dtime(15, 0):
                    self._save_core_pool_day(today_str, items)
            if not items and not is_rt_day:
                return {"available": False, "trade_date": asof, "is_replay": bool(asof), "reason": "暂无全市场活跃股池"}

            # 盘中交互式首开时：绝不同步阻塞拉 240 只个股历史资金流（会占满新浪桶 45s 引发全站级联雪崩）！
            # 先用实时主战场榜单 + 同花顺全A + 历史存档毫秒级出首屏，后台低优先级静默补齐 240 股历史序列并 SSE 推送。
            if asof is None and is_rt_day and get_request_priority() == "interactive" and not force:
                hist_flows = []

                def _warm_hist_pool_bg(pool_items: List[Dict[str, Any]] = list(items), b_key: str = base_key) -> None:
                    def _fetch_bg_item(it: Dict[str, Any]) -> Optional[Dict[str, Any]]:
                        with request_priority("background"):
                            code = _norm_code(it.get("code"))
                            if not code:
                                return None
                            flows = self._fetch_stock_history_flow_only(code, days=20, asof_date=None)
                            if not flows:
                                return None
                            return {"code": code, "name": str(it.get("name") or code), "flows": flows}

                    with ThreadPoolExecutor(max_workers=4) as ex_bg:
                        fetched = [x for x in ex_bg.map(_fetch_bg_item, pool_items) if x] if pool_items else []
                    if fetched:
                        with self._cache_lock:
                            self._hist_pool_cache[b_key] = (time.time(), fetched)
                        self.get_market_core_flow(target_date=None, limit=limit, force=True)

                self._run_bg_singleflight(f"hist_pool:{base_key}", _warm_hist_pool_bg)
            else:
                cur_prio = get_request_priority()
                workers = 4 if cur_prio == "background" else 8

                def _fetch_item(it: Dict[str, Any]) -> Optional[Dict[str, Any]]:
                    with request_priority(cur_prio):
                        code = _norm_code(it.get("code"))
                        if not code:
                            return None
                        flows = self._fetch_stock_history_flow_only(code, days=60 if asof else 20, asof_date=asof)
                        if not flows:
                            return None
                        return {"code": code, "name": str(it.get("name") or code), "flows": flows}

                with ThreadPoolExecutor(max_workers=workers) as ex:
                    hist_flows = [x for x in ex.map(_fetch_item, items) if x] if items else []
                if hist_flows:
                    with self._cache_lock:
                        self._hist_pool_cache[base_key] = (time.time(), hist_flows)
                        if len(self._hist_pool_cache) > 20:
                            oldest = min(self._hist_pool_cache, key=lambda k: self._hist_pool_cache[k][0])
                            self._hist_pool_cache.pop(oldest, None)

        # 2) 盘中/当日交易时段：并发抓取同花顺全A 90行业资金流 + 新浪前limit实时流 + 30m 指数 K 线
        cur_prio2 = get_request_priority()

        def _pcall(fn, *args):
            with request_priority(cur_prio2):
                return fn(*args)

        with ThreadPoolExecutor(max_workers=4) as ex:
            f_idx1 = ex.submit(_pcall, self._fetch_index_30m_bars, "sh000001", 240)
            f_idx2 = ex.submit(_pcall, self._fetch_index_30m_bars, "sz399006", 240)
            f_ths = ex.submit(_pcall, self.fetch_ths_full_market_flow, force) if asof is None else None
            f_rt = ex.submit(_pcall, self._fetch_realtime_market_map, max(int(limit), 240), force) if is_rt_day else None
            idx_bars = {
                "sh000001": f_idx1.result() or [],
                "sz399006": f_idx2.result() or [],
            }
            if f_ths is not None:
                f_ths.result()
            rt_date, rt_map = f_rt.result() if f_rt is not None else ("", {})
        ths_history = self._load_ths_history()
        em_history = self._load_em_history()

        merged_flows: List[Dict[str, Any]] = []
        used_realtime = False
        if is_rt_day and rt_date == today_str and rt_map:
            used_realtime = True
            by_code: Dict[str, Dict[str, Any]] = {}
            # 1) 保留前 N 个历史交易日的完整活跃基底 (< today_str)
            for hst in (hist_flows or []):
                c = hst["code"]
                f_hist = [r for r in (hst.get("flows") or []) if str(r.get("date") or "")[:10] < today_str]
                if f_hist:
                    by_code[c] = {"code": c, "name": hst.get("name") or c, "flows": f_hist}
            # 2) 注入今天盘中实时成交前 limit 股的当日流 (today_str)，确保今日同样是完整实时样本
            for rt_row in list(rt_map.values())[:max(20, int(limit))]:
                c = rt_row["code"]
                entry = by_code.setdefault(c, {"code": c, "name": rt_row["name"], "flows": []})
                entry["name"] = rt_row["name"] or entry["name"]
                entry["flows"].append({k: v for k, v in rt_row.items() if k not in ("code", "name")})
            merged_flows = list(by_code.values())
        else:
            merged_flows = list(hist_flows or [])

        has_archive_for_asof = any(
            (not asof or k <= asof) and isinstance(v, dict) and v.get("available")
            for k, v in ths_history.items()
        ) or any(
            (not asof or k <= asof) and isinstance(v, dict) and v.get("main_yi") is not None
            for k, v in em_history.items()
        )
        if not merged_flows and not has_archive_for_asof:
            return {"available": False, "trade_date": asof, "is_replay": bool(asof), "reason": "暂无全市场核心主战场分档资金流数据"}

        res = aggregate_core_market_flow(merged_flows, target_date=asof, index_bars=idx_bars, ths_history=ths_history, em_history=em_history)
        res["generated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        res["is_realtime"] = bool(used_realtime and (now.time() < dtime(15, 30)) and res.get("trade_date") == today_str)
        res["realtime_time"] = now.strftime("%H:%M:%S") if res["is_realtime"] else None
        res["pool_is_point_in_time"] = bool(pool_is_pit)
        if res.get("available"):
            with self._cache_lock:
                self._core_flow_cache[ck] = (time.time(), res)
                if len(self._core_flow_cache) > 40:
                    oldest = min(self._core_flow_cache, key=lambda k: self._core_flow_cache[k][0])
                    self._core_flow_cache.pop(oldest, None)
            if asof is None:
                self._save_live_snapshot(self._core_flow_snapshot_path, res)
                realtime_hub.publish("core_flow", updated_at=res.get("generated_at"))
        return res

