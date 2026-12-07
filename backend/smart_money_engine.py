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

import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests

from core.cn_calendar import now_cn
from core.http_client import throttled_request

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
    return ("连续" in s) or ("累计" in s)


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
    vol_ma20 = float(np.mean(vols[-min(20, n):])) if n >= 5 else float(np.mean(vols))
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

    # 主力 vs 散户剪刀差背离
    scissor_bull = main_5d_wan > 0 and retail_5d_wan < 0 and main_ratio_5d >= 1.5
    scissor_bear = main_5d_wan < 0 and retail_5d_wan > 0 and main_ratio_5d <= -1.5

    # --- 维度 C: 龙虎榜机构专用 & 大宗交易 ---
    lhb_org_net_wan = sum(float(r.get("net_buy_wan") or 0.0) for r in lhb)
    lhb_buy_times = sum(int(r.get("buy_times") or 0) for r in lhb)
    lhb_sell_times = sum(int(r.get("sell_times") or 0) for r in lhb)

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
        or (pos_120 <= 70.0 and main_ratio_5d >= 3.0 and inflow_days_5d >= 3)
        or (lhb_org_net_wan >= 3000.0 and main_5d_wan > 0)
    ):
        state = "ACCUM_CONFIRMED"
        headline = "大单连续净流入（或获官方机构席位净买入印证），机构呈现明确建仓扫货特征"
        action_hint = "资金共识偏强，可结合支撑位与分歧低吸区顺势跟踪，避免脱离均线过远追涨。"
    elif (
        (score >= 16.0 and (main_5d_wan >= 0 or lhb_org_net_wan > 0))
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
        down_steps = sum(
            1 for i in range(1, len(day_bars))
            if float(day_bars[i].get("close") or 0.0) < float(day_bars[i - 1].get("close") or 0.0)
        )
        up_steps = sum(
            1 for i in range(1, len(day_bars))
            if float(day_bars[i].get("close") or 0.0) > float(day_bars[i - 1].get("close") or 0.0)
        )
        n_steps = max(1, len(day_bars) - 1)
        is_exit = close_pos <= 22.0 and intraday_chg <= -0.9 and (down_steps / n_steps) >= 0.55
        is_rally = close_pos >= 78.0 and intraday_chg >= 1.2 and (up_steps / n_steps) >= 0.55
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
            "bars": len(day_bars),
        })

    if not details:
        return {"available": False, "shape": "normal", "shape_label": "常规震荡", "slope_45_exit": False, "slope_45_rally": False}

    slope_45_exit = exit_hits >= 1
    slope_45_rally = (not slope_45_exit) and rally_hits >= 1
    if slope_45_exit:
        shape = "slope_45_exit"
        label = "📉 日内 45° 阶梯单边下砸出逃"
    elif slope_45_rally:
        shape = "slope_45_rally"
        label = "🚀 日内单边逼空抢筹推升"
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


def aggregate_core_market_flow(
    stock_flows: List[Dict[str, Any]],
    target_date: Optional[str] = None,
    index_bars: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """
    纯函数：聚合全 A 成交活跃前 N 只核心主战场标的的分档主力资金流（严格 <= target_date 截断）。
    解决龙虎榜仅覆盖 30~50 只异动票导致的全市场大买/出逃失真盲区。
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

    if not by_date:
        return {
            "available": False,
            "trade_date": asof,
            "is_replay": bool(asof),
            "reason": "暂无全市场核心主战场分档资金流数据",
        }

    sorted_dates = sorted(by_date.keys())
    latest_date = sorted_dates[-1]
    prev_date = sorted_dates[-2] if len(sorted_dates) >= 2 else None

    def _summarize_day(d: str) -> Dict[str, Any]:
        pts = by_date[d]
        cnt = len(pts)
        main_yi = sum(p["main_net_wan"] for p in pts) / 1e4
        super_yi = sum(p["super_net_wan"] for p in pts) / 1e4
        retail_yi = sum(p["retail_net_wan"] for p in pts) / 1e4
        amt_yi = sum(p["total_amt_wan"] for p in pts) / 1e4
        in_cnt = sum(1 for p in pts if p["main_net_wan"] > 0)
        out_cnt = sum(1 for p in pts if p["main_net_wan"] < 0)
        vals = sorted(p["main_net_wan"] for p in pts)
        mid = vals[cnt // 2] if cnt else 0.0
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
    cur = series[-1]
    prev_s = series[-2] if len(series) >= 2 else {}
    day_pts = by_date[latest_date]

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

    if (breadth >= 65.0 and (main_yi >= 200.0 or main_ratio >= 5.0)) or ((main_yi >= 120.0 or main_ratio >= 3.5) and slope_rally):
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
            f"虽然主力总净额为 {main_yi:+.1f} 亿，但核心池仅 {breadth:.1f}% 股票流入（单股中位 {med_w:+.0f} 万），"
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

    return {
        "available": True,
        "trade_date": latest_date,
        "prev_date": prev_date,
        "is_replay": bool(asof),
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
            "主口径说明：统计全 A 成交额排名前 240 只核心活跃标的之新浪分档主力资金汇总"
            "（覆盖两市约 40%~50% 成交主战场），与交易所龙虎榜异动席位互补对照；分档大单属主动成交代理估算。"
        ),
    }


class SmartMoneyEngine:
    """机构资金建仓 / 出逃分析与全市场龙虎榜机构榜引擎"""

    def __init__(self, data_fetcher=None) -> None:
        self.data_fetcher = data_fetcher
        self._session = requests.Session()
        self._session.trust_env = False
        self._session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
            "Referer": "https://data.eastmoney.com/",
        })
        self._http_lock = threading.RLock()
        self._cache_lock = threading.RLock()
        self._stock_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._lhb_board_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._core_flow_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _get_json(self, url: str, timeout: float = 7.0, headers: Optional[Dict[str, str]] = None) -> Optional[Any]:
        try:
            with throttled_request(url):
                with self._http_lock:
                    resp = self._session.get(url, timeout=timeout, headers=headers)
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception as e:
            logger.debug("smart_money_engine HTTP error %s: %s", url[:80], e)
            return None

    def fetch_stock_money_flow(self, code: str, days: int = 40, asof_date: Optional[str] = None) -> List[Dict[str, Any]]:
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
                "premium_pct": _r(prem * 100.0 if prem is not None and abs(prem) < 1.0 else prem, 2) if prem is not None else None,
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
                if hit and (now_ts - hit[0]) < ttl:
                    return hit[1]

        def _fetch_kl() -> List[Dict[str, Any]]:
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

        with ThreadPoolExecutor(max_workers=4) as ex:
            f_flow = ex.submit(self.fetch_stock_money_flow, norm, 60 if asof else 35, asof)
            f_lhb = ex.submit(self.fetch_stock_lhb_org, norm, asof)
            f_blk = ex.submit(self.fetch_stock_block_trades, norm, asof)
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
        return res

    def get_watchlist_badge(self, code: str) -> Optional[Dict[str, Any]]:
        """供自选盯盘池并发调用的轻量级机构行为徽章（复用 300s 缓存）"""
        norm = _norm_code(code)
        if not norm:
            return None
        ck = f"{norm}:live"
        with self._cache_lock:
            hit = self._stock_cache.get(ck)
            if hit and (time.time() - hit[0]) < 300.0:
                res = hit[1]
            else:
                res = None
        if res is None:
            res = self.analyze_stock(norm, force=False)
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

    def get_market_org_leaderboard(self, target_date: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        """全市场每日龙虎榜「机构专用」席位净买 TOP10 vs 净卖 TOP10"""
        asof = str(target_date).strip()[:10] if target_date else None
        ck = asof or "live"
        ttl = 1800.0 if asof else 180.0
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                hit = self._lhb_board_cache.get(ck)
                if hit and (now_ts - hit[0]) < ttl:
                    return hit[1]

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

    def get_market_core_flow(
        self,
        target_date: Optional[str] = None,
        limit: int = 240,
        force: bool = False,
    ) -> Dict[str, Any]:
        """全市场成交额前 N 只核心主战场股票分档主力资金流汇总（含日内 45° 出逃识别与近 10 日序列）"""
        asof = str(target_date).strip()[:10] if target_date else None
        ck = f"{asof or 'live'}:{int(limit)}"
        ttl = 1800.0 if asof else 180.0
        now_ts = time.time()
        if not force:
            with self._cache_lock:
                hit = self._core_flow_cache.get(ck)
                if hit and (now_ts - hit[0]) < ttl:
                    return hit[1]

        pool = self.data_fetcher.get_stock_list() if self.data_fetcher is not None else []
        items = [x for x in (pool or []) if not x.get("is_demo")][:max(20, int(limit))]
        if not items:
            return {"available": False, "trade_date": asof, "is_replay": bool(asof), "reason": "暂无全市场活跃股池"}

        def _fetch_item(it: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            code = _norm_code(it.get("code"))
            if not code:
                return None
            flows = self.fetch_stock_money_flow(code, days=20, asof_date=asof)
            if not flows:
                return None
            return {"code": code, "name": str(it.get("name") or code), "flows": flows}

        with ThreadPoolExecutor(max_workers=10) as ex:
            f_idx1 = ex.submit(self._fetch_index_30m_bars, "sh000001", 96)
            f_idx2 = ex.submit(self._fetch_index_30m_bars, "sz399006", 96)
            stock_flows = [x for x in ex.map(_fetch_item, items) if x]
            idx_bars = {
                "sh000001": f_idx1.result() or [],
                "sz399006": f_idx2.result() or [],
            }

        res = aggregate_core_market_flow(stock_flows, target_date=asof, index_bars=idx_bars)
        res["generated_at"] = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        if res.get("available"):
            with self._cache_lock:
                self._core_flow_cache[ck] = (time.time(), res)
                if len(self._core_flow_cache) > 40:
                    oldest = min(self._core_flow_cache, key=lambda k: self._core_flow_cache[k][0])
                    self._core_flow_cache.pop(oldest, None)
        return res

