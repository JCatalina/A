/**
 * MRDI 动量共振与多周期决策模型工作区
 */
import { escapeHtml } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { getOrInitChart, resizeCharts } from "../../core/charts.js";
import { calcMA, calcMACD } from "../../core/indicators.js";
import { store } from "../../core/store.js";
import { subscribeChannel } from "../../core/realtime.js";
import { mrdiTemplate } from "./template.js";
import {
    calculateMRDI,
    calculateMultiTimeframeDirection,
    generateDecisionCockpit,
} from "./engine.js";

const mrdiGuard = createAbortableGuard();
let currentMrdiScale = "240";
let lastMrdiRenderSig = "";
let mountedEl = null;

function _renderMrdiData(data, symbol, dateStr) {
    if (!data) return;
    const sig = `${symbol}|${dateStr || ""}|${currentMrdiScale}|${data.update_time || ""}|${data.current_price ?? ""}`;
    if (sig === lastMrdiRenderSig) return;
    lastMrdiRenderSig = sig;
    store.currentMrdiData = data;

    const updateEl = document.getElementById("mrdiUpdateTime");
    if (updateEl) updateEl.textContent = data.update_time || new Date().toLocaleString("zh-CN");

    const kData = data.daily_kline_full?.length >= 30
        ? data.daily_kline_full
        : (data.all_kline_data?.["240"] || data.kline_data || []);
    const mrdiResult = calculateMRDI(kData);
    const dirResult = calculateMultiTimeframeDirection(data);
    const cockpit = generateDecisionCockpit(mrdiResult, dirResult);

    const renders = [
        ["cockpit", () => renderMrdiCockpit(cockpit, mrdiResult, dirResult)],
        ["signal", () => renderMrdiSignalCard(mrdiResult)],
        ["scoreGrid", () => renderMrdiScoreGrid(mrdiResult)],
        ["operation", () => renderMrdiOperationCard(dirResult, cockpit)],
        ["direction", () => renderMrdiDirectionCard(dirResult)],
        ["levels", () => renderMrdiLevels(data.clustered_levels, kData)],
        ["confirm", () => renderMrdiConfirmCard(mrdiResult, dirResult)],
        ["maturity", () => renderMrdiMaturityGrid(mrdiResult, dirResult)],
        ["ladder", () => renderMrdiLadder(mrdiResult, dirResult)],
        ["env", () => renderMrdiEnvCard(mrdiResult, kData)],
        ["techChart", () => {
            const chartKData = data.all_kline_data?.[currentMrdiScale] || data.all_kline_data?.["240"] || kData;
            renderMrdiTechChart(chartKData, data.clustered_levels);
        }],
    ];
    for (const [name, fn] of renders) {
        try { fn(); } catch (err) { console.warn("MRDI render failed:", name, err); }
    }

    const stateEl = document.getElementById("mrdiDataState");
    if (stateEl) stateEl.innerHTML = `<i class="fa-solid fa-circle-check" style="color:var(--neon-green)"></i> ${kData.length} 根K线已分析`;
}

export async function loadMrdiAnalysis(symbol = store.currentMrdiSymbol, opts = {}) {
    const dateStr = opts.date !== undefined ? opts.date : store.selectedDate;
    const silent = !!opts.silent;
    if (silent && dateStr) return;

    // 零网络延迟瞬出：若大盘工作区已经拉取了同指数同日期的完整数据，立即复用渲染后再静默同步最新
    const reusableMacro = store.currentMacroData;
    const macroDate = reusableMacro?.is_replay ? (reusableMacro.asof_date || null) : null;
    if (
        !silent
        && reusableMacro
        && (reusableMacro.symbol || store.currentMacroSymbol) === symbol
        && macroDate === (dateStr || null)
        && (reusableMacro.daily_kline_full?.length >= 30 || reusableMacro.all_kline_data?.["240"]?.length >= 30)
    ) {
        _renderMrdiData(reusableMacro, symbol, dateStr);
    }

    const { token: requestId, signal } = mrdiGuard.next();
    try {
        const qs = new URLSearchParams({ symbol, scale: "240" });
        if (dateStr) qs.set("date", dateStr);
        const res = await fetch(`/api/index/analysis?${qs.toString()}`, signal ? { signal } : {});
        const json = await res.json();
        if (!mrdiGuard.isLatest(requestId)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (json.status !== "success" || !json.data) {
            console.warn("MRDI: 未能获取指数数据");
            return;
        }
        _renderMrdiData(json.data, symbol, dateStr);
    } catch (err) {
        if (isAbortError(err)) return;
        console.error("MRDI load error", err);
    }
}

export function renderMrdiCockpit(cockpit, mrdi, _dir) {
    const el = document.getElementById("mrdiCockpit");
    if (!el) return;
    el.className = `mrdi-cockpit tone-${cockpit.tone}`;

    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    setT("mrdiActionLabel", cockpit.action);
    setT("mrdiActionDetail", cockpit.actionDetail);
    setT("mrdiMajorLabel", cockpit.major);
    setT("mrdiMajorDetail", cockpit.majorDetail);
    setT("mrdiRhythmLabel", cockpit.rhythm);
    setT("mrdiRhythmDetail", cockpit.rhythmDetail);
    setT("mrdiNextLabel", cockpit.nextStep);
    const asof = store.currentMrdiData?.asof_date;
    setT("mrdiCockpitAsOf", asof
        ? `数据截至 ${asof}${store.currentMrdiData?.is_replay ? "（历史回放）" : ""}`
        : `数据截至 ${new Date().toLocaleDateString("zh-CN")}`);

    setT("mrdiChangeLabel", mrdi.chg5d != null ? `近5日涨跌 ${mrdi.chg5d > 0 ? "+" : ""}${mrdi.chg5d.toFixed(2)}%，连续${mrdi.consecutiveDown > 0 ? "下跌" + mrdi.consecutiveDown + "日" : "上涨" + mrdi.consecutiveUp + "日"}` : "数据积累中");

    setT("mrdiKeyLevel", mrdi.deviation != null && Number.isFinite(mrdi.deviation)
        ? `MA20 乖离 ${mrdi.deviation > 0 ? "+" : ""}${mrdi.deviation.toFixed(2)}%`
        : "MA20 乖离 数据积累中");
    setT("mrdiKeyLevelDetail", mrdi.deviation == null
        ? "数据不足，暂无法计算乖离"
        : (mrdi.deviation < -3 ? "价格显著低于MA20，接近潜在支撑区"
            : mrdi.deviation > 3 ? "价格显著高于MA20，接近潜在压力区" : "价格位于MA20附近，中性区域"));
}

export function renderMrdiSignalCard(mrdi) {
    const card = document.getElementById("mrdiSummaryCard");
    const badge = document.getElementById("mrdiStabilityBadge");
    const status = document.getElementById("mrdiStatusLabel");
    const guidance = document.getElementById("mrdiGuidance");
    const nextCond = document.getElementById("mrdiNextCondition");
    if (!card) return;

    let tone = "neutral", badgeText = "中性", statusText = "无明确信号";
    let guidanceText = "当前市场处于中性状态，RD和CD均未达到显著水平。";
    let nextText = "继续观察RD和CD的变化，等待G值穿越±0.15阈值。";

    if (mrdi.rd >= 40 && mrdi.g >= 0.15) {
        tone = "bullish"; badgeText = "企稳信号"; statusText = "超跌+正向动量";
        guidanceText = `RD=${mrdi.rd}(${mrdi.rdPct}%分位) 显示显著超跌，G=${mrdi.g.toFixed(2)} 正向初现。RSI=${mrdi.rsi.toFixed(1)}，J=${mrdi.kdjJ.toFixed(1)}。`;
        nextText = "关注G值能否持续维持正向，次日延续确认企稳。";
    } else if (mrdi.cd >= 40 && mrdi.g <= -0.15) {
        tone = "bearish"; badgeText = "回调预警"; statusText = "超买+负向动量";
        guidanceText = `CD=${mrdi.cd}(${mrdi.cdPct}%分位) 显示显著超买，G=${mrdi.g.toFixed(2)} 负向初现。`;
        nextText = "观察是否出现放量阴线或MACD死叉确认回调。";
    } else if (mrdi.rd >= 25) {
        badgeText = "弱超跌"; statusText = "关注反弹";
        guidanceText = `RD=${mrdi.rd} 出现弱超跌信号，但未达显著水平(40+)。G=${mrdi.g.toFixed(2)} 尚在中性区间。`;
        nextText = "等待RD进一步升高或G值穿越+0.15。";
    } else if (mrdi.cd >= 25) {
        badgeText = "偏强"; statusText = "留意风险";
        guidanceText = `CD=${mrdi.cd} 有一定回撤压力积累。G=${mrdi.g.toFixed(2)}。`;
        nextText = "观察CD是否继续走高，以及G值是否转负。";
    }

    card.className = `mrdi-summary-card tone-${tone}`;
    if (badge) { badge.textContent = badgeText; badge.className = `mrdi-badge ${tone}`; }
    if (status) status.textContent = statusText;
    if (guidance) guidance.textContent = guidanceText;
    if (nextCond) nextCond.textContent = nextText;
}

export function renderMrdiScoreGrid(mrdi) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    setT("mrdiRdScore", mrdi.rd);
    setT("mrdiRdChip", mrdi.rdChip);
    setT("mrdiRdPct", `近250日位置 ${mrdi.rdPct}%`);
    setT("mrdiCdScore", mrdi.cd);
    setT("mrdiCdChip", mrdi.cdChip);
    setT("mrdiCdPct", `近250日位置 ${mrdi.cdPct}%`);
    setT("mrdiGScore", mrdi.g.toFixed(2));
    setT("mrdiGState", mrdi.gState);

    const rdEl = document.getElementById("mrdiRdScore");
    if (rdEl) rdEl.style.color = mrdi.rd >= 40 ? "var(--neon-green)" : mrdi.rd >= 25 ? "#0d9488" : "var(--color-text-main)";
    const cdEl = document.getElementById("mrdiCdScore");
    if (cdEl) cdEl.style.color = mrdi.cd >= 40 ? "var(--neon-red)" : mrdi.cd >= 25 ? "#b91c1c" : "var(--color-text-main)";
}

export function renderMrdiOperationCard(dir, cockpit) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    const card = document.getElementById("mrdiOperationCard");
    if (card) card.className = `mrdi-operation-card tone-${cockpit.tone}`;

    setT("mrdiOpLabel", dir.permission);
    setT("mrdiOpSummary", dir.permissionDetail);
    setT("mrdiOpHorizon", dir.horizon);
    setT("mrdiOpWeekly", dir.weeklyPermission);
    setT("mrdiOpNext", cockpit.nextStep);

    const risk = document.getElementById("mrdiOpRisk");
    if (risk) {
        risk.textContent = dir.riskLevel;
        risk.className = `mrdi-operation-risk ${dir.riskLevel === "较高" ? "bearish" : dir.riskLevel === "较低" ? "bullish" : "waiting"}`;
    }

    const reasons = document.getElementById("mrdiOpReasons");
    if (reasons) {
        reasons.innerHTML = `
            <li>月线级别上限: ${escapeHtml(dir.monthly)} (方向分 ${dir.monthlyScore.toFixed(2)}) → ${escapeHtml(dir.positionCap)}</li>
            <li>周线操作许可: ${escapeHtml(dir.weekly)} (方向分 ${dir.weeklyScore.toFixed(2)}) → ${escapeHtml(dir.weeklyPermission)}</li>
            <li>日线当前阶段: ${escapeHtml(dir.daily.label)} (方向分 ${dir.daily.score.toFixed(2)})</li>
            <li>盘中节奏: ${escapeHtml(dir.rhythm)}</li>
        `;
    }
}

export function renderMrdiDirectionCard(dir) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    setT("mrdiDirLabel", dir.daily.label === "数据不足" ? "等待数据" : `日线 ${dir.daily.label}`);
    setT("mrdiDirWeekly", dir.weekly);
    setT("mrdiDirWeeklyDetail", dir.weeklyDetail || (dir.weekly.includes("偏多") ? "周线趋势偏上，支持操作" : dir.weekly.includes("偏空") ? "周线趋势偏下，需谨慎" : "周线方向中性"));
    setT("mrdiDirMonthly", dir.monthly);
    setT("mrdiDirMonthlyDetail", dir.monthlyDetail || "月线提供大级别背景参考");
    setT("mrdiDirDaily", dir.daily.label);
    setT("mrdiDirDailyDetail", dir.daily.detail);
    setT("mrdiDirPhase", dir.daily.detail);

    const conf = document.getElementById("mrdiDirConf");
    if (conf) {
        conf.textContent = dir.daily.score > 0.3 ? "偏多" : dir.daily.score < -0.3 ? "偏空" : "中性";
        conf.className = `mrdi-direction-confidence ${dir.daily.score > 0.3 ? "bullish" : dir.daily.score < -0.3 ? "bearish" : "waiting"}`;
    }
}

export function renderMrdiLevels(levels, kData) {
    if (!levels) return;
    const price = kData?.length > 0 ? Number(kData[kData.length - 1].close) : 0;
    const priceOk = Number.isFinite(price) && price > 0;
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    setT("mrdiLevelsPrice", priceOk ? price.toFixed(2) : "--");
    setT("mrdiLevelsPriceTime", "最近收盘");
    setT("mrdiLevelsStatus", levels.supports || levels.resistances ? "已计算" : "数据不足");

    const resList = document.getElementById("mrdiResistanceList");
    if (resList) {
        resList.innerHTML = levels.resistances?.length > 0
            ? levels.resistances.slice(0, 3).map(r => `
                <div class="mrdi-level-item">
                    <span class="level-price">${r.center_price.toFixed(2)}</span>
                    <span class="level-meta">距离 ${priceOk ? ((r.center_price - price) / price * 100).toFixed(1) : "--"}%</span>
                    <span class="level-strength ${r.stars >= 4 ? "core" : "strong"}">${r.stars >= 4 ? "核心区" : "强区"} ⭐${r.stars}</span>
                </div>
            `).join("")
            : `<div class="mrdi-level-item"><span class="level-meta">暂无有效压力带</span></div>`;
    }

    const supList = document.getElementById("mrdiSupportList");
    if (supList) {
        supList.innerHTML = levels.supports?.length > 0
            ? levels.supports.slice(0, 3).map(s => `
                <div class="mrdi-level-item">
                    <span class="level-price">${s.center_price.toFixed(2)}</span>
                    <span class="level-meta">距离 ${priceOk ? ((s.center_price - price) / price * 100).toFixed(1) : "--"}%</span>
                    <span class="level-strength ${s.stars >= 4 ? "core" : "strong"}">${s.stars >= 4 ? "核心区" : "强区"} ⭐${s.stars}</span>
                </div>
            `).join("")
            : `<div class="mrdi-level-item"><span class="level-meta">暂无有效支撑带</span></div>`;
    }

    const nearestR = levels.resistances?.[0];
    const nearestS = levels.supports?.[0];
    const summary = [];
    if (nearestR) summary.push(`上方最近压力 ${nearestR.center_price.toFixed(2)}(⭐${nearestR.stars})`);
    if (nearestS) summary.push(`下方最近支撑 ${nearestS.center_price.toFixed(2)}(⭐${nearestS.stars})`);
    setT("mrdiLevelsSummary", summary.join("；") || "暂无足够数据生成关键价位。");
}

export function renderMrdiConfirmCard(mrdi, dir) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    let label = "尚无明确方向";
    let badge = "观察中";
    let detail = "各周期信号未形成一致方向。";
    let guidance = "继续等待30分钟和60分钟信号向日线扩展。";
    let tone = "neutral";

    if (mrdi.g >= 0.15 && dir.daily.score > 0.2) {
        label = "短线偏多确认中";
        badge = "30min→日线";
        detail = `G=${mrdi.g.toFixed(2)} 正向初现，日线趋势分${dir.daily.score.toFixed(2)} 偏上。`;
        guidance = "关注日线收盘能否站上MA5/MA20。";
        tone = "bullish";
    } else if (mrdi.g <= -0.15 && dir.daily.score < -0.2) {
        label = "短线偏空信号";
        badge = "30min→日线";
        detail = `G=${mrdi.g.toFixed(2)} 负向初现，日线趋势分${dir.daily.score.toFixed(2)} 偏下。`;
        guidance = "关注日线收盘是否跌破MA20。";
        tone = "bearish";
    }

    const card = document.getElementById("mrdiConfirmCard");
    if (card) card.className = `mrdi-confirm-card tone-${tone}`;

    setT("mrdiConfirmLabel", label);
    setT("mrdiConfirmGuidance", guidance);
    setT("mrdiConfirmDetail", detail);
    setT("mrdiConfirmNext", dir.daily.score > 0 ? "日线站上MA20确认" : "等待G值方向明确");

    const badgeEl = document.getElementById("mrdiConfirmBadge");
    if (badgeEl) {
        badgeEl.textContent = badge;
        badgeEl.className = `mrdi-confirm-badge ${tone === "neutral" ? "waiting" : tone}`;
    }
}

export function renderMrdiMaturityGrid(mrdi, dir) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    const rbScore = Math.min(100, Math.round(mrdi.rd * 1.2 + (mrdi.g > 0 ? mrdi.g * 50 : 0)));
    const pbScore = Math.min(100, Math.round(mrdi.cd * 1.2 + (mrdi.g < 0 ? Math.abs(mrdi.g) * 50 : 0)));
    const triggerScore = (dir.daily.score * 30 + mrdi.g * 20).toFixed(1);

    setT("mrdiReboundScore", rbScore);
    setT("mrdiPullbackScore", pbScore);
    setT("mrdiTriggerScore", triggerScore > 0 ? `+${triggerScore}` : triggerScore);
}

export function renderMrdiLadder(mrdi, dir) {
    const grid = document.getElementById("mrdiLadderGrid");
    if (!grid) return;

    const s30 = dir.h30 ? Number(dir.h30.score) : mrdi.g;
    const s60 = dir.h60 ? Number(dir.h60.score) : mrdi.g;
    const steps = [
        { name: "30分钟", icon: "fa-clock", confirmed: Math.abs(s30) >= 0.1, status: dir.h30 ? dir.h30.label : (mrdi.g > 0 ? "偏改善" : mrdi.g < 0 ? "偏转弱" : "中性") },
        { name: "60分钟", icon: "fa-hourglass-half", confirmed: Math.abs(s60) >= 0.1, status: dir.h60 ? dir.h60.label : (Math.abs(mrdi.g) >= 0.1 ? (mrdi.g > 0 ? "确认改善" : "确认转弱") : "未触发") },
        { name: "日线", icon: "fa-calendar-day", confirmed: Math.abs(dir.daily.score) > 0.3, status: dir.daily.label },
    ];

    grid.innerHTML = steps.map(s => `
        <div class="mrdi-ladder-step ${s.confirmed ? "confirmed" : ""}">
            <div class="step-icon"><i class="fa-solid ${s.icon}"></i></div>
            <span class="step-name">${s.name}</span>
            <span class="step-status">${escapeHtml(s.status)}</span>
        </div>
    `).join("");

    const summary = document.getElementById("mrdiLadderSummary");
    const confirmedCount = steps.filter(s => s.confirmed).length;
    if (summary) summary.textContent = confirmedCount === 3 ? "三个时间层级均已确认方向" : confirmedCount > 0 ? `${confirmedCount}/3 个时间层级已确认` : "各周期尚无明确确认";
}

export function renderMrdiEnvCard(_mrdi, kData) {
    const setT = (id, text) => { const e = document.getElementById(id); if (e) e.textContent = text; };
    const n = kData.length;
    if (n < 5) return;

    let iceDays = 0;
    for (let i = n - 1; i >= Math.max(0, n - 5); i--) {
        const chg = i > 0 ? (kData[i].close - kData[i - 1].close) / kData[i - 1].close * 100 : 0;
        if (chg < -1.5) iceDays++;
    }

    if (iceDays >= 3) {
        setT("mrdiEnvScore", "冰点环境");
        setT("mrdiEnvStatus", `近5日有${iceDays}日急跌`);
        setT("mrdiEnvDetail", `近5个交易日中有${iceDays}日跌幅超过1.5%，市场情绪极度悲观，关注企稳信号。`);
    } else if (iceDays >= 1) {
        setT("mrdiEnvScore", "偏冷");
        setT("mrdiEnvStatus", `近5日有${iceDays}日急跌`);
        setT("mrdiEnvDetail", `近5个交易日出现${iceDays}日急跌，市场情绪偏弱但未达冰点标准(≥3日)。`);
    } else {
        setT("mrdiEnvScore", "正常");
        setT("mrdiEnvStatus", "无冰点信号");
        setT("mrdiEnvDetail", "近期市场波动在正常范围内，未触发冰点环境判断。");
    }
}

export function renderMrdiTechChart(kData, levels) {
    const chart = getOrInitChart("mrdiTechChart");
    if (!chart || !kData || kData.length === 0) return;

    const dates = kData.map(k => k.date);
    const kValues = kData.map(k => [k.open, k.close, k.low, k.high]);
    const closes = kData.map(k => k.close);
    const volumes = kData.map(k => k.volume || 0);

    // 优先使用后端已基于完整序列计算的均线与 MACD，避免截断 90 根前端重算导致左半段 MA60 缺失或 MACD 漂移
    const hasBackendMa = kData.some(k => k.ma20 != null || k.ma60 != null);
    const hasBackendMacd = kData.some(k => k.macd_dif != null);
    const ma5 = hasBackendMa ? kData.map(k => k.ma5 ?? null) : calcMA(closes, 5);
    const ma20 = hasBackendMa ? kData.map(k => k.ma20 ?? null) : calcMA(closes, 20);
    const ma60 = hasBackendMa ? kData.map(k => k.ma60 ?? null) : calcMA(closes, 60);
    const macdFallback = hasBackendMacd ? null : calcMACD(closes);
    const dif = hasBackendMacd ? kData.map(k => k.macd_dif ?? null) : macdFallback.dif;
    const dea = hasBackendMacd ? kData.map(k => k.macd_dea ?? null) : macdFallback.dea;
    const hist = hasBackendMacd ? kData.map(k => k.macd_hist ?? null) : macdFallback.hist;

    const markLines = [];
    if (levels?.supports) {
        levels.supports.slice(0, 2).forEach(s => {
            markLines.push({
                yAxis: s.center_price,
                lineStyle: { color: "#059669", type: "dashed", width: 1.5 },
                label: { show: true, formatter: `S ${s.center_price.toFixed(0)}`, position: "insideEndBottom", color: "#059669", fontSize: 10 },
            });
        });
    }
    if (levels?.resistances) {
        levels.resistances.slice(0, 2).forEach(r => {
            markLines.push({
                yAxis: r.center_price,
                lineStyle: { color: "#dc2626", type: "dashed", width: 1.5 },
                label: { show: true, formatter: `R ${r.center_price.toFixed(0)}`, position: "insideEndTop", color: "#dc2626", fontSize: 10 },
            });
        });
    }

    chart.setOption({
        animation: false,
        backgroundColor: "#ffffff",
        tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
        grid: [
            { left: "6%", right: "3%", top: "5%", height: "45%" },
            { left: "6%", right: "3%", top: "56%", height: "14%" },
            { left: "6%", right: "3%", top: "74%", height: "20%" },
        ],
        xAxis: [
            { type: "category", data: dates, gridIndex: 0, axisLine: { lineStyle: { color: "#e2e8f0" } }, axisLabel: { color: "#64748b", fontSize: 10 }, boundaryGap: true },
            { type: "category", data: dates, gridIndex: 1, show: false, boundaryGap: true },
            { type: "category", data: dates, gridIndex: 2, axisLine: { lineStyle: { color: "#e2e8f0" } }, axisLabel: { color: "#64748b", fontSize: 10 }, boundaryGap: true },
        ],
        yAxis: [
            { scale: true, gridIndex: 0, splitLine: { lineStyle: { color: "#f1f5f9" } }, axisLabel: { color: "#64748b", fontSize: 10 } },
            { scale: true, gridIndex: 1, splitLine: { show: false }, axisLabel: { show: false } },
            { scale: true, gridIndex: 2, splitLine: { lineStyle: { color: "#f1f5f9" } }, axisLabel: { color: "#64748b", fontSize: 10 } },
        ],
        dataZoom: [{ type: "inside", xAxisIndex: [0, 1, 2], start: Math.max(0, 100 - 3600 / dates.length), end: 100 }],
        series: [
            {
                name: "K线", type: "candlestick", data: kValues, xAxisIndex: 0, yAxisIndex: 0,
                itemStyle: { color: "#e11d48", color0: "#059669", borderColor: "#e11d48", borderColor0: "#059669" },
                markLine: markLines.length > 0 ? { symbol: ["none", "none"], data: markLines } : undefined,
            },
            { name: "MA5", type: "line", data: ma5, xAxisIndex: 0, yAxisIndex: 0, smooth: true, showSymbol: false, lineStyle: { color: "#2563eb", width: 1.2 } },
            { name: "MA20", type: "line", data: ma20, xAxisIndex: 0, yAxisIndex: 0, smooth: true, showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
            { name: "MA60", type: "line", data: ma60, xAxisIndex: 0, yAxisIndex: 0, smooth: true, showSymbol: false, lineStyle: { color: "#7c3aed", width: 1.2 } },
            {
                name: "成交量", type: "bar", data: volumes.map((v, i) => ({
                    value: v,
                    itemStyle: { color: kValues[i] && kValues[i][1] >= kValues[i][0] ? "rgba(225,29,72,0.5)" : "rgba(5,150,105,0.5)" },
                })),
                xAxisIndex: 1, yAxisIndex: 1,
            },
            {
                name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
                data: hist.map(v => ({ value: v, itemStyle: { color: v >= 0 ? "#e11d48" : "#059669" } })),
            },
            { name: "DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: dif, showSymbol: false, lineStyle: { color: "#0284c7", width: 1.2 } },
            { name: "DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: dea, showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
        ],
    }, true);
    setTimeout(() => chart.resize(), 40);
}

function bindMrdiEvents() {
    document.querySelectorAll(".mrdi-index-tabs .mrdi-idx-tab").forEach(btn => {
        btn.addEventListener("click", (e) => {
            document.querySelectorAll(".mrdi-index-tabs .mrdi-idx-tab").forEach(b => b.classList.remove("active"));
            const t = e.target.closest(".mrdi-idx-tab");
            if (t) {
                t.classList.add("active");
                store.currentMrdiSymbol = t.dataset.mrdiIdx || "sh000001";
                loadMrdiAnalysis(store.currentMrdiSymbol);
            }
        });
    });

    document.querySelectorAll(".mrdi-tech-period-btns .mrdi-tech-btn").forEach(btn => {
        btn.addEventListener("click", async (e) => {
            document.querySelectorAll(".mrdi-tech-period-btns .mrdi-tech-btn").forEach(b => b.classList.remove("active"));
            const t = e.target.closest(".mrdi-tech-btn");
            if (!t) return;
            t.classList.add("active");
            currentMrdiScale = t.dataset.mrdiScale || "240";

            if (store.currentMrdiData?.all_kline_data?.[currentMrdiScale]?.length > 0) {
                renderMrdiTechChart(store.currentMrdiData.all_kline_data[currentMrdiScale], store.currentMrdiData.clustered_levels);
            } else {
                const { token: requestId, signal } = mrdiGuard.next();
                const dateStr = store.selectedDate;
                try {
                    const qs = new URLSearchParams({ symbol: store.currentMrdiSymbol, scale: currentMrdiScale });
                    if (dateStr) qs.set("date", dateStr);
                    const res = await fetch(`/api/index/analysis?${qs.toString()}`, signal ? { signal } : {});
                    const json = await res.json();
                    if (!mrdiGuard.isLatest(requestId)) return;
                    if ((store.selectedDate || null) !== (dateStr || null)) return;
                    if (json.data) {
                        store.currentMrdiData = json.data;
                        const kData = json.data.all_kline_data?.[currentMrdiScale] || json.data.kline_data;
                        renderMrdiTechChart(kData, json.data.clustered_levels);
                    }
                } catch (err) {
                    if (isAbortError(err)) return;
                    console.error("MRDI scale change error", err);
                }
            }
        });
    });

    document.querySelectorAll(".mrdi-view-tabs .mrdi-vtab").forEach(btn => {
        btn.addEventListener("click", (e) => {
            document.querySelectorAll(".mrdi-view-tabs .mrdi-vtab").forEach(b => {
                b.classList.remove("active");
                b.setAttribute("aria-selected", "false");
            });
            const t = e.target.closest(".mrdi-vtab");
            if (t) {
                t.classList.add("active");
                t.setAttribute("aria-selected", "true");
            }
        });
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = mrdiTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    getOrInitChart("mrdiTechChart");
    bindMrdiEvents();
    subscribeChannel("macro:*", (ev) => {
        if (store.activeTab !== "mrdi" || store.selectedDate) return;
        const ch = String(ev?.channel || "");
        if (ch === `macro:${store.currentMrdiSymbol}` || ch === "macro") {
            loadMrdiAnalysis(store.currentMrdiSymbol, { silent: true });
        }
    });
    return mountedEl;
}

export function onEnter(opts = {}) {
    getOrInitChart("mrdiTechChart");
    loadMrdiAnalysis(store.currentMrdiSymbol, { date: opts?.date });
    setTimeout(() => resizeCharts(["mrdiTechChart"]), 80);
}

export function onDateChange(date) {
    loadMrdiAnalysis(store.currentMrdiSymbol, { date });
}

export function onLeave() {
    mrdiGuard.abort();
}

