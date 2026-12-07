/**
 * MRDI 核心计算引擎：RD(反弹需求) / CD(回调压力) / G(拐点触发) 与多周期方向决策
 */
import { calcMA, calcRSI, calcKDJ, calcMACD, calcATR } from "../../core/indicators.js";

export function scoreMrdiRdCd(f) {
    let rd = 0;
    if (f.rsi < 20) rd += 25;
    else if (f.rsi < 30) rd += 18;
    else if (f.rsi < 40) rd += 8;

    if (f.j < 0) rd += 20;
    else if (f.j < 10) rd += 14;
    else if (f.j < 20) rd += 7;

    if (f.deviation < -5) rd += 22;
    else if (f.deviation < -3) rd += 14;
    else if (f.deviation < -1.5) rd += 6;

    if (f.hist < 0 && f.prevHist < 0 && f.hist > f.prevHist) rd += 10;

    if (f.consecutiveDown >= 5) rd += 15;
    else if (f.consecutiveDown >= 3) rd += 8;

    if (f.volRatio < 0.6 && f.deviation < -2) rd += 10;

    if (f.chg5d < -8) rd += 12;
    else if (f.chg5d < -5) rd += 6;

    let cd = 0;
    if (f.rsi > 80) cd += 25;
    else if (f.rsi > 70) cd += 18;
    else if (f.rsi > 60) cd += 8;

    if (f.j > 100) cd += 20;
    else if (f.j > 90) cd += 14;
    else if (f.j > 80) cd += 7;

    if (f.deviation > 5) cd += 22;
    else if (f.deviation > 3) cd += 14;
    else if (f.deviation > 1.5) cd += 6;

    if (f.hist > 0 && f.prevHist > 0 && f.hist < f.prevHist) cd += 10;

    if (f.consecutiveUp >= 5) cd += 15;
    else if (f.consecutiveUp >= 3) cd += 8;

    if (f.volRatio > 1.8 && f.deviation > 2) cd += 10;

    if (f.chg5d > 8) cd += 12;
    else if (f.chg5d > 5) cd += 6;

    return { rd: Math.min(100, Math.max(0, rd)), cd: Math.min(100, Math.max(0, cd)) };
}

export function calculateMRDI(kData) {
    if (!kData || kData.length < 30) {
        return { rd: 0, cd: 0, g: 0, rdPct: 0, cdPct: 0, rdChip: "数据不足", cdChip: "数据不足", gState: "数据不足" };
    }

    const closes = kData.map(k => k.close);
    const highs = kData.map(k => k.high);
    const lows = kData.map(k => k.low);
    const volumes = kData.map(k => k.volume || 0);
    const n = closes.length;

    const rsi14 = calcRSI(closes, 14);
    const { k: kdjK, d: kdjD, j: kdjJ } = calcKDJ(highs, lows, closes);
    const { dif, dea, hist } = calcMACD(closes);
    const ma20 = calcMA(closes, 20);
    const atr14 = calcATR(highs, lows, closes, 14);

    const consDown = new Array(n).fill(0);
    const consUp = new Array(n).fill(0);
    for (let i = 1; i < n; i++) {
        consDown[i] = closes[i] < closes[i - 1] ? consDown[i - 1] + 1 : 0;
        consUp[i] = closes[i] > closes[i - 1] ? consUp[i - 1] + 1 : 0;
    }

    const featuresAt = (i) => {
        const c = closes[i];
        const m20 = ma20[i] || c;
        const vol5 = volumes.slice(Math.max(0, i - 4), i + 1);
        const vol20 = volumes.slice(Math.max(0, i - 19), i + 1);
        const avg5 = vol5.reduce((a, b) => a + b, 0) / (vol5.length || 1);
        const avg20 = vol20.reduce((a, b) => a + b, 0) / (vol20.length || 1);
        // 成交量全为 0(缺量源/停牌)时回退中性 1.0，避免 0 < 0.6 误加缩量超跌分
        const volRatio = avg20 > 0 ? avg5 / avg20 : 1.0;
        return {
            rsi: rsi14[i] ?? 50,
            j: kdjJ[i] ?? 50,
            deviation: m20 !== 0 ? (c - m20) / m20 * 100 : 0,
            hist: hist[i] ?? 0,
            prevHist: hist[i - 1] ?? 0,
            consecutiveDown: consDown[i],
            consecutiveUp: consUp[i],
            volRatio,
            chg5d: i >= 5 && closes[i - 5] > 0 ? (c - closes[i - 5]) / closes[i - 5] * 100 : 0,
        };
    };

    const f = featuresAt(n - 1);
    const { rd, cd } = scoreMrdiRdCd(f);
    const { rsi: latestRSI, j: latestJ, deviation, consecutiveDown, consecutiveUp, volRatio, chg5d } = f;

    const latestDIF = dif[n - 1] || 0;
    const latestDEA = dea[n - 1] || 0;
    const prevDIF = dif[n - 2] || 0;
    const prevDEA = dea[n - 2] || 0;
    const latestK = kdjK[n - 1] || 50;
    const latestD = kdjD[n - 1] || 50;
    const prevK = kdjK[n - 2] || 50;
    const prevD = kdjD[n - 2] || 50;
    const latestATR = atr14[n - 1] || closes[n - 1] * 0.01;

    let g = 0;
    if (prevDIF <= prevDEA && latestDIF > latestDEA) g += 0.3;
    else if (prevDIF >= prevDEA && latestDIF < latestDEA) g -= 0.3;
    else {
        const macdMomentum = (latestDIF - latestDEA) - (prevDIF - prevDEA);
        g += Math.max(-0.3, Math.min(0.3, 4 * macdMomentum / latestATR));
    }

    if (prevK <= prevD && latestK > latestD) g += 0.2;
    else if (prevK >= prevD && latestK < latestD) g -= 0.2;

    const priceMom = n >= 3 ? (closes[n - 1] - closes[n - 3]) / closes[n - 3] * 10 : 0;
    g += Math.max(-0.3, Math.min(0.3, priceMom));

    g = Math.round(Math.max(-1, Math.min(1, g)) * 100) / 100;

    const histStart = Math.max(30, n - 250);
    const rdHistory = [];
    const cdHistory = [];
    for (let i = histStart; i < n; i++) {
        const s = scoreMrdiRdCd(featuresAt(i));
        rdHistory.push(s.rd);
        cdHistory.push(s.cd);
    }

    // 使用严格小于 (<) 计算历史分位：当 rd/cd = 0 时为 0.0%，避免被大量历史 0 值虚抬至 70%
    const rdPct = rdHistory.length > 0 ? (rdHistory.filter(v => v < rd).length / rdHistory.length * 100).toFixed(1) : "0.0";
    const cdPct = cdHistory.length > 0 ? (cdHistory.filter(v => v < cd).length / cdHistory.length * 100).toFixed(1) : "0.0";

    let rdChip = "中性";
    if (rd >= 60) rdChip = "极端超跌";
    else if (rd >= 40) rdChip = "显著超跌";
    else if (rd >= 25) rdChip = "偏弱修复";
    else if (rd >= 10) rdChip = "弱超跌";

    let cdChip = "中性";
    if (cd >= 60) cdChip = "极端超买";
    else if (cd >= 40) cdChip = "显著超买";
    else if (cd >= 25) cdChip = "偏强回撤";
    else if (cd >= 10) cdChip = "弱超买";

    let gState = "中性区间";
    if (g >= 0.15) gState = "正向初现 ↑";
    else if (g <= -0.15) gState = "负向初现 ↓";
    else if (g > 0.05) gState = "偏正缓冲";
    else if (g < -0.05) gState = "偏负缓冲";

    return { rd, cd, g, rdPct, cdPct, rdChip, cdChip, gState, rsi: latestRSI, kdjJ: latestJ, deviation, consecutiveDown, consecutiveUp, chg5d, volRatio };
}

export function analyzeTrend(kData, _label) {
    if (!kData || kData.length < 10) return { label: "数据不足", score: 0, detail: "K线数据不足" };

    const closes = kData.map(k => k.close);
    const n = closes.length;
    const ma5 = calcMA(closes, 5);
    const ma20 = calcMA(closes, 20);
    const latest = closes[n - 1];
    const latestMA5 = ma5[ma5.length - 1] || latest;
    const latestMA20 = ma20[ma20.length - 1] || latest;

    let score = 0;
    if (latest > latestMA5) score += 0.2;
    else score -= 0.2;
    if (latest > latestMA20) score += 0.3;
    else score -= 0.3;
    if (latestMA5 > latestMA20) score += 0.2;
    else score -= 0.2;

    const recentChg = (closes[n - 1] - closes[Math.max(0, n - 6)]) / closes[Math.max(0, n - 6)] * 100;
    if (recentChg > 3) score += 0.2;
    else if (recentChg < -3) score -= 0.2;

    let trendLabel = "中性震荡";
    let detail = "均线交织，方向不明";
    if (score > 0.5) { trendLabel = "偏多"; detail = "价格在均线上方，短期趋势向上"; }
    else if (score > 0.2) { trendLabel = "弱偏多"; detail = "短期略偏强，但未形成明确趋势"; }
    else if (score < -0.5) { trendLabel = "偏空"; detail = "价格在均线下方，短期趋势向下"; }
    else if (score < -0.2) { trendLabel = "弱偏空"; detail = "短期略偏弱"; }

    return { label: trendLabel, score, detail };
}

export function calculateMultiTimeframeDirection(data) {
    const kData = data.daily_kline_full?.length >= 30
        ? data.daily_kline_full
        : (data.all_kline_data?.["240"] || data.kline_data || []);
    const tf = data.timeframes || {};

    // 日线优先复用后端统一口径 timeframes.daily，缺失时回退本地 analyzeTrend
    const dailyTrend = (tf.daily && tf.daily.label && Number.isFinite(Number(tf.daily.score)))
        ? { label: tf.daily.label, score: Number(tf.daily.score), detail: tf.daily.detail || "" }
        : analyzeTrend(kData, "日线");
    const weeklyTrend = tf.weekly?.label || "数据不足";
    const monthlyTrend = tf.monthly?.label || "数据不足";
    const weeklyScore = Number(tf.weekly?.score ?? 0);
    const monthlyScore = Number(tf.monthly?.score ?? 0);
    const h60 = tf["60m"] || null;
    const h30 = tf["30m"] || null;

    const isBear = (l) => l === "偏空" || l === "弱偏空";
    const isBull = (l) => l === "偏多" || l === "弱偏多";

    let positionCap = "正常";
    if (monthlyTrend === "偏空") positionCap = "轻仓";
    else if (monthlyTrend === "弱偏空") positionCap = "半仓";

    let permission = "观望";
    let permissionDetail = "大方向不明，先观望";
    let riskLevel = "中等";

    if (isBear(weeklyTrend)) {
        permission = "暂停观望";
        permissionDetail = `周线${weeklyTrend}(方向分 ${weeklyScore.toFixed(2)})，大级别不许可做多，反弹仅视作修复`;
        riskLevel = "较高";
    } else if (dailyTrend.score < -0.3) {
        permission = "暂停观望";
        permissionDetail = `日线${dailyTrend.label}，等待日线企稳`;
        riskLevel = "较高";
    } else if (dailyTrend.score > 0.6 && weeklyTrend === "偏多") {
        permission = positionCap === "正常" ? "允许正常操作" : "允许半仓操作";
        permissionDetail = `日线与周线共振偏强${positionCap !== "正常" ? `，但月线${monthlyTrend}限制级别上限为${positionCap}` : ""}`;
        riskLevel = "较低";
    } else if (dailyTrend.score > 0.3 && !isBear(weeklyTrend)) {
        permission = "允许轻仓试探";
        permissionDetail = `日线偏强且周线${weeklyTrend}未转空，可轻仓`;
        riskLevel = "适中";
    }
    if (positionCap === "轻仓" && (permission === "允许正常操作" || permission === "允许半仓操作" || permission === "允许轻仓试探")) {
        permission = "允许轻仓试探";
        permissionDetail += `；月线${monthlyTrend}，级别上限压至轻仓`;
    }

    const intradayLabel = (p) => p ? `${p.label}(${Number(p.score).toFixed(2)})` : "数据不足";
    let rhythm = "盘中节奏待判断";
    let rhythmDetail = "30/60分钟数据不足。";
    if (h60 && h30) {
        const s60 = Number(h60.score), s30 = Number(h30.score);
        if (s60 > 0.1 && s30 > 0.1) rhythm = "分时共振偏强";
        else if (s60 < -0.1 && s30 < -0.1) rhythm = "分时共振偏弱";
        else if (s60 > 0.1 && s30 <= 0.1) rhythm = "60分偏强，30分回调中";
        else if (s60 <= -0.1 && s30 > 0.1) rhythm = "60分偏弱，30分反弹中";
        else rhythm = "分时震荡";
        rhythmDetail = `60分钟 ${intradayLabel(h60)}，30分钟 ${intradayLabel(h30)}。60分钟决定延续，30分钟只用于找入场时点。`;
    }

    return {
        daily: dailyTrend,
        weekly: weeklyTrend,
        weeklyScore,
        weeklyDetail: tf.weekly?.detail || "",
        monthly: monthlyTrend,
        monthlyScore,
        monthlyDetail: tf.monthly?.detail || "",
        positionCap,
        h60, h30,
        rhythm, rhythmDetail,
        permission,
        permissionDetail,
        riskLevel,
        horizon: dailyTrend.score > 0.3 ? "短线波段 1-5日" : "观察等待",
        weeklyPermission: isBull(weeklyTrend) ? "允许" : isBear(weeklyTrend) ? "暂停" : "有限观察",
    };
}

export function generateDecisionCockpit(mrdi, dir) {
    let action = "观望等待";
    let actionDetail = "尚无明确的方向信号。";
    let tone = "neutral";

    if (mrdi.rd >= 40 && mrdi.g >= 0.15) {
        action = "留意反弹机会";
        actionDetail = `RD=${mrdi.rd} 显示显著超跌条件，G=${mrdi.g} 显示正向动量初现。需结合周线许可确认。`;
        tone = "bullish";
    } else if (mrdi.cd >= 40 && mrdi.g <= -0.15) {
        action = "注意回调风险";
        actionDetail = `CD=${mrdi.cd} 显示显著超买条件，G=${mrdi.g} 显示负向动量初现。建议控制仓位。`;
        tone = "bearish";
    } else if (mrdi.rd >= 25) {
        action = "弱超跌观察";
        actionDetail = "出现一定超跌信号，但未达到显著水平，继续观察。";
    } else if (mrdi.cd >= 25) {
        action = "偏强但有回撤风险";
        actionDetail = "短期偏强但超买压力在积累，注意节奏。";
    }

    if (dir.permission === "暂停观望") {
        const weeklyBear = dir.weekly === "偏空" || dir.weekly === "弱偏空";
        action = weeklyBear ? "周线不许可，防守观望" : "大方向不明，先观望";
        actionDetail = dir.permissionDetail;
        tone = weeklyBear ? "bearish" : "waiting";
    }

    const major = `周线 ${dir.weekly} / 月线 ${dir.monthly}`;
    const majorDetail = dir.weeklyDetail || dir.daily.detail;
    const rhythm = dir.rhythm;
    const rhythmDetail = dir.rhythmDetail;

    let nextStep = "等待日线收盘确认方向";
    if (mrdi.rd >= 40) nextStep = "观察G值能否维持正向，等待日线企稳确认";
    else if (mrdi.cd >= 40) nextStep = "观察是否出现放量阴线确认回调";

    return { action, actionDetail, tone, major, majorDetail, rhythm, rhythmDetail, nextStep };
}

