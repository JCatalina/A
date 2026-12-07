"""
盘中 6 维客观情绪温度评分、6 大风控熔断闸门与今昨结构化对比行（纯函数）
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from engines.intraday.utils import SENTIMENT_DIMENSIONS, _clamp_score, _mean_valid, _r


def compute_sentiment_score(
    limits: Dict[str, Any],
    breadth: Dict[str, Any],
    turnover: Dict[str, Any],
    capital_flow: Dict[str, Any],
    themes: Dict[str, Any],
    is_prev: bool = False,
) -> Dict[str, Any]:
    """
    6 维度客观情绪温度计 (0~100, 缺项自动重归一化):
    - 当 is_prev=True 时, 仅基于昨日可回溯/昨日存档字段计算昨日对照情绪分
    """
    lim = limits or {}
    br = breadth or {}
    tv = turnover or {}
    cf = capital_flow or {}
    th = themes or {}

    if is_prev:
        up_ratio = br.get("prev_up_ratio")
        p_gt5, p_lt5 = br.get("prev_gt5"), br.get("prev_lt5")
        gt5_share = (p_gt5 / (p_gt5 + p_lt5) * 100) if (p_gt5 is not None and p_lt5 is not None and (p_gt5 + p_lt5) > 0) else None
        same_ratio = None
        main_net = cf.get("prev_main_yi")
        main_attack = []
    else:
        up_ratio = br.get("up_ratio") if br.get("available") else None
        gt5, lt5 = br.get("gt5"), br.get("lt5")
        gt5_share = (gt5 / (gt5 + lt5) * 100) if (gt5 is not None and lt5 is not None and (gt5 + lt5) > 0) else None
        same_ratio = tv.get("same_time_ratio") if tv.get("available") else None
        main_net = cf.get("main_yi") if cf.get("available") else None
        main_attack = th.get("main_attack") or []

    relay_sub = _mean_valid([
        _clamp_score(lim.get("prev_zt_avg_pct"), -3.0, 5.0),
        _clamp_score(lim.get("prev_zt_up_ratio"), 20.0, 85.0),
        _clamp_score(lim.get("prev_lianban_avg_pct"), -4.0, 6.0),
    ])
    breadth_sub = _mean_valid([
        _clamp_score(up_ratio, 15.0, 85.0),
        _clamp_score(gt5_share, 15.0, 85.0),
    ])
    limit_sub = _mean_valid([
        _clamp_score(lim.get("limit_up"), 15.0, 100.0),
        _clamp_score(lim.get("seal_rate"), 45.0, 90.0),
        _clamp_score(lim.get("max_board"), 2.0, 8.0),
        _clamp_score(lim.get("promotion_rate"), 5.0, 35.0),
    ])
    loss_sub = _mean_valid([
        _clamp_score(lim.get("limit_down"), 0.0, 30.0, invert=True),
        _clamp_score(lim.get("big_loss_rate"), 0.0, 35.0, invert=True),
    ])
    flow_sub = _mean_valid([
        _clamp_score(same_ratio, 0.70, 1.35),
        _clamp_score(main_net, -400.0, 300.0),
    ])
    top_net = _mean_valid([x.get("net_yi") for x in main_attack[:3]]) if main_attack else None
    cohesion_sub = _mean_valid([
        _clamp_score(lim.get("top3_theme_share_pct"), 15.0, 55.0),
        _clamp_score(top_net, 0.0, 80.0),
    ])

    raw_scores = {
        "relay_premium": relay_sub,
        "breadth": breadth_sub,
        "limit_ecology": limit_sub,
        "loss_control": loss_sub,
        "volume_flow": flow_sub,
        "theme_cohesion": cohesion_sub,
    }

    components = []
    used_weight = 0.0
    weighted_sum = 0.0
    for key, name, weight, formula in SENTIMENT_DIMENSIONS:
        sc = raw_scores.get(key)
        if sc is None:
            components.append({
                "key": key, "name": name, "weight_pct": round(weight * 100),
                "score": None, "formula": formula, "available": False,
            })
            continue
        used_weight += weight
        weighted_sum += sc * weight
        components.append({
            "key": key, "name": name, "weight_pct": round(weight * 100),
            "score": _r(sc, 1), "formula": formula, "available": True,
        })

    if used_weight <= 0:
        return {"available": False, "score": None, "components": components, "used_dims": 0}

    final_score = round(weighted_sum / used_weight, 1)
    if final_score < 25:
        label = "极冷 · 冰点"
    elif final_score < 42:
        label = "偏冷 · 弱势"
    elif final_score < 58:
        label = "中性 · 震荡"
    elif final_score < 75:
        label = "偏暖 · 活跃"
    else:
        label = "高热 · 亢奋"

    used_dims = sum(1 for c in components if c["available"])
    return {
        "available": True,
        "score": final_score,
        "label": label,
        "used_dims": used_dims,
        "used_weight": round(used_weight, 2),
        "low_coverage": (used_weight < 0.5 or used_dims < 3),
        "components": components,
    }


def evaluate_participation_decision(
    turnover: Dict[str, Any],
    lim_today: Dict[str, Any],
    lim_prev: Dict[str, Any],
    breadth: Dict[str, Any],
    capital_flow: Dict[str, Any],
    indices_style: Dict[str, Any],
    themes: Dict[str, Any],
    score_today: Dict[str, Any],
    score_prev: Dict[str, Any],
    timeline: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    6 大硬性风控闸门 + 情绪周期定位 + 四档参与建议。
    """
    lt = lim_today or {}
    lp = lim_prev or {}
    br = breadth or {}
    tv = turnover or {}
    cf = capital_flow or {}
    style = indices_style or {}
    sc_t = score_today.get("score")
    sc_p = score_prev.get("score")
    delta_sc = _r(sc_t - sc_p, 1) if (sc_t is not None and sc_p is not None) else None

    gates: List[Dict[str, Any]] = []

    dt_n = lt.get("limit_down")
    lt5_n = br.get("lt5") if br.get("available") else None
    dt_p = lp.get("limit_down")
    rule1 = "绿: 跌停≤5且大跌(<-5%)≤150 ｜ 黄: 跌停6~14或大跌151~250 ｜ 红(熔断): 跌停≥15或大跌>250"
    if dt_n is None and lt5_n is None:
        g1 = ("warn", "缺口", "跌停与大跌数据暂缺", "亏钱效应数据不足，按谨慎对待")
    elif (dt_n is not None and dt_n >= 15) or (lt5_n is not None and lt5_n > 250):
        g1 = ("block", "熔断", f"跌停 {dt_n if dt_n is not None else '—'} 家 / 大跌 {lt5_n if lt5_n is not None else '—'} 家",
              "跌停或大跌家数触发红线，亏钱效应正在扩散")
    elif (dt_n is not None and dt_n >= 6) or (lt5_n is not None and lt5_n > 150):
        g1 = ("warn", "警戒", f"跌停 {dt_n if dt_n is not None else '—'} 家 / 大跌 {lt5_n if lt5_n is not None else '—'} 家",
              "局部存在亏钱效应，避免追高高位股")
    elif dt_n is None or lt5_n is None:
        g1 = ("warn", "缺口", f"跌停 {dt_n if dt_n is not None else '—'} 家 / 大跌 {lt5_n if lt5_n is not None else '—'} 家",
              "亏钱效应仅单侧可读，缺失侧无法排除风险，暂不给绿灯")
    else:
        g1 = ("pass", "通过", f"跌停 {dt_n} 家 / 大跌 {lt5_n} 家",
              "市场无明显恐慌杀跌，亏钱效应可控")
    gates.append({
        "key": "loss_gate", "name": "1. 亏钱效应红线", "status": g1[0], "status_label": g1[1],
        "current_text": g1[2], "prev_text": f"昨跌停 {dt_p} 家" if dt_p is not None else "昨 —",
        "rule_text": rule1, "reason": g1[3],
    })

    yzt_avg = lt.get("prev_zt_avg_pct")
    yzt_up = lt.get("prev_zt_up_ratio")
    yzt_lb = lt.get("prev_lianban_avg_pct")
    big_loss = lt.get("big_loss_rate")
    rule2 = "绿: 昨涨停均涨≥+1.0%且红盘≥55%且大面<15% ｜ 黄: 均涨-1%~+1%或大面15%~25% ｜ 红(熔断): 均涨<-1.0%或连板均跌<-1.5%或大面≥25%"
    if yzt_avg is None:
        g2 = ("warn", "缺口", "昨日涨停溢价暂缺", "接力赚钱效应缺失，按谨慎处理")
    elif yzt_avg < -1.0 or (yzt_lb is not None and yzt_lb < -1.5) or (big_loss is not None and big_loss >= 25.0):
        g2 = ("block", "熔断",
              f"昨涨停均 {yzt_avg:+.2f}% · 红盘 {yzt_up if yzt_up is not None else '—'}% · 大面 {big_loss if big_loss is not None else '—'}%",
              "昨日打板/连板资金普遍吃面，接力生态恶化")
    elif yzt_avg >= 1.0 and (yzt_up is None or yzt_up >= 55.0) and (big_loss is None or big_loss < 15.0):
        g2 = ("pass", "通过",
              f"昨涨停均 {yzt_avg:+.2f}% · 红盘 {yzt_up if yzt_up is not None else '—'}% · 大面 {big_loss if big_loss is not None else '—'}%",
              "昨日打板隔日溢价良性，短线接力有正反馈")
    else:
        g2 = ("warn", "警戒",
              f"昨涨停均 {yzt_avg:+.2f}% · 红盘 {yzt_up if yzt_up is not None else '—'}% · 大面 {big_loss if big_loss is not None else '—'}%",
              "接力溢价一般或存在一定大面率，只看不宜追高")
    prev_yzt = lp.get("prev_zt_avg_pct")
    gates.append({
        "key": "relay_gate", "name": "2. 接力安全红线", "status": g2[0], "status_label": g2[1],
        "current_text": g2[2], "prev_text": f"昨均 {prev_yzt:+.2f}%" if prev_yzt is not None else "昨 —",
        "rule_text": rule2, "reason": g2[3],
    })

    sr = lt.get("seal_rate")
    zt_n = lt.get("limit_up") or 0
    zb_n = lt.get("broken") or 0
    # 封板率 sr = zt / (zt + zb) < 60% 代数等价于 zb > zt * (2/3)，避免原 zb > 0.6*zt 与黄灯 60%~72% 冲突
    rule3 = "绿: 封板率≥72% ｜ 黄: 60%≤封板率<72% ｜ 红(熔断): 封板率<60%（即炸板数>涨停数×2/3）"
    if sr is None:
        g3 = ("warn", "缺口", "封板率暂缺", "涨停稳定性未知")
    elif sr < 60.0:
        g3 = ("block", "熔断", f"封板率 {sr:.1f}%（涨停{zt_n} / 炸板{zb_n}）", "大量涨停板被砸开，资金分歧剧烈、接盘意愿弱")
    elif sr >= 72.0:
        g3 = ("pass", "通过", f"封板率 {sr:.1f}%（涨停{zt_n} / 炸板{zb_n}）", "封板意愿坚定，盘面承接力强")
    else:
        g3 = ("warn", "警戒", f"封板率 {sr:.1f}%（涨停{zt_n} / 炸板{zb_n}）", "封板率处于警戒区间，追板易炸板吃面")
    prev_sr = lp.get("seal_rate")
    gates.append({
        "key": "seal_gate", "name": "3. 封板稳定性红线", "status": g3[0], "status_label": g3[1],
        "current_text": g3[2], "prev_text": f"昨封板率 {prev_sr:.1f}%" if prev_sr is not None else "昨 —",
        "rule_text": rule3, "reason": g3[3],
    })

    same_ratio = tv.get("same_time_ratio") if tv.get("available") else None
    est_yi = tv.get("estimated_full_yi") if tv.get("available") else None
    up_ratio = br.get("up_ratio") if br.get("available") else None
    rule4 = "绿: 同刻量比≥0.95且预计≥8000亿 ｜ 黄: 同刻量比<0.95或预计<8000亿 ｜ 红(熔断): 同刻放量>20%且上涨占比<35%(放量派发)"
    if same_ratio is None or tv.get("partial_market"):
        g4 = ("warn", "缺口", "分时量比暂缺或单市口径不完整", "量能对比缺失")
    elif tv.get("early_estimate"):
        g4 = ("warn", "采样中", f"早盘前5分同刻量比 {same_ratio:.2f}x", "开盘前5分钟量能推算波动极大，暂不作为硬阈值放行")
    elif same_ratio > 1.20 and up_ratio is not None and up_ratio < 35.0:
        g4 = ("block", "熔断", f"同刻量比 {same_ratio:.2f}x（上涨占比 {up_ratio:.1f}%）", "放量普跌疑似资金高位派发，严防接盘")
    elif same_ratio > 1.20 and up_ratio is None:
        g4 = ("warn", "缺口", f"同刻量比 {same_ratio:.2f}x（上涨占比暂缺）", "显著放量但缺少涨跌分布，无法排除放量派发")
    elif same_ratio >= 0.95 and (est_yi is None or est_yi >= 8000):
        est_txt = f"预计 {est_yi / 1e4:.2f}万亿" if est_yi else "量能达标"
        g4 = ("pass", "通过", f"同刻量比 {same_ratio:.2f}x · {est_txt}", "场内交投活跃、增量资金承接充足")
    else:
        est_txt = f"预计 {est_yi / 1e4:.2f}万亿" if est_yi else ""
        g4 = ("warn", "警戒", f"同刻量比 {same_ratio:.2f}x {est_txt}".strip(), "缩量格局下轮动快、持续性难保证")
    prev_full = tv.get("prev_full_yi")
    gates.append({
        "key": "volume_gate", "name": "4. 量能配合红线", "status": g4[0], "status_label": g4[1],
        "current_text": g4[2], "prev_text": f"昨全天 {prev_full / 1e4:.2f}万亿" if prev_full else "昨 —",
        "rule_text": rule4, "reason": g4[3],
    })

    sh_pct = style.get("sh_pct")
    weight_divergence = sh_pct is not None and sh_pct >= 0.30 and up_ratio is not None and up_ratio < 40.0
    rule5 = "绿: 上涨占比≥55%且无权重虚涨 ｜ 黄: 占比30%~55%或上证涨≥0.3%但占比<40%(权重虚涨) ｜ 红(熔断): 上涨占比<30%(普跌)"
    if up_ratio is None:
        g5 = ("warn", "缺口", "涨跌分布暂缺", "市场宽度缺失")
    elif up_ratio < 30.0:
        g5 = ("block", "熔断", f"上涨占比 {up_ratio:.1f}%（{br.get('up')}/{br.get('down')}）", "全市场超七成个股下跌，泥沙俱下勿伸手")
    elif weight_divergence:
        g5 = ("warn", "警戒", f"上涨占比 {up_ratio:.1f}%（上证 {sh_pct:+.2f}%）", "权重护盘但多数个股下跌（赚指数不赚钱），谨防回落")
    elif up_ratio >= 55.0:
        g5 = ("pass", "通过", f"上涨占比 {up_ratio:.1f}%（{br.get('up')}涨/{br.get('down')}跌）", "市场宽度健康，个股普涨有赚钱效应")
    else:
        g5 = ("warn", "警戒", f"上涨占比 {up_ratio:.1f}%（{br.get('up')}涨/{br.get('down')}跌）", "涨跌互现分化震荡，仅适合盯核心主线")
    prev_ur = br.get("prev_up_ratio")
    gates.append({
        "key": "breadth_gate", "name": "5. 宽度与背离红线", "status": g5[0], "status_label": g5[1],
        "current_text": g5[2], "prev_text": f"昨上涨占比 {prev_ur:.1f}%" if prev_ur is not None else "昨存档缺失",
        "rule_text": rule5, "reason": g5[3],
    })

    scores_hist = [pt.get("score") for pt in (timeline or []) if pt.get("score") is not None]
    if sc_t is not None:
        scores_hist_with_cur = scores_hist + [sc_t]
    else:
        scores_hist_with_cur = scores_hist
    peak_score = max(scores_hist_with_cur) if scores_hist_with_cur else None
    drawdown = _r(peak_score - sc_t, 1) if (peak_score is not None and sc_t is not None) else None
    rule6 = "绿: 较日内峰值回落<8分 ｜ 黄: 回落8~12分 ｜ 红(熔断): 回落≥12分(盘中情绪跳水)"
    g6_sampling = (len(scores_hist) < 2 or drawdown is None)
    if g6_sampling:
        g6 = ("warn", "采样中", f"轨迹 {len(scores_hist)} 点（回落 {drawdown if drawdown is not None else 0:.1f} 分）",
              "盘中轨迹样本不足2个节点，暂无法确认情绪稳定性（采样完成前不触发积极顺势）")
    elif drawdown >= 12.0:
        g6 = ("block", "熔断", f"峰值 {peak_score:.1f} → 当前 {sc_t:.1f}（回落 {drawdown:.1f} 分）",
              "盘中情绪冲高跳水/持续恶化，极易午后炸板吃面")
    elif drawdown >= 8.0:
        g6 = ("warn", "警戒", f"峰值 {peak_score:.1f} → 当前 {sc_t:.1f}（回落 {drawdown:.1f} 分）",
              "盘中情绪出现明显回落，警惕午后分歧扩大")
    else:
        g6 = ("pass", "稳定", f"峰值 {peak_score:.1f} → 当前 {sc_t:.1f}（回落 {drawdown:.1f} 分）",
              "盘中情绪维持稳健，未见大幅跳水")
    gates.append({
        "key": "stability_gate", "name": "6. 盘中稳定性红线", "status": g6[0], "status_label": g6[1],
        "current_text": g6[2], "prev_text": f"昨情绪 {sc_p:.1f} 分" if sc_p is not None else "昨 —",
        "rule_text": rule6, "reason": g6[3],
    })

    block_gates = [g for g in gates if g["status"] == "block"]
    warn_gates = [g for g in gates if g["status"] == "warn"]

    if sc_t is None:
        cycle_stage = "数据不足"
    elif sc_t < 30:
        if delta_sc is not None and delta_sc >= 8 and dt_n is not None and dt_n <= 10:
            cycle_stage = "冰点初现修复"
        else:
            cycle_stage = "冰点期"
    elif block_gates and ((delta_sc is not None and delta_sc <= -5) or (drawdown is not None and drawdown >= 10)):
        cycle_stage = "分歧退潮期"
    elif sc_t >= 78 and zt_n >= 90:
        cycle_stage = "高潮过热期"
    elif sc_t >= 58 and (delta_sc is None or delta_sc >= 2):
        cycle_stage = "发酵主升期"
    elif sc_t >= 45 and delta_sc is not None and delta_sc >= 5:
        cycle_stage = "修复启动期"
    else:
        cycle_stage = "震荡混沌期"

    main_attack = (themes or {}).get("main_attack") or []
    rule_summary = (
        "四档判定口径："
        "① 禁手观望(0%) = 触发任意≥1条红灯熔断 OR 情绪温度<35分 OR 处于分歧退潮期；"
        "② 高度谨慎(≤20%) = 无红灯但黄灯≥2条 OR 情绪35~50分 OR 权重虚涨；"
        "③ 择机轻仓(30%~50%) = 无红灯且黄灯≤1条且情绪50~70分(或高潮期降档控仓)；"
        "④ 积极顺势(50%~70%) = 6闸门全绿(0红0黄)且情绪≥70分且有明确主攻方向。"
    )

    if block_gates or (sc_t is not None and sc_t < 35.0) or cycle_stage == "分歧退潮期":
        level = "no_go"
        title = "禁手观望 · 不建议参与"
        position = "0% (空仓等待)"
        reasons = [g["name"] + "：" + g["reason"] for g in block_gates]
        if sc_t is not None and sc_t < 35.0:
            reasons.append(f"综合情绪温度仅 {sc_t:.1f} 分（<35分阈值）")
        if cycle_stage == "分歧退潮期":
            reasons.append("情绪周期处于分歧退潮期")
        headline = "触发风控红线（" + "；".join(reasons[:2]) + "），当前情绪不稳定或亏钱效应突出，建议管住手、不参与。"
    elif len(warn_gates) >= 2 or (sc_t is not None and sc_t < 50.0) or weight_divergence:
        level = "cautious"
        title = "高度谨慎 · 多看少动"
        position = "≤ 20% (仅观察不追高)"
        cautious_reasons = []
        if warn_gates:
            cautious_reasons.append(f"存在 {len(warn_gates)} 项警戒信号（{'、'.join(g['name'].split('. ')[1] for g in warn_gates[:2])}）")
        if sc_t is not None and sc_t < 50.0:
            cautious_reasons.append(f"情绪温度 {sc_t:.1f} 分偏冷")
        if weight_divergence:
            cautious_reasons.append("出现权重虚涨背离")
        headline = "虽未触及红灯熔断，但" + "、".join(cautious_reasons) + "，赚钱效应不稳，不建议重仓或追涨。"
    elif len(warn_gates) == 0 and not g6_sampling and not score_today.get("low_coverage") and sc_t is not None and sc_t >= 70.0 and cycle_stage != "高潮过热期" and main_attack:
        level = "active"
        title = "积极顺势 · 聚焦主线"
        position = "50% ~ 70% (顺势做强)"
        top_dir = "、".join(x["name"] for x in main_attack[:2])
        headline = f"6 项风控闸门全部绿灯，情绪温度 {sc_t:.1f} 分，量能与接力溢价共振，可围绕主攻方向（{top_dir}）顺势参与核心标的。"
    else:
        level = "selective"
        title = "择机轻仓 · 去弱留强"
        position = "30% ~ 50% (只做主线核心)"
        extra = "；情绪进入高潮过热区，谨防次日分歧勿盲目追高" if cycle_stage == "高潮过热期" else ""
        headline = f"无红灯熔断（黄灯 {len(warn_gates)} 项），情绪温度 {sc_t if sc_t is not None else '—'} 分，盘面存在结构性机会{extra}，只选资金主攻方向低吸或核心跟随。"

    main_net = cf.get("main_yi") if cf.get("available") else None
    small_net = cf.get("small_yi") if cf.get("available") else None
    warnings: List[str] = []
    if weight_divergence:
        warnings.append("指数红盘但多数个股下跌，严防权重股虹吸下的跟风陷阱")
    if main_net is not None and small_net is not None and main_net < -100 and small_net > 50:
        warnings.append(f"全市场主力净流出 {abs(main_net):.0f}亿 而小单净流入 {small_net:.0f}亿，谨防主力派发散户接盘")
    if (lt.get("nuke_count") or 0) >= 3:
        warnings.append(f"昨日涨停股今日出现 {lt['nuke_count']} 只跌超 -7% 核按钮，高位接力务必设止损")
    if cf.get("available") and main_net is not None and main_net < -200:
        warnings.append(f"大盘主力资金大幅净流出 {abs(main_net):.0f} 亿")
    if score_today.get("low_coverage"):
        warnings.append(f"情绪温度仅采集到 {score_today.get('used_dims', 0)}/6 个维度，已禁用积极顺势档位")
    if cycle_stage == "高潮过热期":
        warnings.append("情绪处于高潮区间，后排跟风股次日分化概率加大")

    return {
        "level": level,
        "title": title,
        "position": position,
        "cycle_stage": cycle_stage,
        "headline": headline,
        "rule_summary": rule_summary,
        "block_count": len(block_gates),
        "warn_count": len(warn_gates),
        "pass_count": sum(1 for g in gates if g["status"] == "pass"),
        "peak_score": peak_score,
        "drawdown": drawdown,
        "gates": gates,
        "warnings": warnings,
        "delta_score": delta_sc,
    }


def _build_compare_rows(
    turnover: Dict[str, Any],
    lim_today: Dict[str, Any],
    lim_prev: Dict[str, Any],
    breadth: Dict[str, Any],
    capital_flow: Dict[str, Any],
    score_today: Dict[str, Any],
    score_prev: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """生成前端「今日实时 vs 上一交易日」结构化对比表行"""
    rows: List[Dict[str, Any]] = []

    def _add(cat: str, name: str, t_val: Optional[float], p_val: Optional[float],
             fmt: Callable[[float], str], diff_fmt: Callable[[float], str],
             signal_fn: Callable[[Optional[float], Optional[float]], str],
             invert_tone: bool = False, note: str = "",
             p_fmt: Optional[Callable[[float], str]] = None) -> None:
        t_str = fmt(t_val) if t_val is not None else "—"
        p_str = (p_fmt or fmt)(p_val) if p_val is not None else "—"
        if t_val is not None and p_val is not None:
            d = t_val - p_val
            d_str = diff_fmt(d)
            if abs(d) < 1e-6:
                tone = "flat"
            elif d > 0:
                tone = "down" if invert_tone else "up"
            else:
                tone = "up" if invert_tone else "down"
        else:
            d_str = "—"
            tone = "flat"
        rows.append({
            "category": cat, "name": name, "today": t_str, "prev": p_str,
            "delta": d_str, "tone": tone, "signal": signal_fn(t_val, p_val), "note": note,
        })

    if turnover.get("available"):
        t_cum, p_cum = turnover.get("today_cum_yi"), turnover.get("prev_same_time_yi")
        _add("量能", f"同刻累计成交额 ({turnover.get('latest_time', '--')})", t_cum, p_cum,
             lambda v: f"{v:,.0f}亿", lambda d: f"{d:+,.0f}亿 ({turnover.get('same_time_diff_pct', 0):+.1f}%)" if turnover.get("same_time_diff_pct") is not None else f"{d:+,.0f}亿",
             lambda a, b: turnover.get("volume_label") or "—")
        _add("量能", "全天预计 vs 昨日全天", turnover.get("estimated_full_yi"), turnover.get("prev_full_yi"),
             lambda v: f"{v / 1e4:.2f}万亿", lambda d: f"{d / 1e4:+.2f}万亿 ({turnover.get('est_vs_prev_pct', 0):+.1f}%)" if turnover.get("est_vs_prev_pct") is not None else f"{d / 1e4:+.2f}万亿",
             lambda a, b: ("早盘前5分估算误差较大" if turnover.get("early_estimate") else (f"较5日均 {turnover.get('est_vs_ma5_pct'):+.1f}%" if turnover.get("est_vs_ma5_pct") is not None else "按昨日同刻进度推算")))

    lt, lp = lim_today or {}, lim_prev or {}
    _add("涨停生态", "涨停家数 (含20cm)", lt.get("limit_up"), lp.get("limit_up"),
         lambda v: f"{int(v)}家 (20cm:{lt.get('limit_up_20cm') if lt.get('limit_up_20cm') is not None else '—'})",
         lambda d: f"{int(d):+d}家",
         lambda a, b: "活跃扩张" if (a or 0) >= 60 else ("偏冷" if (a or 0) < 30 else "常态"),
         p_fmt=lambda v: f"{int(v)}家 (20cm:{lp.get('limit_up_20cm') if lp.get('limit_up_20cm') is not None else '—'})")
    _add("涨停生态", "跌停家数", lt.get("limit_down"), lp.get("limit_down"),
         lambda v: f"{int(v)}家", lambda d: f"{int(d):+d}家",
         lambda a, b: "亏钱红线熔断" if (a or 0) >= 15 else ("警戒" if (a or 0) >= 6 else "风险可控"),
         invert_tone=True)
    _add("涨停生态", "炸板家数", lt.get("broken"), lp.get("broken"),
         lambda v: f"{int(v)}家", lambda d: f"{int(d):+d}家",
         lambda a, b: "炸板偏多" if a is not None and b is not None and a - b >= 10 else "常态",
         invert_tone=True)
    _add("涨停生态", "封板率", lt.get("seal_rate"), lp.get("seal_rate"),
         lambda v: f"{v:.1f}%", lambda d: f"{d:+.1f}pp",
         lambda a, b: "封板稳健" if (a or 0) >= 72 else ("熔断偏弱" if (a or 0) < 60 else "分歧警戒"))
    _add("涨停生态", "最高连板高度", lt.get("max_board"), lp.get("max_board"),
         lambda v: f"{int(v)}板", lambda d: f"{int(d):+d}板",
         lambda a, b: "空间打开" if a is not None and b is not None and a > b else ("高度压制" if (a or 0) <= 3 else "空间维持"))
    _add("涨停生态", "连板晋级率", lt.get("promotion_rate"), lp.get("promotion_rate"),
         lambda v: f"{v:.1f}%", lambda d: f"{d:+.1f}pp",
         lambda a, b: "接力顺畅" if (a or 0) >= 22 else ("接力偏难" if (a or 0) < 12 else "常态"))

    _add("隔日溢价", "昨日涨停今日均涨", lt.get("prev_zt_avg_pct"), lp.get("prev_zt_avg_pct"),
         lambda v: f"{v:+.2f}%", lambda d: f"{d:+.2f}pp",
         lambda a, b: "强赚钱效应" if (a or 0) >= 1.5 else ("负溢价警示" if (a or 0) < 0 else "温和溢价"))
    _add("隔日溢价", "昨日涨停红盘率", lt.get("prev_zt_up_ratio"), lp.get("prev_zt_up_ratio"),
         lambda v: f"{v:.1f}%", lambda d: f"{d:+.1f}pp",
         lambda a, b: "多数获利" if (a or 0) >= 60 else ("亏钱偏多" if (a or 0) < 45 else "分化"))
    _add("隔日溢价", "昨日连板今日均涨", lt.get("prev_lianban_avg_pct"), lp.get("prev_lianban_avg_pct"),
         lambda v: f"{v:+.2f}%", lambda d: f"{d:+.2f}pp",
         lambda a, b: "高标接力给力" if (a or 0) >= 1.5 else ("高标核按钮风险" if (a or 0) < -1.5 else "常态"))
    _add("隔日溢价", "昨涨停大面率 (≤-5%)", lt.get("big_loss_rate"), lp.get("big_loss_rate"),
         lambda v: f"{v:.1f}%", lambda d: f"{d:+.1f}pp",
         lambda a, b: "大面频发红线" if (a or 0) >= 25 else ("注意分化" if (a or 0) >= 15 else "安全"),
         invert_tone=True)

    _add("市场宽度", "全A上涨家数占比", breadth.get("up_ratio") if breadth.get("available") else None,
         breadth.get("prev_up_ratio"),
         lambda v: f"{v:.1f}%", lambda d: f"{d:+.1f}pp",
         lambda a, b: "普涨赚钱" if (a or 0) >= 60 else ("普跌冰冷" if (a or 0) < 35 else "结构分化"))
    _add("主力资金", "两市主力资金净流入", capital_flow.get("main_yi") if capital_flow.get("available") else None,
         capital_flow.get("prev_main_yi"),
         lambda v: f"{v:+.1f}亿", lambda d: f"{d:+.1f}亿",
         lambda a, b: "机构大单流入" if (a or 0) > 30 else ("主力大幅流出" if (a or 0) < -150 else "小幅波动"))
    _add("情绪综合", "综合情绪温度分", score_today.get("score"), score_prev.get("score"),
         lambda v: f"{v:.1f}分", lambda d: f"{d:+.1f}分",
         lambda a, b: score_today.get("label") or "—")
    return rows

