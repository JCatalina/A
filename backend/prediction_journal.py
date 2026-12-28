"""
次日预判生成、收盘自动验证与外围/内因归因台账引擎 (v3.6)

核心闭环:
1. 生成预判 (generate_prediction):
   基于收盘复盘数据、外围市场表现、财经消息面与技术支撑压力位,
   生成结构化、可客观验证的次日预判 (大盘方向 / 情绪演变 / 量能趋势 / 主线板块 / 风险提示)。
2. 次日验证 (verify_prediction):
   在目标交易日收盘后, 自动拉取真实收盘行情、情绪池、申万行业与突发新闻,
   逐项比对「预判 vs 真实结果」, 判定 命中 / 部分命中 / 失误。
3. 外围 + 内因归因 (diagnose_attribution):
   无论命中或失误, 自动从外盘反转/汇率异动/外围突发新闻 (外围) 与
   量能背离/炸板退潮/政策消息/风格切换 (内因) 中检索原因并沉淀教训。

口径声明: 预判基于规则与多维客观数据归纳, 非确定性承诺; 失误归因仅基于可检索到的公开数据与新闻。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, time as dtime, timedelta
from core.atomic_io import atomic_write_json
from core.cn_calendar import now_cn
from core.http_client import request_priority
from core.realtime_hub import realtime_hub
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

JOURNAL_DIR = os.path.join(os.path.dirname(__file__), "cache", "predictions")
CLOSE_VERIFY_TIME = dtime(15, 15)
PREOPEN_START_TIME = dtime(5, 30)   # 美股冬/夏令时最晚 05:00 收盘, 05:30 后外围已完整
PREOPEN_LOCK_TIME = dtime(9, 25)    # 09:25 集合竞价开始后锁定当日预判, 保证验证公正


def _r(v: Optional[float], n: int = 2) -> Optional[float]:
    return None if v is None else round(float(v), n)


def _classify_direction(pct: Optional[float], threshold: float = 0.30) -> str:
    if pct is None:
        return "未知"
    if pct > threshold:
        return "看涨"
    if pct < -threshold:
        return "看跌"
    return "震荡"


def _classify_volume(est_or_chg_pct: Optional[float], threshold: float = 3.0) -> str:
    if est_or_chg_pct is None:
        return "未知"
    if est_or_chg_pct > threshold:
        return "放量"
    if est_or_chg_pct < -threshold:
        return "缩量"
    return "持平"


def _classify_sentiment_change(
    base_lim: Dict[str, Any],
    actual_lim: Dict[str, Any],
    base_fg: Optional[float],
    actual_fg: Optional[float],
) -> str:
    """根据涨停数、封板率、昨涨停溢价及恐贪分变化判定次日真实情绪演变；有效指标 <2 项时诚实返回「未知」。"""
    score = 0
    valid_dims = 0
    zt_b, zt_a = base_lim.get("limit_up"), actual_lim.get("limit_up")
    if zt_b is not None and zt_a is not None:
        valid_dims += 1
        if zt_a - zt_b >= 10:
            score += 1
        elif zt_a - zt_b <= -10:
            score -= 1
    sr_b, sr_a = base_lim.get("seal_rate"), actual_lim.get("seal_rate")
    if sr_b is not None and sr_a is not None:
        valid_dims += 1
        if sr_a - sr_b >= 5:
            score += 1
        elif sr_a - sr_b <= -8:
            score -= 1
    yzt_a = actual_lim.get("prev_zt_avg_pct")
    if yzt_a is not None:
        valid_dims += 1
        if yzt_a >= 1.5:
            score += 1
        elif yzt_a < -0.5:
            score -= 1
    dt_a = actual_lim.get("limit_down")
    if dt_a is not None:
        valid_dims += 1
        if dt_a >= 15:
            score -= 1
    if base_fg is not None and actual_fg is not None:
        valid_dims += 1
        if actual_fg - base_fg >= 3:
            score += 1
        elif actual_fg - base_fg <= -3:
            score -= 1

    if valid_dims < 2:
        return "未知"
    if score >= 2:
        return "升温"
    if score <= -2:
        return "降温退潮"
    return "分化震荡"


def build_prediction_payload(
    focus: Dict[str, Any],
    review: Dict[str, Any],
    stage: str = "盘后初版（未含当夜美股）",
) -> Dict[str, Any]:
    """纯函数: 根据复盘日报与明日重点晨报数据构建结构化可验证预判"""
    base_date = focus.get("base_date") or review.get("date")
    target_date = focus.get("focus_date")
    glb = focus.get("global") or {}
    tone = glb.get("tone") or {}
    tone_label = tone.get("label") or "中性"
    tone_score = float(tone.get("score") or 0.0)

    a_share = focus.get("a_share") or {}
    levels = a_share.get("levels") or {}
    sh_idx = next((x for x in (review.get("indices") or []) if x.get("symbol") == "sh000001"), {})
    fg = review.get("fear_greed") or {}
    fg_score = fg.get("score")
    lim = review.get("limits") or {}
    tv = review.get("turnover") or {}
    mg = review.get("margin") or {}

    # 1. 大盘方向规则打分 (正分偏多, 负分偏空)
    bias = 0.0
    drivers_ext: List[str] = []
    drivers_int: List[str] = []

    if tone_score >= 1.0:
        bias += 1.2
        drivers_ext.append(f"外围定调{tone_label}(分值{tone_score:+.2f})，美股/A50/港股偏暖")
    elif tone_score <= -1.0:
        bias -= 1.2
        drivers_ext.append(f"外围定调{tone_label}(分值{tone_score:+.2f})，外围风险偏好承压")
    else:
        drivers_ext.append(f"外围定调{tone_label}(分值{tone_score:+.2f})，整体影响温和")

    # 内因: 多周期许可 + 量能 + 情绪 + 杠杆 (区分中性「大方向不明，先观望」与空头防守，避免中性震荡系统性偏空)
    op_lic = levels.get("op_license") or ""
    if "做多" in op_lic or "进攻" in op_lic or "偏多" in op_lic:
        bias += 1.0
        drivers_int.append(f"指数多周期研判「{op_lic}」")
    elif "空" in op_lic or "防守" in op_lic or "回撤" in op_lic or "禁止" in op_lic:
        bias -= 0.8
        drivers_int.append(f"指数多周期研判偏谨慎「{op_lic}」")
    elif "观望" in op_lic or "震荡" in op_lic:
        drivers_int.append(f"指数多周期研判中性「{op_lic}」")

    sh_pct = sh_idx.get("pct")
    if sh_pct is not None and sh_pct <= -1.0 and fg_score is not None and fg_score < 28:
        bias += 0.6
        drivers_int.append(f"恐贪指数 {fg_score:.1f} 处于低位区间，存在技术性修复需求")
    elif fg_score is not None and fg_score > 78:
        bias -= 0.7
        drivers_int.append(f"恐贪指数 {fg_score:.1f} 偏热，谨防高位获利回吐")

    tv_chg = tv.get("change_pct")
    if tv_chg is not None and tv_chg >= 10:
        bias += 0.5
        drivers_int.append(f"基期两市放量 {tv_chg:+.1f}%，场内承接较活跃")
    elif tv_chg is not None and tv_chg <= -10:
        bias -= 0.5
        drivers_int.append(f"基期两市缩量 {tv_chg:+.1f}%，增量资金观望")

    mg_streak = mg.get("streak") or 0
    if mg_streak >= 3:
        bias += 0.3
        drivers_int.append(f"两融连续 {mg_streak} 日净流入")
    elif mg_streak <= -3:
        bias -= 0.4
        drivers_int.append(f"两融连续 {abs(mg_streak)} 日净流出")

    if bias >= 0.9:
        dir_pred = "看涨"
    elif bias <= -0.9:
        dir_pred = "看跌"
    else:
        dir_pred = "震荡"

    # 2. 情绪演变预判
    dt_n = lim.get("limit_down") or 0
    sr = lim.get("seal_rate")
    yzt = lim.get("prev_zt_avg_pct")
    if dt_n >= 15 or (sr is not None and sr < 60) or (yzt is not None and yzt < -1.0):
        sent_pred = "降温退潮"
    elif (fg_score is not None and fg_score < 30 and dt_n <= 8) or (bias >= 1.0 and (yzt is None or yzt >= 1.0)):
        sent_pred = "升温"
    else:
        sent_pred = "分化震荡"

    # 3. 量能预判
    if bias >= 0.8 or (tv_chg is not None and tv_chg <= -12 and dir_pred != "看跌"):
        vol_pred = "放量"
    elif bias <= -0.8:
        vol_pred = "缩量"
    else:
        vol_pred = "持平"

    # 4. 重点关注板块 (取主线/弹性板块)
    sectors = [
        {"name": s.get("name"), "role": s.get("role"), "why": s.get("why")}
        for s in (focus.get("sectors") or [])
        if s.get("name") and s.get("role") in ("主线", "弹性", "观察")
    ][:4]

    s1, r1 = levels.get("s1"), levels.get("r1")
    range_text = f"支撑 {s1:.0f} ~ 压力 {r1:.0f}" if (s1 and r1) else "未获取完整支撑压力位"
    conf_level = "高" if abs(bias) >= 1.8 else ("中" if abs(bias) >= 0.9 else "低")

    return {
        "target_date": target_date,
        "base_date": base_date,
        "created_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "stage": stage,
        "status": "pending",
        "prediction": {
            "index_direction": dir_pred,
            "direction_rule": "次日上证涨跌 > +0.30% 为看涨，<-0.30% 为看跌，[-0.30%, +0.30%] 为震荡",
            "expected_range": range_text,
            "s1": s1,
            "r1": r1,
            "sentiment_trend": sent_pred,
            "volume_trend": vol_pred,
            "focus_sectors": sectors,
            "risk_warnings": (focus.get("risk") or [])[:3],
            "rule_bias": round(bias, 2),
            "confidence_tag": conf_level,
            "external_drivers": drivers_ext,
            "internal_drivers": drivers_int,
        },
        "base_snapshot": {
            "sh_close": sh_idx.get("close"),
            "sh_pct": sh_pct,
            "turnover_yi": tv.get("amount_yi"),
            "limit_up": lim.get("limit_up"),
            "limit_down": dt_n,
            "seal_rate": sr,
            "prev_zt_avg_pct": yzt,
            "fear_greed": fg_score,
            "global_tone": tone_label,
            "global_quotes": [
                {"name": q.get("name"), "pct": q.get("pct")}
                for q in (glb.get("quotes") or [])
                if q.get("name") in ("标普500", "纳斯达克", "恒生指数", "富时A50期货", "离岸人民币")
            ],
        },
        "verification": None,
        "attribution": None,
    }


def evaluate_verification(
    entry: Dict[str, Any],
    actual_review: Dict[str, Any],
    news_items: Optional[List[Dict[str, Any]]] = None,
    actual_global: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    纯函数: 对比预判与目标日真实收盘结果, 并自动检索【外围】与【内因】原因
    """
    pred = entry.get("prediction") or {}
    base = entry.get("base_snapshot") or {}

    sh = next((x for x in (actual_review.get("indices") or []) if x.get("symbol") == "sh000001"), {})
    cyb = next((x for x in (actual_review.get("indices") or []) if x.get("symbol") == "sz399006"), {})
    hs300 = next((x for x in (actual_review.get("indices") or []) if x.get("symbol") == "sh000300"), {})
    zz1000 = next((x for x in (actual_review.get("indices") or []) if x.get("symbol") == "sh000852"), {})
    sh_pct = sh.get("pct")
    actual_dir = _classify_direction(sh_pct)

    tv = actual_review.get("turnover") or {}
    actual_vol = _classify_volume(tv.get("change_pct"))

    lim = actual_review.get("limits") or {}
    fg = actual_review.get("fear_greed") or {}
    br = actual_review.get("breadth") or {}
    actual_sent = _classify_sentiment_change(
        {"limit_up": base.get("limit_up"), "seal_rate": base.get("seal_rate")},
        lim,
        base.get("fear_greed"),
        fg.get("score"),
    )

    # 板块预判验证: 检查预判板块在当日申万一级中的真实表现
    sw_rows = (actual_review.get("sw") or {}).get("rows") or []
    sw_map = {r.get("name"): (i + 1, r.get("pct")) for i, r in enumerate(sw_rows)}
    sector_checks = []
    sector_hits = 0
    for s in (pred.get("focus_sectors") or []):
        nm = s.get("name")
        if nm in sw_map:
            rk, spct = sw_map[nm]
            ok = spct is not None and (spct > 0 or rk <= 10)
            if ok:
                sector_hits += 1
            sector_checks.append({"name": nm, "role": s.get("role"), "rank": rk, "pct": spct, "hit": ok})
        else:
            sector_checks.append({"name": nm, "role": s.get("role"), "rank": None, "pct": None, "hit": None})

    dir_hit = (pred.get("index_direction") == actual_dir) if actual_dir != "未知" else False
    # 宽松判定: 预判震荡且实际涨跌在 [-0.5%, +0.5%] 视为接近命中; 预判看涨/看跌若方向同向(>0 或 <0)记为同向偏离
    dir_same_sign = (
        (pred.get("index_direction") == "看涨" and sh_pct is not None and sh_pct > 0)
        or (pred.get("index_direction") == "看跌" and sh_pct is not None and sh_pct < 0)
        or (pred.get("index_direction") == "震荡" and sh_pct is not None and abs(sh_pct) <= 0.5)
    )
    sent_hit = (pred.get("sentiment_trend") == actual_sent) if actual_sent != "未知" else False
    vol_hit = (pred.get("volume_trend") == actual_vol) if actual_vol != "未知" else False

    if dir_hit and sent_hit:
        overall = "命中"
    elif dir_hit or dir_same_sign or sent_hit:
        overall = "部分命中"
    else:
        overall = "失误"

    verification = {
        "verified_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "overall_result": overall,
        "direction_hit": dir_hit,
        "sentiment_hit": sent_hit,
        "volume_hit": vol_hit,
        "actual": {
            "sh_close": sh.get("close"),
            "sh_pct": sh_pct,
            "cyb_pct": cyb.get("pct"),
            "index_direction": actual_dir,
            "turnover_yi": tv.get("amount_yi"),
            "turnover_chg_pct": tv.get("change_pct"),
            "volume_trend": actual_vol,
            "limit_up": lim.get("limit_up"),
            "limit_down": lim.get("limit_down"),
            "seal_rate": lim.get("seal_rate"),
            "prev_zt_avg_pct": lim.get("prev_zt_avg_pct"),
            "up_ratio": br.get("up_ratio") if br.get("available") else None,
            "sentiment_trend": actual_sent,
            "top_sw": [{"name": r.get("name"), "pct": r.get("pct")} for r in sw_rows[:3]],
            "bottom_sw": [{"name": r.get("name"), "pct": r.get("pct")} for r in sw_rows[-3:]],
        },
        "sector_checks": sector_checks,
        "sector_hit_count": sector_hits,
    }

    # ---------- 自动检索原因: 【外围】 + 【内因】 ----------
    ext_reasons: List[str] = []
    int_reasons: List[str] = []

    # 1) 外围盘面变化对比
    base_glb = {x["name"]: x.get("pct") for x in (base.get("global_quotes") or [])}
    cur_glb = {x.get("name"): x.get("pct") for x in (actual_global or [])}
    for nm in ("富时A50期货", "恒生指数", "纳斯达克", "标普500", "离岸人民币"):
        p_cur = cur_glb.get(nm)
        if p_cur is not None and abs(p_cur) >= 1.0:
            ext_reasons.append(f"{nm} 波动显著（{p_cur:+.2f}%），对A股风险偏好形成直接映射")
        elif nm in base_glb and p_cur is not None and base_glb[nm] is not None and abs(p_cur - base_glb[nm]) >= 1.2:
            ext_reasons.append(f"{nm} 较预判基准变动较大（{base_glb[nm]:+.2f}% → {p_cur:+.2f}%）")

    # 2) 消息面检索 (外围 vs 内因)
    for item in (news_items or []):
        imp = item.get("importance") or 0
        if imp < 50:
            continue
        ai = item.get("interpretation") or {}
        take = ai.get("headline_take") or item.get("title_zh") or item.get("title")
        if not take:
            continue
        stance = ai.get("stance_label") or ""
        reg = item.get("region")
        txt = f"[{item.get('source', '快讯')}/{stance}] {take}"
        if reg == "foreign" and len(ext_reasons) < 4:
            ext_reasons.append(txt)
        elif reg != "foreign" and len(int_reasons) < 4:
            int_reasons.append(txt)

    # 3) 内因盘面微结构诊断
    tv_chg = tv.get("change_pct")
    if pred.get("index_direction") == "看涨" and not dir_hit and tv_chg is not None and tv_chg <= -5:
        int_reasons.append(f"量能未能配合：两市成交额较前日萎缩 {tv_chg:.1f}%，场外增量不足导致上攻乏力")
    elif pred.get("index_direction") == "看跌" and not dir_hit and tv_chg is not None and tv_chg >= 8:
        int_reasons.append(f"增量资金超预期进场：两市放量 {tv_chg:+.1f}% 承接抛压并推动修复")

    sr_a = lim.get("seal_rate")
    dt_a = lim.get("limit_down") or 0
    yzt_a = lim.get("prev_zt_avg_pct")
    if dt_a >= 15 or (sr_a is not None and sr_a < 60) or (yzt_a is not None and yzt_a < -1.0):
        sr_txt = f"{sr_a}%" if sr_a is not None else "--"
        yzt_txt = f"{yzt_a:+.2f}%" if yzt_a is not None else "--"
        int_reasons.append(f"短线接力生态恶化：跌停 {dt_a} 家、封板率 {sr_txt}、昨涨停均涨 {yzt_txt}，引发情绪退潮")

    if hs300.get("pct") is not None and zz1000.get("pct") is not None:
        spread = zz1000["pct"] - hs300["pct"]
        if abs(spread) >= 1.2:
            lead = "小盘题材" if spread > 0 else "大盘权重"
            int_reasons.append(f"盘中风格剧烈分化：{lead}大幅跑赢（中证1000 vs 沪深300 差值 {spread:+.2f}%）")

    if sw_rows:
        top_names = "、".join(f"{r['name']}({r['pct']:+.2f}%)" for r in sw_rows[:2] if r.get("pct") is not None)
        bot_names = "、".join(f"{r['name']}({r['pct']:+.2f}%)" for r in sw_rows[-2:] if r.get("pct") is not None)
        if top_names and bot_names:
            int_reasons.append(f"板块轮动表现：{top_names} 领涨，而 {bot_names} 领跌拖累")

    if not ext_reasons:
        ext_reasons.append("外围市场及海外消息面整体平稳，未见显著超预期外部冲击")
    if not int_reasons:
        int_reasons.append("A股内部量能与板块按常规结构运行，未检索到突发性内因异动")

    sh_pct_txt = f"{sh_pct:+.2f}%" if sh_pct is not None else "数据缺失"
    if overall == "命中":
        lesson = f"预判方向（{pred.get('index_direction')}）与情绪（{pred.get('sentiment_trend')}）均与实盘一致，多维因子共振有效。"
    elif overall == "部分命中":
        lesson = f"实盘大盘 {actual_dir}（{sh_pct_txt}）、情绪 {actual_sent}，局部偏差主要受外围波动与盘中量能/板块轮动节奏影响。"
    else:
        lesson = f"预判「{pred.get('index_direction')} / {pred.get('sentiment_trend')}」失误，实盘「{actual_dir}({sh_pct_txt}) / {actual_sent}」，需重点复盘外围预期差与盘中量能/接力反馈。"

    return {
        "status": "verified",
        "verification": verification,
        "attribution": {
            "external_reasons": ext_reasons,
            "internal_reasons": int_reasons,
            "lesson": lesson,
        },
    }


# ---------------------------------------------------------------------------
# 台账管理引擎
# ---------------------------------------------------------------------------
class PredictionJournalEngine:
    def __init__(self, market_report, news_engine=None, journal_dir: str = JOURNAL_DIR) -> None:
        self.market_report = market_report
        self.news_engine = news_engine
        self.journal_dir = journal_dir
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self._sync_cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._sync_bg_running: bool = False

    def _path(self, target_date: str) -> str:
        return os.path.join(self.journal_dir, f"journal_{target_date}.json")

    def _load_one(self, target_date: str) -> Optional[Dict[str, Any]]:
        p = self._path(target_date)
        if not os.path.exists(p):
            return None
        try:
            with open(p, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def _save_one(self, target_date: str, obj: Dict[str, Any]) -> None:
        with self._lock:
            atomic_write_json(self._path(target_date), obj, indent=2)

    def generate_prediction(self, force: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
        """
        为当前 focus_date 生成结构化可验证预判:
        - 盘后 (15:30+): 生成「盘后初版」(基于A股收盘, 尚未包含当夜美股)
        - 盘前 (05:30~09:25): 生成/刷新「盘前终版」(已含隔夜美股收盘与A50夜盘)
        - 开盘后 (09:25~15:15): 锁定今日预判, 不允许再改动
        """
        now = now or now_cn()
        focus = self.market_report.build_focus(now=now)
        target_date = focus.get("focus_date")
        if not target_date:
            raise RuntimeError("无法解析目标预测交易日")
        existing = self._load_one(target_date)
        if existing and existing.get("status") == "verified":
            return existing

        today_str = now.strftime("%Y-%m-%d")
        base_date_cur = str(focus.get("base_date") or "")[:10]
        is_preopen = (target_date == today_str and PREOPEN_START_TIME <= now.time() < PREOPEN_LOCK_TIME)
        is_locked = (target_date == today_str and now.time() >= PREOPEN_LOCK_TIME) or (target_date < today_str)
        # 盘中 09:25~15:05 禁止用昨日(T-1)收盘数据为明日(T+1)抢跑落盘锁死，避免 15:30 真实收盘后被跳过
        is_intraday_early_next = (
            target_date > today_str
            and base_date_cur < today_str
            and PREOPEN_LOCK_TIME <= now.time() < dtime(15, 5)
        )

        # 09:25 开盘后无条件锁定（含 existing is None 严禁开盘后事后补建当日预判污染历史胜率）
        if is_locked:
            if existing:
                return existing
            return {
                "target_date": target_date,
                "status": "skipped_locked",
                "message": f"目标交易日 {target_date} 已过 09:25 赛前锁定时间，禁止事后补建预判",
            }

        if is_intraday_early_next and not force:
            if existing:
                return existing
            return {
                "target_date": target_date,
                "status": "waiting_close",
                "message": f"盘中时段等待今日收盘后再基于真实收盘生成 {target_date} 盘后初版预判",
            }

        if existing and not force:
            # 若已有盘后初版, 且当前正好处于目标日盘前, 自动升级为盘前终版(融合隔夜美股)
            if is_preopen and "盘前终版" not in str(existing.get("stage") or ""):
                return self.refresh_preopen_prediction(now=now) or existing
            # 若已有记录基于较旧基期(如误在盘中用T-1生成)且现在已拿到更新收盘基期，自动升级为真实收盘初版
            ex_base = str(existing.get("base_date") or "")[:10]
            if not (base_date_cur and ex_base and base_date_cur > ex_base):
                return existing

        review = self.market_report.build_review(focus.get("base_date"), now=now)
        stage = "盘前终版（已含隔夜美股/A50）" if is_preopen else "盘后初版（未含当夜美股）"
        payload = build_prediction_payload(focus, review, stage=stage)
        with self._lock:
            latest = self._load_one(target_date)
            if latest and latest.get("status") == "verified":
                return latest
            if latest and not force:
                if is_preopen and "盘前终版" not in str(latest.get("stage") or ""):
                    pass
                else:
                    ex_base = str(latest.get("base_date") or "")[:10]
                    if not (base_date_cur and ex_base and base_date_cur > ex_base):
                        return latest
            ref_entry = latest or existing
            if ref_entry and str(ref_entry.get("stage") or "").startswith("盘后初版") and is_preopen:
                payload["initial_direction"] = (ref_entry.get("prediction") or {}).get("index_direction")
                payload["initial_created_at"] = ref_entry.get("created_at")
            self._save_one(target_date, payload)
        return payload

    def refresh_preopen_prediction(self, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """
        盘前 (05:30~09:25, 美股已收盘) 刷新今日预判:
        融合隔夜美股收盘、富时A50夜盘与凌晨突发消息, 生成盘前终版并保留初版方向对比。
        """
        now = now or now_cn()
        if not (PREOPEN_START_TIME <= now.time() < PREOPEN_LOCK_TIME):
            return None
        focus = self.market_report.build_focus(now=now)
        target_date = focus.get("focus_date")
        if target_date != now.strftime("%Y-%m-%d"):
            return None
        existing = self._load_one(target_date)
        if existing and existing.get("status") == "verified":
            return existing
        review = self.market_report.build_review(focus.get("base_date"), now=now)
        payload = build_prediction_payload(focus, review, stage="盘前终版（已含隔夜美股/A50）")
        with self._lock:
            latest = self._load_one(target_date)
            if latest and latest.get("status") == "verified":
                return latest
            ref_entry = latest or existing
            if ref_entry:
                prev_pred = ref_entry.get("prediction") or {}
                payload["initial_direction"] = ref_entry.get("initial_direction") or prev_pred.get("index_direction")
                payload["initial_created_at"] = ref_entry.get("initial_created_at") or ref_entry.get("created_at")
            self._save_one(target_date, payload)
        return payload

    def verify_prediction(self, target_date: str, force: bool = False, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """验证指定日期的预判记录; 目标日尚未收盘则跳过"""
        entry = self._load_one(target_date)
        if not entry:
            return None
        if entry.get("status") == "verified" and not force:
            return entry

        now = now or now_cn()
        today_str = now.strftime("%Y-%m-%d")
        if target_date > today_str:
            return entry
        if target_date == today_str and now.time() < CLOSE_VERIFY_TIME:
            return entry

        actual_review = self.market_report.build_review(target_date, now=now)
        if not actual_review or actual_review.get("date") != target_date:
            return entry

        is_same_day_verify = (target_date == today_str)
        news_items = []
        if self.news_engine is not None:
            try:
                raw_news = self.news_engine.list_news(min_importance=50, sort="importance", limit=30).get("data") or []
                if is_same_day_verify:
                    news_items = raw_news
                else:
                    # 历史延迟补验证仅保留发布日期在 target_date 当日或前一日的新闻，杜绝把数日后新闻写进历史归因
                    t_dt = datetime.strptime(target_date, "%Y-%m-%d").date()
                    valid_days = {target_date, (t_dt - timedelta(days=1)).isoformat()}
                    news_items = [
                        it for it in raw_news
                        if str(it.get("published_at") or it.get("time") or "")[:10] in valid_days
                    ]
            except Exception as e:
                logger.warning("journal news fetch failed: %s", e)

        actual_global = []
        if is_same_day_verify:
            try:
                actual_global = self.market_report.global_quotes()
            except Exception:
                pass

        res = evaluate_verification(entry, actual_review, news_items=news_items, actual_global=actual_global)
        with self._lock:
            latest = self._load_one(target_date)
            if latest and latest.get("status") == "verified" and not force:
                return latest
            target = latest if latest is not None else entry
            target["status"] = res["status"]
            target["verification"] = res["verification"]
            target["attribution"] = res["attribution"]
            self._save_one(target_date, target)
            return target

    def sync_and_verify_all(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """自动验证所有已到收盘时刻的历史待核对预判, 并确保当期预判存在（前台访问 60s SWR 秒返）"""
        sync_lock = getattr(self, "_sync_lock", None)
        if sync_lock is None:
            sync_lock = threading.Lock()
            self._sync_lock = sync_lock
        if now is None:
            now_ts = time.time()
            with sync_lock:
                cached = getattr(self, "_sync_cache", None)
                if cached and (now_ts - cached[0]) < 60.0:
                    return cached[1]
            # 若磁盘已有台账记录，先毫秒返磁盘台账，后台单飞执行验证与补生成
            if os.path.isdir(self.journal_dir) and any(
                f.startswith("journal_") and f.endswith(".json") for f in os.listdir(self.journal_dir)
            ):
                need_bg = False
                with sync_lock:
                    if not getattr(self, "_sync_bg_running", False):
                        self._sync_bg_running = True
                        need_bg = True
                if need_bg:
                    def _bg_sync() -> None:
                        try:
                            with request_priority("background"):
                                res_bg = self._sync_and_verify_all_sync(now_cn())
                            with sync_lock:
                                self._sync_cache = (time.time(), res_bg)
                            realtime_hub.publish("journal")
                        except Exception as exc:
                            logger.warning("journal bg sync failed: %s", exc)
                        finally:
                            with sync_lock:
                                self._sync_bg_running = False

                    threading.Thread(target=_bg_sync, daemon=True, name="journal-swr").start()
                if cached:
                    return cached[1]
                snap = self.get_journal()
                with sync_lock:
                    if self._sync_cache is None:
                        self._sync_cache = (now_ts - 55.0, snap)
                return snap

        res = self._sync_and_verify_all_sync(now or now_cn())
        if now is None:
            with sync_lock:
                self._sync_cache = (time.time(), res)
            realtime_hub.publish("journal")
        return res

    def _sync_and_verify_all_sync(self, now: datetime) -> Dict[str, Any]:
        if os.path.isdir(self.journal_dir):
            for fname in sorted(os.listdir(self.journal_dir)):
                if fname.startswith("journal_") and fname.endswith(".json"):
                    td = fname[8:18]
                    try:
                        self.verify_prediction(td, now=now)
                    except Exception as e:
                        logger.warning("verify %s failed: %s", td, e)
        try:
            self.generate_prediction(force=False, now=now)
        except Exception as e:
            logger.warning("auto generate prediction failed: %s", e)
        return self.get_journal()

    def get_journal(self, limit: int = 30) -> Dict[str, Any]:
        records: List[Dict[str, Any]] = []
        if os.path.isdir(self.journal_dir):
            names = sorted(
                (f for f in os.listdir(self.journal_dir) if f.startswith("journal_") and f.endswith(".json")),
                reverse=True,
            )
            for fname in names[:limit]:
                obj = self._load_one(fname[8:18])
                if obj:
                    records.append(obj)

        verified = [r for r in records if r.get("status") == "verified" and r.get("verification")]
        hit_cnt = sum(1 for r in verified if r["verification"].get("overall_result") == "命中")
        part_cnt = sum(1 for r in verified if r["verification"].get("overall_result") == "部分命中")
        miss_cnt = sum(1 for r in verified if r["verification"].get("overall_result") == "失误")
        dir_valid = [r for r in verified if (r["verification"].get("actual") or {}).get("index_direction") != "未知"]
        sent_valid = [r for r in verified if (r["verification"].get("actual") or {}).get("sentiment_trend") != "未知"]
        dir_hits = sum(1 for r in dir_valid if r["verification"].get("direction_hit"))
        sent_hits = sum(1 for r in sent_valid if r["verification"].get("sentiment_hit"))
        n_ver = len(verified)
        n_dir = len(dir_valid)
        n_sent = len(sent_valid)

        return {
            "latest": records[0] if records else None,
            "records": records,
            "stats": {
                "total": len(records),
                "verified": n_ver,
                "pending": len(records) - n_ver,
                "hit": hit_cnt,
                "partial": part_cnt,
                "miss": miss_cnt,
                "direction_accuracy_pct": _r(dir_hits / n_dir * 100, 1) if n_dir else None,
                "sentiment_accuracy_pct": _r(sent_hits / n_sent * 100, 1) if n_sent else None,
            },
        }

