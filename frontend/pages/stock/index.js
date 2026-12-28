/**
 * 个股量化分析与选股雷达池工作区
 */
import { escapeHtml, formatCodeBadge } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { getOrInitChart, resizeCharts } from "../../core/charts.js";
import {
    BUILTIN_STOCK_NAMES,
    normalizeStockCode,
    resolveStockName,
    resolveStockIndustry,
    rememberStockName,
    rememberStockList,
    isPlaceholderStockName,
} from "../../core/stock_meta.js";
import {
    fetchStockAnalysisCached,
    peekStockAnalysisCache,
    buildStockKlineMarkings,
} from "../../core/stock_analysis_cache.js";
import { buildWaveChartOverlays, renderWaveBannerHtml } from "../../core/wave_chart.js";
import {
    isCnTradingHoursNow,
    fetchIntradayT,
    peekIntradayTCache,
    renderIntradayTChart,
    renderIntradayTEnvHtml,
    renderIntradayTSignalsHtml,
} from "../../core/intraday_t_chart.js";
import { store, on, emit, navigateTo, navigateToMacroSubView, returnToOriginWorkspace } from "../../core/store.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { toggleWatchlistStock, isInWatchlist, onWatchlistChange } from "../../core/watchlist.js";
import { stockTemplate } from "./template.js";

export const STOCK_NAMES = BUILTIN_STOCK_NAMES;

const stockGuard = createAbortableGuard();
const smartMoneyGuard = createAbortableGuard();
let screenerPollPending = false;
let screenerLastSig = null;
let mountedEl = null;
let userPickedPeriod = false;
let lastLoadedPeriod = null;
let lastLoadFailed = false;

const layers = {
    support: true,
    resistance: true,
    boll: true,
    bbi: true,
    atlas: true,
    wave: false,
    chips: true,
};

function syncStockWatchlistBtn(code) {
    const btn = document.getElementById("stockWatchlistBtn");
    if (!btn) return;
    const saved = isInWatchlist(code || store.currentStockCode);
    btn.classList.toggle("active", saved);
    btn.textContent = saved ? "★ 已自选" : "⭐ 加自选";
}

function syncStockOriginBar() {
    const bar = document.getElementById("stockOriginBar");
    const btn = document.getElementById("stockBackOriginBtn");
    const tip = document.getElementById("stockOriginTip");
    if (!bar || !btn) return;
    const ori = store.lastNonStockOrigin;
    if (ori && ori.tabKey && ori.tabKey !== "stock") {
        btn.textContent = `← 返回${ori.label || "上一页"}`;
        if (tip) {
            tip.textContent = ori.sourceCode
                ? `来自「${ori.label || "来源页"}」(${ori.sourceCode})，点击一键直达原位置并高亮锚点`
                : `当前来自「${ori.label || "来源页"}」，点此一键直达原位置（浏览器后退可逐级回退）`;
        }
        bar.style.display = "flex";
    } else {
        btn.textContent = "← 返回大盘研判";
        if (tip) tip.textContent = "当前为直达链接打开，点击返回默认工作区";
        bar.style.display = "flex";
    }
}

function setStockLoadingMask(visible, text = "正在同步个股 K 线与多维结构位...") {
    const mask = document.getElementById("stockChartLoadingMask");
    if (!mask) return;
    if (text) mask.textContent = text;
    mask.style.display = visible ? "flex" : "none";
}

function showStockStatusBanner(tone, message, opts = {}) {
    const banner = document.getElementById("stockStatusBanner");
    if (!banner) return;
    if (!message) {
        banner.style.display = "none";
        banner.innerHTML = "";
        return;
    }
    const actions = [];
    if (opts.showSwitchDaily) {
        actions.push(`<button type="button" class="ssb-btn" data-stock-switch-daily="1">切换日K线</button>`);
    }
    if (opts.showRetry !== false) {
        actions.push(`<button type="button" class="ssb-btn primary" data-stock-retry="1">↻ 重试</button>`);
    }
    banner.className = `stock-status-banner tone-${escapeHtml(tone || "warn")}`;
    banner.innerHTML = `<span class="ssb-text">${escapeHtml(message)}</span><div class="ssb-actions">${actions.join("")}</div>`;
    banner.style.display = "flex";
}

function clearStockStatusBanner() {
    showStockStatusBanner("", "");
}

function paintStockChartMessage(message) {
    const { klineChartInst } = getStockCharts();
    if (!klineChartInst) return;
    klineChartInst.setOption({
        backgroundColor: "transparent",
        animation: false,
        xAxis: { show: false },
        yAxis: { show: false },
        series: [],
        graphic: [{
            type: "text",
            left: "center",
            top: "middle",
            style: { text: message || "暂无图表数据", fill: "#64748b", fontSize: 13, fontWeight: 600, align: "center" },
        }],
    }, true);
}

function resetStockViewForTransition(cleanCode, meta = {}, dateStr = null) {
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.innerText = v; };
    const knownName = resolveStockName(cleanCode, meta?.name || "");
    const knownInd = resolveStockIndustry(cleanCode, meta?.industry || "");
    set("stockTitle", knownName || `代码 ${cleanCode}`);
    set("stockCodeBadge", formatCodeBadge(cleanCode));
    set("stockIndustryBadge", dateStr ? `⏪ 回放 ${dateStr} · ${knownInd || "同步中"}` : (knownInd || (knownName ? "同步中…" : "名称同步中…")));

    const priceEl = document.getElementById("currentPrice");
    if (priceEl) { priceEl.innerText = "--"; priceEl.style.color = "#64748b"; }
    const chgEl = document.getElementById("changePct");
    if (chgEl) {
        chgEl.innerText = "--%";
        chgEl.className = "change-pct-badge";
        chgEl.style.background = "#f1f5f9";
        chgEl.style.color = "#64748b";
    }
    set("metricTurnover", "--%");
    set("metricProfitRatio", "--%");
    set("metricConc90", "--%");
    set("metricWeeklyTrend", "--");

    const atlasBadge = document.getElementById("stockAtlasBadge");
    if (atlasBadge) atlasBadge.style.display = "none";
    const layerAtlasWrap = document.getElementById("layerAtlasWrap");
    if (layerAtlasWrap) layerAtlasWrap.style.display = "none";
    const waveBanner = document.getElementById("stockWaveBanner");
    if (waveBanner) waveBanner.style.display = "none";
    const smCard = document.getElementById("stockSmartMoneyCard");
    if (smCard) { smCard.style.display = "none"; smCard.innerHTML = ""; }
    const envBar = document.getElementById("intradayTEnvBar");
    if (envBar) envBar.innerHTML = "";
    const sigCard = document.getElementById("intradayTSignalsCard");
    if (sigCard) sigCard.innerHTML = "";
    const levelsGrid = document.getElementById("levelsGrid");
    if (levelsGrid) levelsGrid.innerHTML = '<div style="color:#64748b;font-size:12px;padding:12px;">正在计算多维支撑压力位...</div>';

    set("bullishProbNum", "--");
    set("signalTitle", "正在计算中...");
    set("signalDesc", `正在拉取 ${knownName || cleanCode} 行情与多维技术特征`);
    set("htWin5d", "--");
    set("htWin10d", "--");
    set("htWin20d", "--");
    set("planEntry", "--");
    set("planTp1", "--");
    set("planSl", "--");
    set("planRr", "--");
    set("planPeriod", "--");
    const { chipsChartInst } = getStockCharts();
    if (chipsChartInst) chipsChartInst.clear?.();
    syncStockWatchlistBtn(cleanCode);
}

function scheduleStockChartsResize() {
    const run = () => resizeCharts(["klineChart", "chipsChart", "probGaugeChart", "radarChart"]);
    if (typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => requestAnimationFrame(run));
    }
    setTimeout(run, 80);
}

function getStockCharts() {
    return {
        klineChartInst: getOrInitChart("klineChart"),
        chipsChartInst: getOrInitChart("chipsChart"),
        probGaugeInst: getOrInitChart("probGaugeChart"),
        radarChartInst: getOrInitChart("radarChart"),
    };
}

function syncPeriodUi(period) {
    const isT = period === "intraday_t";
    document.querySelectorAll(".period-toggle-group .tab-btn").forEach(b => {
        b.classList.toggle("active", b.dataset.period === period);
    });
    const layersGroup = document.getElementById("stockKlineLayersGroup");
    const subGroup = document.getElementById("stockSubchartGroup");
    const subAdvGroup = document.getElementById("stockSubchartAdvGroup");
    const advBtn = document.getElementById("stockAdvToggleBtn");
    const advPanel = document.getElementById("stockAdvPanel");
    const chipsDom = document.getElementById("chipsChart");
    const chartsContainer = document.getElementById("stockChartsContainer");
    const envBar = document.getElementById("intradayTEnvBar");
    const sigCard = document.getElementById("intradayTSignalsCard");
    const waveBanner = document.getElementById("stockWaveBanner");
    if (layersGroup) layersGroup.style.display = isT ? "none" : "flex";
    if (subGroup) subGroup.style.display = isT ? "none" : "flex";
    if (subAdvGroup) subAdvGroup.style.display = isT ? "none" : "flex";
    if (advBtn) advBtn.style.display = isT ? "none" : "inline-flex";
    if (isT && advPanel) advPanel.classList?.remove?.("is-open");
    const hideChips = isT || !layers.chips;
    if (chipsDom) chipsDom.style.display = hideChips ? "none" : "block";
    chartsContainer?.classList?.toggle?.("no-chips", hideChips);
    if (envBar) envBar.style.display = isT ? "block" : "none";
    if (sigCard) sigCard.style.display = isT ? "block" : "none";
    if (waveBanner) {
        if (isT || !layers.wave) waveBanner.style.display = "none";
    }
}

export async function loadStockAnalysis(code, period = store.currentPeriod, autoScroll = true, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return;
    if (opts?.meta?.name || opts?.meta?.industry) {
        rememberStockName(cleanCode, opts.meta.name || "", opts.meta.industry || "");
    }
    const { token: requestId, signal } = stockGuard.next();
    const dateStr = opts && opts.date !== undefined ? opts.date : store.selectedDate;
    const targetPeriod = period === "weekly" ? "weekly" : (period === "intraday_t" ? "intraday_t" : "daily");
    const prevData = store.currentStockData;
    const prevCode = normalizeStockCode(prevData?.code || "");
    const prevDate = prevData?.is_replay ? (prevData.asof_date || null) : null;
    const isSameLoaded = prevCode === cleanCode && prevDate === (dateStr || null);

    try {
        store.currentStockCode = cleanCode;
        store.currentPeriod = targetPeriod;
        syncPeriodUi(targetPeriod);
        clearStockStatusBanner();

        // 若目标股票已不在当前画面上，先尝试本地缓存 0ms 瞬显；否则立即清空上一只股票的残留视觉，杜绝错配！
        if (!isSameLoaded) {
            smartMoneyGuard.abort();
            const instantDaily = peekStockAnalysisCache(cleanCode, targetPeriod === "weekly" ? "weekly" : "daily", dateStr);
            if (instantDaily) {
                store.currentStockData = instantDaily;
                renderStockSummary(instantDaily);
                renderPredictionAndPlan(instantDaily);
                renderLevelsMatrix(instantDaily.clustered_levels);
                if (targetPeriod !== "intraday_t") {
                    renderKlineAndSubchart(instantDaily);
                    renderChipsDistribution(instantDaily.chips, instantDaily.price);
                }
            } else {
                store.currentStockData = null;
                resetStockViewForTransition(cleanCode, opts?.meta, dateStr);
            }
        }

        if (targetPeriod === "intraday_t") {
            const cachedT = !opts.force ? peekIntradayTCache(cleanCode, dateStr) : null;
            if (!cachedT) {
                setStockLoadingMask(true, `正在同步 ${resolveStockName(cleanCode, opts?.meta?.name) || cleanCode} 分时做T与日线结构...`);
            }
            const dailyPromise = (store.currentStockData && normalizeStockCode(store.currentStockData.code) === cleanCode && ((store.currentStockData.is_replay ? store.currentStockData.asof_date : null) || null) === (dateStr || null))
                ? Promise.resolve(store.currentStockData)
                : fetchStockAnalysisCached(cleanCode, "daily", dateStr, { force: !!opts.force, signal }).catch(() => null);
            const tPromise = cachedT
                ? Promise.resolve(cachedT)
                : fetchIntradayT(cleanCode, dateStr, { force: !!opts.force, signal }).catch(err => {
                    if (isAbortError(err)) throw err;
                    return { available: false, message: err?.message || "分时数据加载失败" };
                });

            const [tData, dailyData] = await Promise.all([tPromise, dailyPromise]);
            if (!stockGuard.isLatest(requestId)) return;
            if ((store.selectedDate || null) !== (dateStr || null)) return;

            setStockLoadingMask(false);
            lastLoadFailed = false;
            lastLoadedPeriod = "intraday_t";

            if (dailyData && normalizeStockCode(dailyData.code) === cleanCode) {
                store.currentStockData = dailyData;
                renderStockSummary(dailyData);
                renderPredictionAndPlan(dailyData);
                renderLevelsMatrix(dailyData.clustered_levels);
                loadStockSmartMoney(cleanCode, dateStr, requestId, !!opts.force);
            } else if (!store.currentStockData) {
                const knownName = resolveStockName(cleanCode, tData?.name || opts?.meta?.name || "");
                const titleEl = document.getElementById("stockTitle");
                if (titleEl && knownName) titleEl.innerText = knownName;
            }
            const envBar = document.getElementById("intradayTEnvBar");
            const sigCard = document.getElementById("intradayTSignalsCard");
            if (envBar) envBar.innerHTML = renderIntradayTEnvHtml(tData);
            if (sigCard) sigCard.innerHTML = renderIntradayTSignalsHtml(tData);
            if (!tData?.available) {
                showStockStatusBanner("warn", tData?.message || "当前标的暂无可用分时数据", { showSwitchDaily: true });
            }
            const { klineChartInst } = getStockCharts();
            if (klineChartInst) {
                klineChartInst.resize();
                renderIntradayTChart(klineChartInst, tData, { compact: false });
            }
            scheduleStockChartsResize();
            if (autoScroll && typeof window !== "undefined") {
                window.scrollTo({ top: 0, behavior: "smooth" });
            }
            return;
        }

        const cachedMain = !opts.force ? peekStockAnalysisCache(cleanCode, targetPeriod, dateStr) : null;
        if (!cachedMain) {
            setStockLoadingMask(true, `正在加载 ${resolveStockName(cleanCode, opts?.meta?.name) || cleanCode} ${targetPeriod === "weekly" ? "周K" : "日K"}量化分析...`);
        }

        const data = cachedMain || await fetchStockAnalysisCached(cleanCode, targetPeriod, dateStr, { force: !!opts.force, signal });
        if (!stockGuard.isLatest(requestId)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        setStockLoadingMask(false);
        if (!data) {
            lastLoadFailed = true;
            showStockStatusBanner("error", dateStr ? `未能获取 ${cleanCode} 截至 ${dateStr} 的历史K线数据` : `未能获取 ${cleanCode} 股票数据，请检查代码是否正确`);
            paintStockChartMessage("暂无可用 K 线数据，请点击上方重试");
            return;
        }

        lastLoadFailed = false;
        lastLoadedPeriod = targetPeriod;
        store.currentStockData = data;
        renderStockSummary(data);
        renderKlineAndSubchart(data);
        renderChipsDistribution(data.chips, data.price);
        renderPredictionAndPlan(data);
        renderLevelsMatrix(data.clustered_levels);
        loadStockSmartMoney(cleanCode, dateStr, requestId, !!opts.force);
        scheduleStockChartsResize();

        if (autoScroll && typeof window !== "undefined") {
            window.scrollTo({ top: 0, behavior: "smooth" });
        }
    } catch (e) {
        if (isAbortError(e)) return;
        if (!stockGuard.isLatest(requestId)) return;
        setStockLoadingMask(false);
        lastLoadFailed = true;
        const msg = e?.message || (dateStr ? `未能获取 ${cleanCode} 截至 ${dateStr} 的历史K线数据` : `未能获取 ${cleanCode} 股票数据，请检查代码是否正确`);
        showStockStatusBanner("error", msg, { showRetry: true, showSwitchDaily: targetPeriod === "intraday_t" });
        if (!store.currentStockData || normalizeStockCode(store.currentStockData.code) !== cleanCode) {
            paintStockChartMessage(msg);
        }
        console.error("Error loading stock analysis", e);
    }
}

export function renderStockSummary(data) {
    if (!data || typeof data !== "object") return;
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.innerText = v; };
    const code = normalizeStockCode(data.code || store.currentStockCode);
    const resolvedName = resolveStockName(code, data.name);
    if (resolvedName && !isPlaceholderStockName(resolvedName, code)) {
        rememberStockName(code, resolvedName, data.industry || "");
    }
    set("stockTitle", resolvedName || (code ? `代码 ${code}` : "--"));
    set("stockCodeBadge", formatCodeBadge(code));
    const industryBase = resolveStockIndustry(code, data.industry) || "主板";
    set("stockIndustryBadge", data.is_replay && data.asof_date ? `⏪ 回放 ${data.asof_date} · ${industryBase}` : industryBase);

    const priceNum = Number(data.price);
    const hasPrice = data.price != null && Number.isFinite(priceNum);
    const chgNum = Number(data.change_pct);
    const hasChg = data.change_pct != null && Number.isFinite(chgNum);
    const isUp = hasChg ? chgNum >= 0 : true;

    const priceEl = document.getElementById("currentPrice");
    const chgEl = document.getElementById("changePct");
    if (priceEl) {
        priceEl.innerText = hasPrice ? priceNum.toFixed(2) : "--";
        priceEl.style.color = hasPrice ? (isUp ? "#e11d48" : "#059669") : "#64748b";
    }
    if (chgEl) {
        chgEl.innerText = hasChg ? `${isUp ? "+" : ""}${chgNum.toFixed(2)}%` : "--%";
        chgEl.className = `change-pct-badge ${hasChg ? (isUp ? "up" : "down") : ""}`;
        chgEl.style.background = hasChg ? (isUp ? "rgba(225, 29, 72, 0.12)" : "rgba(5, 150, 105, 0.12)") : "#f1f5f9";
        chgEl.style.color = hasChg ? (isUp ? "#e11d48" : "#059669") : "#64748b";
    }

    const turnNum = Number(data.turnover);
    set("metricTurnover", data.turnover != null && Number.isFinite(turnNum) ? `${turnNum.toFixed(2)}%` : "--%");
    set("metricProfitRatio", data.chips?.profit_ratio != null ? `${data.chips.profit_ratio}%` : "--%");
    set("metricConc90", data.chips?.concentration_90 != null ? `${data.chips.concentration_90}%` : "--%");
    set("metricWeeklyTrend", data.prediction?.weekly_trend_text || "数据不足");

    const atlasBadge = document.getElementById("stockAtlasBadge");
    const layerAtlasWrap = document.getElementById("layerAtlasWrap");
    const ac = data.atlas_context;
    if (atlasBadge) {
        if (ac && (ac.in_watchlist || ac.in_picks)) {
            const txt = [ac.primary_label || ac.primary_pattern || "图谱", ac.zone_label || (ac.in_picks ? "当期共振" : "")].filter(Boolean).join(" · ");
            atlasBadge.textContent = `🧭 ${txt}`;
            atlasBadge.style.display = "inline-flex";
        } else {
            atlasBadge.style.display = "none";
        }
    }
    if (layerAtlasWrap) {
        layerAtlasWrap.style.display = ac ? "inline-flex" : "none";
    }
    syncStockWatchlistBtn(code);
}

export function renderKlineAndSubchart(data) {
    const { klineChartInst } = getStockCharts();
    if (!klineChartInst || !data?.kline_chart_data) return;

    const rawK = data.kline_chart_data;
    const dates = rawK.map(item => item.date);
    const kValues = rawK.map(item => [item.open, item.close, item.low, item.high]);
    const ma5 = rawK.map(item => item.ma5);
    const ma20 = rawK.map(item => item.ma20);
    const ma60 = rawK.map(item => item.ma60);
    const bollUpper = rawK.map(item => item.boll_upper);
    const bollLower = rawK.map(item => item.boll_lower);
    const bbiLine = rawK.map(item => item.bbi);

    const { markLines, markAreas, markPoints } = buildStockKlineMarkings(
        data,
        store.currentPeriod,
        layers
    );
    const waveBannerEl = document.getElementById("stockWaveBanner");
    let waveOverlays = { series: [], markLines: [], markPoints: [] };
    if (layers.wave && store.currentPeriod !== "intraday_t") {
        waveOverlays = buildWaveChartOverlays(data.wave_data, dates);
        markLines.push(...waveOverlays.markLines);
        markPoints.push(...waveOverlays.markPoints);
        if (waveBannerEl) {
            waveBannerEl.innerHTML = renderWaveBannerHtml(data.wave_data);
            waveBannerEl.style.display = "block";
        }
    } else if (waveBannerEl) {
        waveBannerEl.style.display = "none";
    }

    let subSeries = [];
    const subYAxis = {
        gridIndex: 1,
        splitNumber: 3,
        axisLabel: { color: "#64748b", fontSize: 10 },
        splitLine: { lineStyle: { color: "#f1f5f9" } },
    };

    if (store.currentSubchart === "MACD") {
        const dif = rawK.map(k => k.macd_dif);
        const dea = rawK.map(k => k.macd_dea);
        const hist = rawK.map(k => k.macd_hist);
        subSeries = [
            {
                name: "MACD柱",
                type: "bar",
                xAxisIndex: 1,
                yAxisIndex: 1,
                data: hist.map(val => ({
                    value: val,
                    itemStyle: { color: val >= 0 ? "#059669" : "#dc2626", opacity: 0.85 },
                })),
            },
            { name: "DIF", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: dif, showSymbol: false, lineStyle: { color: "#0284c7", width: 1.5 } },
            { name: "DEA", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: dea, showSymbol: false, lineStyle: { color: "#d97706", width: 1.5 } },
        ];
    } else if (store.currentSubchart === "KDJ") {
        subSeries = [
            { name: "K", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.kdj_k), showSymbol: false, lineStyle: { color: "#0284c7", width: 1.2 } },
            { name: "D", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.kdj_d), showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
            { name: "J", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.kdj_j), showSymbol: false, lineStyle: { color: "#dc2626", width: 1.5 } },
        ];
    // SKDJ(9,3) 慢速随机指标: KDJ 的 EMA 双重平滑变体, 短线噪音少, 更适合波段持仓看 K/D 交叉
    } else if (store.currentSubchart === "SKDJ") {
        subSeries = [
            { name: "SKDJ·K", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.skdj_k), showSymbol: false, lineStyle: { color: "#0284c7", width: 1.5 } },
            { name: "SKDJ·D", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.skdj_d), showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
        ];
    // DMI(14,6) 趋势强度: +DI/-DI 方向线交叉判方向, ADX 高位=趋势市/低位=震荡市, 25 为强弱参考线
    } else if (store.currentSubchart === "DMI") {
        subSeries = [
            { name: "+DI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.dmi_pdi), showSymbol: false, lineStyle: { color: "#059669", width: 1.2 } },
            { name: "-DI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.dmi_mdi), showSymbol: false, lineStyle: { color: "#dc2626", width: 1.2 } },
            {
                name: "ADX", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.dmi_adx), showSymbol: false,
                lineStyle: { color: "#f59e0b", width: 1.8 },
                markLine: {
                    symbol: ["none", "none"], silent: true, label: { show: false },
                    lineStyle: { color: "rgba(217, 119, 6, 0.4)", type: "dashed", width: 1 },
                    data: [{ yAxis: 25 }],
                },
            },
            { name: "ADXR", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.dmi_adxr), showSymbol: false, lineStyle: { color: "rgba(217, 119, 6, 0.6)", width: 1, type: "dashed" } },
        ];
    // MFI(14) 资金流量指标: 量加权 RSI, 80/20 为超买超卖参考线; 对放量滞涨/缩量回调比 RSI 更敏感
    } else if (store.currentSubchart === "MFI") {
        subSeries = [
            {
                name: "MFI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.mfi), showSymbol: false,
                lineStyle: { color: "#7c3aed", width: 1.5 },
                markLine: {
                    symbol: ["none", "none"], silent: true, label: { show: false },
                    lineStyle: { color: "rgba(124, 58, 237, 0.35)", type: "dashed", width: 1 },
                    data: [{ yAxis: 80 }, { yAxis: 20 }],
                },
            },
        ];
    // OBV 能量潮: 按收盘涨跌方向累加成交量, 看累积形态与价格的量价背离 (绝对值随数据单位缩放, 只看趋势)
    } else if (store.currentSubchart === "OBV") {
        subSeries = [
            {
                name: "OBV", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: rawK.map(k => k.obv), showSymbol: false,
                lineStyle: { color: "#0ea5e9", width: 1.5 }, areaStyle: { color: "rgba(14, 165, 233, 0.08)" },
            },
        ];
    } else if (store.currentSubchart === "FLOW") {
        const smSeries = (data.smart_money && Array.isArray(data.smart_money.series)) ? data.smart_money.series : [];
        const smByDate = new Map(smSeries.map(item => [String(item.date).slice(0, 10), item]));
        const alignedMain = dates.map(d => {
            const it = smByDate.get(String(d).slice(0, 10));
            return it ? (it.main_net_wan ?? null) : null;
        });
        const alignedSuper = dates.map(d => {
            const it = smByDate.get(String(d).slice(0, 10));
            return it ? (it.super_net_wan ?? null) : null;
        });
        const alignedRetail = dates.map(d => {
            const it = smByDate.get(String(d).slice(0, 10));
            return it ? (it.retail_net_wan ?? null) : null;
        });
        subSeries = [
            {
                name: "主力净额(万)", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
                data: alignedMain.map(v => v == null ? null : ({ value: v, itemStyle: { color: v >= 0 ? "#e11d48" : "#059669", opacity: 0.85 } })),
            },
            { name: "超大单净额(万)", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: alignedSuper, showSymbol: false, lineStyle: { color: "#d97706", width: 1.5 } },
            { name: "小单净额(万)", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: alignedRetail, showSymbol: false, lineStyle: { color: "#64748b", width: 1.2, type: "dashed" } },
        ];
    } else if (store.currentSubchart === "VOL") {
        subSeries = [{
            name: "成交量",
            type: "bar",
            xAxisIndex: 1,
            yAxisIndex: 1,
            data: rawK.map((k) => ({
                value: k.volume,
                itemStyle: { color: k.close >= k.open ? "#e11d48" : "#059669" },
            })),
        }];
    }

    const option = {
        backgroundColor: "transparent",
        animation: false,
        tooltip: {
            trigger: "axis",
            axisPointer: { type: "cross", lineStyle: { color: "rgba(15, 23, 42, 0.35)", type: "dashed" } },
            backgroundColor: "rgba(255, 255, 255, 0.98)",
            borderColor: "#e2e8f0",
            borderWidth: 1,
            extraCssText: "box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08); border-radius: 8px;",
            textStyle: { color: "#0f172a", fontSize: 12 },
        },
        axisPointer: { link: [{ xAxisIndex: "all" }] },
        grid: [
            { left: 45, right: 30, top: 25, height: "62%" },
            { left: 45, right: 30, top: "74%", height: "20%" },
        ],
        xAxis: [
            { type: "category", data: dates, boundaryGap: true, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { show: false }, splitLine: { show: false } },
            { type: "category", gridIndex: 1, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { color: "#64748b", fontSize: 10 }, splitLine: { show: false } },
        ],
        yAxis: [
            { scale: true, position: "right", axisLabel: { color: "#64748b", fontSize: 11 }, splitLine: { lineStyle: { color: "#f1f5f9" } } },
            subYAxis,
        ],
        dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: 40, end: 100 }],
        series: [
            {
                name: "K线",
                type: "candlestick",
                data: kValues,
                itemStyle: { color: "#e11d48", color0: "#059669", borderColor: "#e11d48", borderColor0: "#059669" },
                markLine: { symbol: ["none", "none"], data: markLines },
                markArea: { data: markAreas },
                markPoint: markPoints.length ? { data: markPoints } : undefined,
            },
            { name: "MA5", type: "line", data: ma5, smooth: true, showSymbol: false, lineStyle: { color: "#2563eb", width: 1.5 } },
            { name: "MA20", type: "line", data: ma20, smooth: true, showSymbol: false, lineStyle: { color: "#d97706", width: 1.5 } },
            { name: "MA60", type: "line", data: ma60, smooth: true, showSymbol: false, lineStyle: { color: "#7c3aed", width: 1.5 } },
            // BBI(3,6,12,24) 多空线: 四均线算术合成一条平滑线, 主图粉色叠加, 价上偏牛/价下偏熊
            ...(layers.bbi ? [
                { name: "BBI", type: "line", data: bbiLine, smooth: true, showSymbol: false, lineStyle: { color: "#ec4899", width: 1.8 } },
            ] : []),
            ...(layers.boll ? [
                { name: "布林上轨", type: "line", data: bollUpper, smooth: true, showSymbol: false, lineStyle: { color: "rgba(100, 116, 139, 0.5)", width: 1.2, type: "dashed" } },
                { name: "布林下轨", type: "line", data: bollLower, smooth: true, showSymbol: false, lineStyle: { color: "rgba(100, 116, 139, 0.5)", width: 1.2, type: "dashed" } },
            ] : []),
            ...(layers.wave ? waveOverlays.series : []),
            ...subSeries,
        ],
    };

    klineChartInst.setOption(option, true);
}

export function renderChipsDistribution(chips, currentPrice) {
    const { chipsChartInst } = getStockCharts();
    if (!chipsChartInst || !chips || !chips.bins) return;

    const bins = chips.bins;
    const prices = bins.map(b => b.price);
    const ratios = bins.map(b => b.ratio);
    const maxRatio = ratios.length ? Math.max(...ratios) : 0;

    const option = {
        backgroundColor: "transparent",
        animation: false,
        tooltip: {
            trigger: "axis",
            backgroundColor: "rgba(255, 255, 255, 0.98)",
            borderColor: "#e2e8f0",
            borderWidth: 1,
            extraCssText: "box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08); border-radius: 8px;",
            textStyle: { color: "#0f172a", fontSize: 12 },
            formatter: (params) => {
                const p = params && params[0];
                if (!p) return "";
                return `价位: <strong>${escapeHtml(String(p.name ?? ""))}元</strong><br/>筹码占比: <strong style="color:var(--neon-green)">${escapeHtml(String(p.value ?? ""))}%</strong>`;
            },
        },
        grid: { left: 5, right: 10, top: 25, bottom: 20 },
        xAxis: { type: "value", show: false },
        yAxis: { type: "category", data: prices, position: "right", axisLabel: { show: false }, axisLine: { show: false }, splitLine: { show: false } },
        series: [{
            name: "筹码堆积",
            type: "bar",
            data: bins.map(b => {
                const isProfit = b.price <= currentPrice;
                const isPoc = b.ratio > 0 && b.ratio === maxRatio;
                let color = isProfit ? "rgba(5, 150, 105, 0.65)" : "rgba(220, 38, 38, 0.65)";
                if (isPoc) color = "rgba(217, 119, 6, 0.95)";
                return { value: b.ratio, itemStyle: { color, borderRadius: [0, 2, 2, 0] } };
            }),
        }],
    };

    chipsChartInst.setOption(option, true);
}

export function renderPredictionAndPlan(data) {
    const { probGaugeInst, radarChartInst } = getStockCharts();
    const pred = data.prediction || {};
    const score = pred.bullish_score ?? pred.bullish_probability;
    const hasScore = Number.isFinite(score);

    const probNumEl = document.getElementById("bullishProbNum");
    if (probNumEl) probNumEl.innerText = hasScore ? score.toFixed(1) : "--";

    if (probGaugeInst) {
        probGaugeInst.setOption({
            backgroundColor: "transparent",
            series: [{
                type: "gauge",
                startAngle: 180,
                endAngle: 0,
                min: 0,
                max: 100,
                radius: "100%",
                center: ["50%", "85%"],
                splitNumber: 5,
                axisLine: { lineStyle: { width: 12, color: [[0.4, "#dc2626"], [0.65, "#d97706"], [1, "#059669"]] } },
                pointer: { icon: "path://M12.8,0.7l12,40.1H0.7L12.8,0.7z", length: "65%", width: 6, offsetCenter: [0, "-10%"], itemStyle: { color: "#0f172a" } },
                axisTick: { show: false },
                splitLine: { show: false },
                axisLabel: { show: false },
                detail: { show: false },
                data: hasScore ? [{ value: score }] : [],
            }],
        }, true);
    }

    const capsule = document.getElementById("signalCapsule");
    const sigTitle = document.getElementById("signalTitle");
    const sigDesc = document.getElementById("signalDesc");
    const sigIcon = document.getElementById("signalIcon");

    if (sigTitle) sigTitle.innerText = pred.signal_title || "量化信号分析中";
    if (sigDesc) sigDesc.innerText = pred.signal_action || "等待触发";
    if (capsule) {
        capsule.style.borderColor = pred.signal_color || "var(--neon-green)";
        capsule.style.background = `${pred.signal_color || "#059669"}15`;
    }
    if (sigIcon) sigIcon.innerText = hasScore && score >= 70 ? "🚀" : (hasScore && score <= 40 ? "⚠️" : "⚖️");
    const qualityWarnings = data.data_quality?.warnings || [];
    if (sigDesc) sigDesc.innerText += qualityWarnings.length ? ` · ${qualityWarnings.join("；")}` : "";

    const ht = pred.historical_backtest || {};
    const htInsufficient = ht.status !== "sufficient_data";
    const htBox = document.querySelector(".historical-backtest-box");
    const setHt = (id, text, fontSize) => {
        const el = document.getElementById(id);
        if (el) {
            el.innerText = text;
            el.style.fontSize = fontSize;
        }
    };
    if (htInsufficient) {
        setHt("htWin5d", "样本不足", "11px");
        setHt("htWin10d", "样本不足", "11px");
        setHt("htWin20d", "样本不足", "11px");
        if (htBox) htBox.title = ht.message || "相似形态样本不足，无法计算有效胜率";
    } else {
        setHt("htWin5d", `${ht.win_rate_5d}%`, "");
        setHt("htWin10d", `${ht.win_rate_10d}%`, "");
        setHt("htWin20d", `${ht.win_rate_20d}%`, "");
        if (htBox) htBox.title = `相似样本 ${ht.sample_count} 个；样本内价格路径描述，非可执行交易回测，不代表未来胜率`;
    }

    renderFactorModel(data.factor_model);

    if (radarChartInst && pred.radar_scores) {
        const scores = pred.radar_scores;
        radarChartInst.setOption({
            backgroundColor: "transparent",
            radar: {
                indicator: [
                    { name: "趋势大势", max: 100 },
                    { name: "筹码沉淀", max: 100 },
                    { name: "动量背离", max: 100 },
                    { name: "空间位置", max: 100 },
                ],
                radius: "65%",
                center: ["50%", "50%"],
                splitArea: { show: true, areaStyle: { color: ["rgba(241, 245, 249, 0.4)", "rgba(255, 255, 255, 0.6)"] } },
                splitLine: { lineStyle: { color: "#e2e8f0" } },
                axisLine: { lineStyle: { color: "#cbd5e1" } },
                axisName: { color: "#1e293b", fontSize: 11, fontWeight: "bold" },
            },
            series: [{
                type: "radar",
                data: [{
                    value: [scores.trend, scores.chips, scores.momentum, scores.position],
                    name: "量化特征评分",
                    areaStyle: { color: "rgba(5, 150, 105, 0.2)" },
                    lineStyle: { color: "#059669", width: 2 },
                    itemStyle: { color: "#059669" },
                }],
            }],
        }, true);
    }

    const plan = pred.trade_plan || {};
    const setPlanText = (id, text) => { const el = document.getElementById(id); if (el) el.innerText = text; };
    const setPlanHtml = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
    if (plan.entry_range) {
        setPlanText("planEntry", `${plan.entry_range[0]} ~ ${plan.entry_range[1]}`);
        setPlanHtml("planTp1", `${escapeHtml(String(plan.target_tp1 ?? ""))} (<span class="cyan">${escapeHtml(String(plan.target_tp1_gain ?? ""))}</span>)`);
        setPlanHtml("planSl", `${escapeHtml(String(plan.stop_loss ?? ""))} (<span class="red">${escapeHtml(String(plan.stop_loss_risk ?? ""))}</span>)`);
        setPlanText("planRr", `${plan.rr_ratio} : 1 (${plan.rr_quality})`);
        setPlanText("planPeriod", plan.holding_period || "3~10个交易日");
    } else {
        setPlanText("planEntry", "--");
        setPlanText("planTp1", "--");
        setPlanText("planSl", "--");
        setPlanText("planRr", "--");
        setPlanText("planPeriod", "--");
    }
}

export function renderFactorModel(fm) {
    const box = document.getElementById("factorModelBox");
    if (!box) return;
    const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    if (!fm || !fm.available) {
        set("factorPct", "不可用");
        set("factorIc", "--");
        set("factorBeat", "--");
        set("factorDrivers", fm?.reason ? `原因: ${fm.reason}` : "");
        box.title = "因子模型未构建或该股历史不足";
        return;
    }
    const ev = fm.evidence || {};
    const pct = fm.composite_percentile;
    set("factorPct", Number.isFinite(pct) ? `${pct.toFixed(0)}%${fm.in_universe ? "" : " (池外映射)"}` : "--");
    set("factorIc", Number.isFinite(ev.oos_rank_ic_mean)
        ? `${ev.oos_rank_ic_mean.toFixed(3)} / t=${Number.isFinite(ev.oos_rank_ic_nw_t) ? ev.oos_rank_ic_nw_t.toFixed(1) : "--"}`
        : "--");
    const beat = ev.quintile_beat_median_prob_pct || {};
    set("factorBeat", Number.isFinite(beat.Q5) && Number.isFinite(beat.Q1) ? `${beat.Q5}% vs ${beat.Q1}%` : "--");
    const drivers = (fm.top_drivers || []).map(d => `${d.label}${d.contribution >= 0 ? "+" : "−"}`).join(" · ");
    const statusMap = {
        validated_rank_and_mean_spread: "样本外排序与均值价差均显著",
        validated_rank_only: "样本外排序显著，但等权均值价差不显著（只作相对强弱概率，不是收益策略）",
        weak_oos_skill: "样本外弱显著，仅供参考",
        no_oos_edge: "样本外无预测力",
        insufficient_oos_sample: "样本外样本不足",
    };
    set("factorDrivers", `主要驱动: ${drivers || "--"} · ${statusMap[ev.status] || ev.status || ""} · 截至 ${fm.asof_date || "--"}`);
    box.title = `${fm.interpretation || ""}\n${(ev.caveats || []).join("\n")}`;
}

export function renderLevelsMatrix(levels) {
    const grid = document.getElementById("levelsGrid");
    if (!grid || !levels) return;

    const supports = levels.supports || [];
    const resistances = levels.resistances || [];
    const sumEl = document.getElementById("stockLevelsSummary");
    if (sumEl) {
        const s1Txt = supports[0] && Number.isFinite(Number(supports[0].center_price)) ? `S1 ${Number(supports[0].center_price).toFixed(2)}` : "S1 --";
        const r1Txt = resistances[0] && Number.isFinite(Number(resistances[0].center_price)) ? `R1 ${Number(resistances[0].center_price).toFixed(2)}` : "R1 --";
        sumEl.textContent = `${s1Txt} / ${r1Txt} · 共 ${supports.length + resistances.length} 级`;
    }

    grid.innerHTML = `
        <div class="level-column-card">
            <div class="level-col-title support">
                <span>🟢 核心支撑价格带 (下探低吸防守)</span>
                <span>共 ${supports.length} 级</span>
            </div>
            ${supports.length === 0 ? '<div style="color: #64748b; font-size: 12px;">当前价下方暂未探测到密集支撑</div>' : supports.map(s => {
                const cp = Number(s?.center_price);
                const rng = Array.isArray(s?.price_range) && s.price_range.length === 2 ? `[${s.price_range[0]} - ${s.price_range[1]}]` : "";
                const stars = Math.max(0, Number(s?.stars) || 0);
                const srcs = Array.isArray(s?.sources) ? s.sources : [];
                return `
                <div class="level-item-row s-item">
                    <div class="level-item-header">
                        <span class="level-label" style="color: var(--neon-green)">${escapeHtml(s.label || "S")} ${escapeHtml(rng)}</span>
                        <span class="level-price">${Number.isFinite(cp) ? cp.toFixed(2) + "元" : "--"}</span>
                        <span class="level-stars">${"⭐".repeat(stars)}</span>
                    </div>
                    <div class="level-sources">
                        ${srcs.map(src => `<span class="source-tag">${escapeHtml(src)}</span>`).join("")}
                    </div>
                </div>`;
            }).join("")}
        </div>

        <div class="level-column-card">
            <div class="level-col-title resistance">
                <span>🔴 核心压力价格带 (冲击冲高止盈)</span>
                <span>共 ${resistances.length} 级</span>
            </div>
            ${resistances.length === 0 ? '<div style="color: #64748b; font-size: 12px;">上方空间广阔，暂无强阻力阻碍</div>' : resistances.map(r => {
                const cp = Number(r?.center_price);
                const rng = Array.isArray(r?.price_range) && r.price_range.length === 2 ? `[${r.price_range[0]} - ${r.price_range[1]}]` : "";
                const stars = Math.max(0, Number(r?.stars) || 0);
                const srcs = Array.isArray(r?.sources) ? r.sources : [];
                return `
                <div class="level-item-row r-item">
                    <div class="level-item-header">
                        <span class="level-label" style="color: var(--neon-red)">${escapeHtml(r.label || "R")} ${escapeHtml(rng)}</span>
                        <span class="level-price">${Number.isFinite(cp) ? cp.toFixed(2) + "元" : "--"}</span>
                        <span class="level-stars">${"⭐".repeat(stars)}</span>
                    </div>
                    <div class="level-sources">
                        ${srcs.map(src => `<span class="source-tag">${escapeHtml(src)}</span>`).join("")}
                    </div>
                </div>`;
            }).join("")}
        </div>
    `;
}

export async function loadScreenerResults(strategy = store.currentScreenerStrategy, opts = {}) {
    const listEl = document.getElementById("screenerList");
    if (!listEl) return;
    const silent = !!opts.silent;

    if (silent && screenerPollPending) return;
    if (silent) screenerPollPending = true;
    try {
        if (store.scanActive) {
            if (!silent) listEl.innerHTML = '<div class="screener-loading">🚀 全市场扫描进行中，完成后将自动刷新本雷达池...</div>';
            return;
        }

        if (!silent) listEl.innerHTML = '<div class="screener-loading">正在匹配规则筛选共振标的...</div>';

        const res = await fetch(`/api/screener/results?strategy=${strategy}`);
        const json = await res.json();
        if (json.data && json.data.length > 0) {
            rememberStockList(json.data);
            const sig = json.data.map(i => `${i.code}:${i.price}:${i.matched_strategies?.[0] || ""}`).join("|");
            if (silent && sig === screenerLastSig) return;
            screenerLastSig = sig;

            const strategyTagMap = {
                "SUPPORT_PULLBACK": "回踩支撑",
                "BREAKOUT_PRESSURE": "放量突破",
                "MAIN_WAVE_TREND": "主升浪",
                "OVERSOLD_DIVERGENCE": "超跌背离",
                "VOLUME_SURGE": "放量激增",
            };

            listEl.innerHTML = json.data.map(item => {
                const pred = item.prediction || {};
                const score = pred.bullish_score ?? pred.bullish_probability;
                const hasScore = Number.isFinite(score);
                const plan = pred.trade_plan || {};
                const tag = strategyTagMap[item.matched_strategies?.[0]] || "综合共振";
                const demoBadge = item.is_demo ? '<span class="sc-demo-tag" title="演示数据: 服务启动后的核心标的池预分析，非全市场扫描结果">演示</span>' : "";
                const displayName = resolveStockName(item.code, item.name) || `代码 ${item.code}`;
                const chgHtml = item.change_pct != null
                    ? `<span class="sc-chg-num ${item.change_pct >= 0 ? "up" : "down"}">(${item.change_pct >= 0 ? "+" : ""}${item.change_pct}%)</span>`
                    : '<span class="sc-chg-num">--</span>';

                return `
                    <div class="screener-item-card" data-code="${escapeHtml(item.code)}" data-name="${escapeHtml(displayName)}">
                        <div class="sc-info-left">
                            <div class="sc-stock-name">
                                <span class="stock-cn-name">${escapeHtml(displayName)}</span>
                                <span class="sc-code">${escapeHtml(item.code)}</span>
                                <span class="sc-strategy-tag">${tag}</span>
                                ${demoBadge}
                            </div>
                            <div class="sc-price-line">
                                现价: <strong class="sc-price-num">${item.price ? Number(item.price).toFixed(2) : "--"}</strong>
                                ${chgHtml}
                            </div>
                        </div>
                        <div class="sc-info-right">
                            <div class="sc-prob-val">${hasScore ? score.toFixed(0) : "--"} 分 · 多头评分</div>
                            <div class="sc-rr-val">R:R ${plan.rr_ratio ?? "--"}:1</div>
                        </div>
                    </div>
                `;
            }).join("");

            listEl.querySelectorAll(".screener-item-card").forEach(card => {
                card.addEventListener("click", () => {
                    const code = card.dataset.code;
                    if (code) {
                        const nm = card.dataset.name || "";
                        loadStockAnalysis(code, store.currentPeriod, true, { meta: { name: nm } });
                        if (typeof window !== "undefined" && window.history?.replaceState) {
                            const d = store.selectedDate;
                            const nextHash = `#/stock/${encodeURIComponent(code)}${d ? `?date=${encodeURIComponent(d)}` : ""}`;
                            if (window.location.hash !== nextHash) {
                                window.history.replaceState(window.history.state, "", nextHash);
                                emit("nav:hash-synced", nextHash);
                            }
                        }
                    }
                });
            });
        } else {
            if (!silent || screenerLastSig !== null) {
                screenerLastSig = null;
                listEl.innerHTML = '<div style="padding: 20px; text-align: center; color: #64748b; font-size: 12px;">暂无匹配标的，可点击上方【盘后批量全扫描】开始扫描</div>';
            }
        }
    } catch (e) {
        console.error("Error loading screener results", e);
        if (!silent) listEl.innerHTML = '<div style="color: var(--neon-red); padding: 10px;">加载选股池失败</div>';
    } finally {
        if (silent) screenerPollPending = false;
    }
}

export function renderScreenerEnvLink(d) {
    const bar = document.getElementById("screenerEnvBar");
    const env = d?.env_link;
    if (!bar) return;
    if (!env || !env.title) {
        bar.style.display = "none";
        bar.innerHTML = "";
        return;
    }

    const recList = env.recommend || [];
    const cauList = env.caution || [];
    const recKeys = new Set(recList.map(x => x.key));
    const cauKeys = new Set(cauList.map(x => x.key));

    bar.style.display = "flex";
    bar.className = `screener-env-bar tone-${escapeHtml(env.tone || "flat")}`;
    bar.innerHTML = `
        <div class="sc-env-top">
            <span class="sc-env-badge tone-${escapeHtml(env.tone || "flat")}">🧭 ${escapeHtml(env.title)}</span>
            <span class="sc-env-pos">环境参考仓位：<b>${escapeHtml(env.position || "—")}</b></span>
            <button type="button" class="sc-env-goto" data-goto-resonance="1">共振详情 →</button>
        </div>
        <p class="sc-env-headline">${escapeHtml(env.headline || "")}</p>
        <div class="sc-env-tags">
            ${recList.length ? `<span class="sc-env-lbl">适配策略：</span>${recList.map(x => `<button type="button" class="sc-env-chip rec" data-pick-strategy="${escapeHtml(x.key)}">★ ${escapeHtml(x.label)}</button>`).join("")}` : ""}
            ${cauList.length ? `<span class="sc-env-lbl">谨慎追高：</span>${cauList.map(x => `<span class="sc-env-chip cau">⚠ ${escapeHtml(x.label)}</span>`).join("")}` : ""}
        </div>
    `;

    if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll(".screener-tabs .sc-tab").forEach(btn => {
            const st = btn.dataset?.strategy || "";
            btn.classList?.toggle?.("is-env-rec", recKeys.has(st));
            btn.classList?.toggle?.("is-env-caution", cauKeys.has(st));
        });
    }
}

function bindStockEvents() {
    document.querySelectorAll(".period-toggle-group .tab-btn").forEach(btn => {
        btn.addEventListener("click", (e) => {
            userPickedPeriod = true;
            const nextP = e.target.dataset.period || "daily";
            store.currentPeriod = nextP;
            loadStockAnalysis(store.currentStockCode, nextP, false);
        });
    });

    document.querySelectorAll(".subchart-toggle-group .sub-btn").forEach(btn => {
        btn.addEventListener("click", (e) => {
            const target = e.currentTarget || e.target;
            document.querySelectorAll(".subchart-toggle-group .sub-btn").forEach(b => b.classList.remove("active"));
            target.classList.add("active");
            store.currentSubchart = target.dataset.sub;
            if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
        });
    });

    document.getElementById("stockAdvToggleBtn")?.addEventListener("click", (e) => {
        const btn = e.currentTarget;
        const panel = document.getElementById("stockAdvPanel");
        const willOpen = !panel?.classList?.contains?.("is-open");
        panel?.classList?.toggle?.("is-open", willOpen);
        btn?.classList?.toggle?.("is-active", willOpen);
        btn?.setAttribute?.("aria-expanded", willOpen ? "true" : "false");
        if (btn) btn.textContent = willOpen ? "⚙️ 指标与图层 ▴" : "⚙️ 指标与图层 ▾";
    });

    document.getElementById("layerSupport")?.addEventListener("change", (e) => {
        layers.support = e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("layerResistance")?.addEventListener("change", (e) => {
        layers.resistance = e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("layerBoll")?.addEventListener("change", (e) => {
        layers.boll = e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("layerBbi")?.addEventListener("change", (e) => {
        layers.bbi = e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("layerAtlas")?.addEventListener("change", (e) => {
        layers.atlas = e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("layerWave")?.addEventListener("change", (e) => {
        layers.wave = !!e.target.checked;
        if (store.currentStockData) renderKlineAndSubchart(store.currentStockData);
    });
    document.getElementById("stockBackOriginBtn")?.addEventListener("click", () => {
        returnToOriginWorkspace();
    });
    document.getElementById("stockStatusBanner")?.addEventListener("click", (e) => {
        if (e.target.closest?.("[data-stock-switch-daily]")) {
            userPickedPeriod = true;
            loadStockAnalysis(store.currentStockCode, "daily", false);
            return;
        }
        if (e.target.closest?.("[data-stock-retry]")) {
            loadStockAnalysis(store.currentStockCode, store.currentPeriod, false, { force: true });
        }
    });
    document.getElementById("stockWatchlistBtn")?.addEventListener("click", async () => {
        const d = store.currentStockData;
        const code = d?.code || store.currentStockCode;
        if (!code) return;
        const ac = d?.atlas_context;
        const s1 = d?.clustered_levels?.supports?.[0];
        const plan = d?.prediction?.trade_plan;
        const dipZone = ac?.dip_zone || (s1?.price_range?.length >= 2 ? s1.price_range : (s1?.center_price ? [s1.center_price * 0.99, s1.center_price * 1.01] : null));
        const defP = ac?.defense_price ?? plan?.stop_loss ?? null;
        await toggleWatchlistStock({
            code,
            name: d?.name || code,
            group: ac ? "图谱低吸" : "观察跟踪",
            dip_zone: dipZone,
            defense_price: defP,
            pattern: ac?.primary_pattern || "",
            trigger_date: ac?.trigger_date || "",
        });
        syncStockWatchlistBtn(code);
    });
    onWatchlistChange(() => syncStockWatchlistBtn(store.currentStockCode));
    document.getElementById("layerChips")?.addEventListener("change", (e) => {
        layers.chips = e.target.checked;
        const chipsDom = document.getElementById("chipsChart");
        const container = document.getElementById("stockChartsContainer");
        if (chipsDom) {
            chipsDom.style.display = layers.chips ? "block" : "none";
        }
        container?.classList?.toggle?.("no-chips", !layers.chips);
        resizeCharts(["klineChart", "chipsChart"]);
    });

    document.querySelectorAll(".screener-tabs .sc-tab").forEach(tab => {
        tab.addEventListener("click", (e) => {
            document.querySelectorAll(".screener-tabs .sc-tab").forEach(t => t.classList.remove("active"));
            e.target.classList.add("active");
            store.currentScreenerStrategy = e.target.dataset.strategy;
            loadScreenerResults(store.currentScreenerStrategy);
        });
    });

    document.getElementById("screenerEnvBar")?.addEventListener("click", (e) => {
        const pick = e.target.closest("[data-pick-strategy]");
        if (pick) {
            const st = pick.dataset.pickStrategy;
            document.querySelector(`.screener-tabs .sc-tab[data-strategy="${st}"]`)?.click();
            return;
        }
        if (e.target.closest("[data-goto-resonance]")) {
            navigateToMacroSubView("resonance");
            if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
        }
    });

    document.getElementById("screenerGotoVsBtn")?.addEventListener("click", () => {
        navigateTo("volume_surge");
        if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
    });

    on("scan:state", () => {
        loadScreenerResults(store.currentScreenerStrategy);
    });

    on("resonance:updated", (d) => {
        if (mountedEl) renderScreenerEnvLink(d);
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = stockTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    getStockCharts();
    bindStockEvents();
    loadScreenerResults(store.currentScreenerStrategy);
    if (store.resonanceData) renderScreenerEnvLink(store.resonanceData);

    subscribeChannel("screener", () => {
        if (store.activeTab !== "stock" || store.selectedDate) return;
        loadScreenerResults(store.currentScreenerStrategy, { silent: true });
    });

    registerWorkspace("stock", () => {
        loadScreenerResults(store.currentScreenerStrategy, { silent: true });
        if (store.currentPeriod === "intraday_t" && !store.selectedDate && isCnTradingHoursNow()) {
            loadStockAnalysis(store.currentStockCode, "intraday_t", false, { force: true });
        }
    }, 25000, "stock:screener");

    return mountedEl;
}

export function onEnter(opts = {}) {
    syncStockOriginBar();
    const targetDate = opts?.date !== undefined ? opts.date : store.selectedDate;
    const loadedDate = store.currentStockData?.is_replay ? store.currentStockData.asof_date : null;
    const dateMismatch = (targetDate || null) !== (loadedDate || null);
    const targetCode = normalizeStockCode(opts.code || store.currentStockCode);
    const loadedCode = normalizeStockCode(store.currentStockData?.code || "");

    // 盘中实时时段首次进入默认直接展示 ⚡ 分时做T；历史回放或非盘中默认日K
    if (!userPickedPeriod) {
        if (!targetDate && isCnTradingHoursNow()) {
            store.currentPeriod = "intraday_t";
        } else if (store.currentPeriod === "intraday_t" && targetDate) {
            store.currentPeriod = "daily";
        }
    }

    const needReload = Boolean(
        !store.currentStockData
        || lastLoadFailed
        || targetCode !== loadedCode
        || dateMismatch
        || (store.currentPeriod !== "intraday_t" && lastLoadedPeriod !== store.currentPeriod)
        || store.currentPeriod === "intraday_t"
    );

    if (needReload) {
        loadStockAnalysis(targetCode, store.currentPeriod, targetCode !== loadedCode, {
            date: targetDate,
            meta: opts.meta || {},
        });
    } else {
        syncPeriodUi(store.currentPeriod);
        clearStockStatusBanner();
    }
    if (store.resonanceData) renderScreenerEnvLink(store.resonanceData);
    scheduleStockChartsResize();
}

export function onDateChange(date) {
    loadStockAnalysis(store.currentStockCode, store.currentPeriod, false, { date });
}

export function onLeave() {
    stockGuard.abort();
    smartMoneyGuard.abort();
    setStockLoadingMask(false);
}

export async function loadStockSmartMoney(code, dateStr = null, requestId = null, force = false) {
    const cleanCode = normalizeStockCode(code);
    const card = document.getElementById("stockSmartMoneyCard");
    if (card && (!store.currentStockData || normalizeStockCode(store.currentStockData.code) !== cleanCode)) {
        card.style.display = "none";
    }
    const { token: smToken, signal } = smartMoneyGuard.next();
    try {
        const qs = new URLSearchParams({ code: cleanCode });
        if (dateStr) qs.set("date", dateStr);
        if (force) qs.set("force", "true");
        const res = await fetch(`/api/stock/smart-money?${qs.toString()}`, signal ? { signal } : {});
        if (!res.ok) {
            if (card) card.style.display = "none";
            return;
        }
        const json = await res.json();
        if (!smartMoneyGuard.isLatest(smToken)) return;
        if (requestId !== null && !stockGuard.isLatest(requestId)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (json?.status === "success" && json.data) {
            const loadedCode = normalizeStockCode(store.currentStockData?.code || "");
            if (store.currentStockData && loadedCode === cleanCode) {
                store.currentStockData.smart_money = json.data;
                if (store.currentSubchart === "FLOW" && store.currentPeriod !== "intraday_t") {
                    renderKlineAndSubchart(store.currentStockData);
                }
            }
            renderSmartMoneyCard(json.data);
        }
    } catch (err) {
        if (isAbortError(err)) return;
        console.warn("Smart money load failed:", err);
        if (card) {
            card.style.display = "none";
        }
    }
}

export function renderSmartMoneyCard(sm) {
    const card = document.getElementById("stockSmartMoneyCard");
    if (!card) return;
    if (!sm || !sm.available) {
        card.style.display = "none";
        card.innerHTML = "";
        return;
    }
    const level = sm.alert_level || "neutral";
    const m = sm.metrics || {};
    const fmtWan = (v) => {
        if (v == null || !Number.isFinite(Number(v))) return "—";
        const n = Number(v);
        if (Math.abs(n) >= 10000) return `${(n / 10000).toFixed(2)}亿`;
        return `${n >= 0 ? "+" : ""}${n.toFixed(0)}万`;
    };
    const toneCls = (v) => (v == null ? "" : (Number(v) > 0 ? "up" : (Number(v) < 0 ? "down" : "")));
    const evidences = (sm.evidences || []).map(ev => `
        <div class="sm-ev-item tone-${escapeHtml(ev.tone || "neutral")}">
            <span class="sm-ev-dim">${escapeHtml(ev.dim || "")}</span>
            <span class="sm-ev-txt">${escapeHtml(ev.text || "")}</span>
        </div>
    `).join("");

    const lhbRows = (sm.lhb_records || []).slice(0, 3).map(r => `
        <div class="sm-lhb-row">
            <span>${escapeHtml(r.date || "")}</span>
            <span class="${Number(r.net_buy_wan || 0) >= 0 ? "up" : "down"}">机构净${Number(r.net_buy_wan || 0) >= 0 ? "买" : "卖"} ${fmtWan(r.net_buy_wan)}</span>
            <small>买${r.buy_times || 0}/卖${r.sell_times || 0}次</small>
        </div>
    `).join("");

    card.style.display = "block";
    card.className = `smart-money-card level-${escapeHtml(level)}`;
    card.innerHTML = `
        <div class="sm-head">
            <div class="sm-title-wrap">
                <span class="sm-badge level-${escapeHtml(level)}">${escapeHtml(sm.state_label || "资金均衡")}</span>
                <span class="sm-score">行为分 <b>${sm.score != null ? (Number(sm.score) >= 0 ? "+" : "") + Number(sm.score).toFixed(1) : "0.0"}</b></span>
                ${sm.is_replay && sm.asof_date ? `<span class="sm-replay-tag">⏪ 截至 ${escapeHtml(sm.asof_date)}</span>` : ""}
            </div>
            <span class="sm-sub-note">四维交叉验证（分档大单流 + 量价结构 + 龙虎榜机构 + 大宗交易）</span>
        </div>
        <div class="sm-headline">${escapeHtml(sm.headline || "")}</div>
        <div class="sm-action-hint">💡 应对提示：${escapeHtml(sm.action_hint || "")}</div>
        <div class="sm-metrics-grid">
            <div class="sm-metric"><span>今日主力净额</span><b class="${toneCls(m.main_net_1d_wan)}">${fmtWan(m.main_net_1d_wan)}</b></div>
            <div class="sm-metric"><span>5日主力累计</span><b class="${toneCls(m.main_net_5d_wan)}">${fmtWan(m.main_net_5d_wan)} (${m.main_ratio_5d_pct != null ? Number(m.main_ratio_5d_pct).toFixed(2) + "%" : "—"})</b></div>
            <div class="sm-metric"><span>20日主力累计</span><b class="${toneCls(m.main_net_20d_wan)}">${fmtWan(m.main_net_20d_wan)}</b></div>
            <div class="sm-metric"><span>5日散户小单</span><b class="${toneCls(m.retail_net_5d_wan)}">${fmtWan(m.retail_net_5d_wan)}</b></div>
            <div class="sm-metric"><span>30日龙虎榜机构</span><b class="${toneCls(m.lhb_org_net_30d_wan)}">${fmtWan(m.lhb_org_net_30d_wan)}</b></div>
            <div class="sm-metric"><span>120日价格位置</span><b>${m.pos_120_pct != null ? Number(m.pos_120_pct).toFixed(0) + "%" : "—"}</b></div>
        </div>
        ${evidences ? `<div class="sm-evidences">${evidences}</div>` : ""}
        ${lhbRows ? `<div class="sm-lhb-box"><div class="sm-lhb-tit">🏛️ 近30日官方龙虎榜「机构专用」席位明细</div>${lhbRows}</div>` : ""}
        <div class="sm-disclaimer">${escapeHtml(sm.disclaimer || "")}</div>
    `;
}

