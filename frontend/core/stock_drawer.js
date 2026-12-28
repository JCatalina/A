/**
 * 全局右侧宽幅「👁 个股速览抽屉」组件
 * 复用 /api/stock/analysis + 客户端缓存与共享 K 线标注逻辑，实现零跳转快速看图、加自选与一键进入完整看板
 */
import { escapeHtml, formatCodeBadge } from "./format.js";
import { getOrInitChart, disposeChart } from "./charts.js";
import { createAbortableGuard, isAbortError } from "./api.js";
import { normalizeStockCode, resolveStockName, resolveStockIndustry, rememberStockName } from "./stock_meta.js";
import { fetchStockAnalysisCached, peekStockAnalysisCache, buildStockKlineMarkings } from "./stock_analysis_cache.js";
import { buildWaveChartOverlays, renderWaveBannerHtml } from "./wave_chart.js";
import { isCnTradingHoursNow, fetchIntradayT, renderIntradayTChart } from "./intraday_t_chart.js";
import { store, on, navigateToStock } from "./store.js";
import { toggleWatchlistStock, isInWatchlist, onWatchlistChange, toggleWatchlistDrawer } from "./watchlist.js";

const drawerGuard = createAbortableGuard();
let drawerOpen = false;
let drawerCode = "";
let drawerMeta = {};
let drawerPeriod = "daily";
let drawerWave = false;
let drawerData = null;
let drawerBound = false;

function ensureQuickDrawerDom() {
    if (typeof document === "undefined" || !document.body) return;
    if (!document.getElementById("stockQuickMask")) {
        const mask = document.createElement("div");
        mask.id = "stockQuickMask";
        mask.className = "sqd-mask";
        mask.style.display = "none";
        mask.addEventListener("click", () => closeStockQuickDrawer());
        document.body.appendChild(mask);
    }
    if (!document.getElementById("stockQuickDrawer")) {
        const aside = document.createElement("aside");
        aside.id = "stockQuickDrawer";
        aside.className = "sqd-drawer";
        aside.style.display = "none";
        aside.setAttribute("role", "dialog");
        aside.setAttribute("aria-label", "个股K线速览");
        aside.innerHTML = `
            <div class="sqd-head">
                <div class="sqd-title-wrap">
                    <div class="sqd-name-row">
                        <h3 id="sqdTitle">加载中...</h3>
                        <span class="sqd-code-badge" id="sqdCodeBadge">--</span>
                        <span class="sqd-ind-badge" id="sqdIndustryBadge">--</span>
                        <span class="sqd-atlas-badge" id="sqdAtlasBadge" style="display:none;"></span>
                    </div>
                    <div class="sqd-price-row">
                        <strong class="sqd-price" id="sqdPrice">--</strong>
                        <span class="sqd-chg" id="sqdChg">--%</span>
                        <span class="sqd-score-pill" id="sqdScorePill">规则评分 --</span>
                        <span class="sqd-date-note" id="sqdDateNote"></span>
                    </div>
                </div>
                <div class="sqd-actions">
                    <button type="button" class="wl-star-btn" id="sqdWatchlistBtn" title="加入或移出个人自选盯盘">⭐ 加自选</button>
                    <button type="button" class="sqd-goto-btn" id="sqdGotoFullBtn">进入完整看板 →</button>
                    <button type="button" class="sqd-close-btn" id="sqdCloseBtn" title="关闭 (ESC)">✕</button>
                </div>
            </div>
            <div class="sqd-toolbar">
                <div class="sqd-period-group" id="sqdPeriodGroup">
                    <button type="button" class="sqd-ptab active" data-sqd-period="daily">日K线</button>
                    <button type="button" class="sqd-ptab" data-sqd-period="weekly">周K线</button>
                    <button type="button" class="sqd-ptab" data-sqd-period="intraday_t">⚡ 分时做T</button>
                    <button type="button" class="sqd-ptab sqd-wave-btn" id="sqdWaveToggleBtn" title="点击展开或收起波浪ABC结构与点位">🌊 波浪ABC</button>
                </div>
                <div class="sqd-legend-tip">
                    <span class="sqd-lg s">🟢 支撑带</span>
                    <span class="sqd-lg r">🔴 压力带</span>
                    <span class="sqd-lg bbi">━ BBI多空线</span>
                    <span class="sqd-lg def" id="sqdAtlasLegend" style="display:none;">🟠 图谱低吸/防守</span>
                </div>
            </div>
            <div class="sqd-chart-wrap">
                <div class="sqd-loading" id="sqdLoading" style="display:none;">正在同步 K 线与多维结构位...</div>
                <div class="sqd-chart" id="sqdKlineChart"></div>
            </div>
            <div class="wave-detail-banner sqd-wave-banner" id="sqdWaveBanner" style="display:none;"></div>
            <div class="sqd-summary-grid" id="sqdSummaryGrid"></div>
            <div class="sqd-plan-box" id="sqdPlanBox"></div>
        `;
        document.body.appendChild(aside);
    }
}

function syncQuickWatchlistBtn() {
    const btn = document.getElementById("sqdWatchlistBtn");
    if (!btn || !drawerCode) return;
    const saved = isInWatchlist(drawerCode);
    btn.classList.toggle("active", saved);
    btn.textContent = saved ? "★ 已自选" : "⭐ 加自选";
}

function renderQuickChart(data) {
    const el = document.getElementById("sqdKlineChart");
    if (!el || !data?.kline_chart_data?.length) return;
    const chart = getOrInitChart(el);
    if (!chart) return;

    const rawK = data.kline_chart_data;
    const dates = rawK.map(item => item.date);
    const kValues = rawK.map(item => [item.open, item.close, item.low, item.high]);
    const ma5 = rawK.map(item => item.ma5);
    const ma20 = rawK.map(item => item.ma20);
    const ma60 = rawK.map(item => item.ma60);
    const bbiLine = rawK.map(item => item.bbi);
    const { markLines, markAreas, markPoints } = buildStockKlineMarkings(
        data,
        drawerPeriod,
        { support: true, resistance: true, atlas: true }
    );
    const waveBanner = document.getElementById("sqdWaveBanner");
    let waveOverlays = { series: [], markLines: [], markPoints: [] };
    if (drawerWave && drawerPeriod !== "intraday_t") {
        waveOverlays = buildWaveChartOverlays(data.wave_data, dates, { compact: true });
        markLines.push(...waveOverlays.markLines);
        markPoints.push(...waveOverlays.markPoints);
        if (waveBanner) {
            waveBanner.innerHTML = renderWaveBannerHtml(data.wave_data, { compact: true });
            waveBanner.style.display = "block";
        }
    } else if (waveBanner) {
        waveBanner.style.display = "none";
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
            textStyle: { color: "#0f172a", fontSize: 12 },
        },
        axisPointer: { link: [{ xAxisIndex: "all" }] },
        grid: [
            { left: 16, right: 48, top: 20, height: "64%" },
            { left: 16, right: 48, top: "74%", height: "18%" },
        ],
        xAxis: [
            { type: "category", data: dates, boundaryGap: true, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { show: false } },
            { type: "category", gridIndex: 1, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { color: "#64748b", fontSize: 10 } },
        ],
        yAxis: [
            { scale: true, position: "right", axisLabel: { color: "#64748b", fontSize: 11 }, splitLine: { lineStyle: { color: "#f1f5f9" } } },
            { gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, splitLine: { lineStyle: { color: "#f8fafc" } } },
        ],
        dataZoom: [{ type: "inside", xAxisIndex: [0, 1], start: 35, end: 100 }],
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
            { name: "MA5", type: "line", data: ma5, smooth: true, showSymbol: false, lineStyle: { color: "#2563eb", width: 1.4 } },
            { name: "MA20", type: "line", data: ma20, smooth: true, showSymbol: false, lineStyle: { color: "#d97706", width: 1.4 } },
            { name: "MA60", type: "line", data: ma60, smooth: true, showSymbol: false, lineStyle: { color: "#7c3aed", width: 1.3 } },
            { name: "BBI", type: "line", data: bbiLine, smooth: true, showSymbol: false, lineStyle: { color: "#ec4899", width: 1.8 } },
            ...(drawerWave ? waveOverlays.series : []),
            {
                name: "成交量",
                type: "bar",
                xAxisIndex: 1,
                yAxisIndex: 1,
                data: rawK.map((k) => ({
                    value: k.volume,
                    itemStyle: { color: k.close >= k.open ? "#e11d48" : "#059669", opacity: 0.78 },
                })),
            },
        ],
    };
    chart.setOption(option, true);
}

function renderQuickBody(data) {
    if (!data || typeof data !== "object") return;
    const setText = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    const code = normalizeStockCode(data.code || drawerCode);
    const resolvedName = resolveStockName(code, data.name || drawerMeta?.name || "");
    if (resolvedName) rememberStockName(code, resolvedName, data.industry || drawerMeta?.industry || "");
    setText("sqdTitle", resolvedName || `代码 ${code}`);
    setText("sqdCodeBadge", formatCodeBadge(code));
    const indBase = resolveStockIndustry(code, data.industry || drawerMeta?.industry || "") || "主板";
    setText("sqdIndustryBadge", data.is_replay && data.asof_date ? `⏪ 回放 ${data.asof_date} · ${indBase}` : indBase);

    const price = Number(data.price);
    const chg = Number(data.change_pct);
    const isUp = Number.isFinite(chg) && chg >= 0;
    const priceEl = document.getElementById("sqdPrice");
    if (priceEl) {
        priceEl.textContent = Number.isFinite(price) ? price.toFixed(2) : "--";
        priceEl.style.color = isUp ? "#e11d48" : "#059669";
    }
    const chgEl = document.getElementById("sqdChg");
    if (chgEl) {
        chgEl.textContent = Number.isFinite(chg) ? `${isUp ? "+" : ""}${chg.toFixed(2)}%` : "--%";
        chgEl.className = `sqd-chg ${isUp ? "up" : "down"}`;
    }

    const pred = data.prediction || {};
    const score = pred.bullish_score ?? pred.bullish_probability;
    setText("sqdScorePill", Number.isFinite(score) ? `规则评分 ${Number(score).toFixed(1)} 分` : "规则评分 --");
    setText("sqdDateNote", data.asof_date ? `截至 ${data.asof_date}` : "");

    const ac = data.atlas_context;
    const atlasBadge = document.getElementById("sqdAtlasBadge");
    const atlasLegend = document.getElementById("sqdAtlasLegend");
    if (atlasBadge) {
        if (ac && (ac.in_watchlist || ac.in_picks)) {
            const txt = [ac.primary_label || ac.primary_pattern || "图谱", ac.zone_label || (ac.in_picks ? "当期共振" : "")].filter(Boolean).join(" · ");
            atlasBadge.textContent = `🧭 ${txt}`;
            atlasBadge.style.display = "inline-flex";
        } else {
            atlasBadge.style.display = "none";
        }
    }
    if (atlasLegend) atlasLegend.style.display = ac ? "inline-flex" : "none";

    const levels = data.clustered_levels || {};
    const s1 = levels.supports?.[0];
    const r1 = levels.resistances?.[0];
    const dipStr = Array.isArray(ac?.dip_zone) && ac.dip_zone.length === 2
        ? `${Number(ac.dip_zone[0]).toFixed(2)} ~ ${Number(ac.dip_zone[1]).toFixed(2)}`
        : (s1?.price_range?.length === 2 ? `${Number(s1.price_range[0]).toFixed(2)} ~ ${Number(s1.price_range[1]).toFixed(2)}` : "--");
    const defVal = ac?.defense_price ?? pred.trade_plan?.stop_loss;
    const sumGrid = document.getElementById("sqdSummaryGrid");
    if (sumGrid) {
        sumGrid.innerHTML = `
            <div class="sqd-stat-card">
                <span class="sqd-st-lbl">🎯 ${ac ? "图谱分歧低吸区" : "近端强支撑带 (S1)"}</span>
                <strong class="sqd-st-val">${escapeHtml(dipStr)}</strong>
            </div>
            <div class="sqd-stat-card">
                <span class="sqd-st-lbl">🛡️ ${ac?.defense_price != null ? "图谱结构防守" : "交易计划止损"}</span>
                <strong class="sqd-st-val warn">${defVal != null && Number.isFinite(Number(defVal)) ? Number(defVal).toFixed(2) : "--"}</strong>
            </div>
            <div class="sqd-stat-card">
                <span class="sqd-st-lbl">🟢 强支撑 S1</span>
                <strong class="sqd-st-val up-s">${s1 ? `${s1.center_price.toFixed(2)} (⭐${s1.stars})` : "--"}</strong>
            </div>
            <div class="sqd-stat-card">
                <span class="sqd-st-lbl">🔴 强压力 R1</span>
                <strong class="sqd-st-val up-r">${r1 ? `${r1.center_price.toFixed(2)} (⭐${r1.stars})` : "--"}</strong>
            </div>
        `;
    }

    const planBox = document.getElementById("sqdPlanBox");
    if (planBox) {
        const plan = pred.trade_plan || {};
        const hint = ac?.entry_hint || plan.action_summary || pred.signal_action || "可进入完整看板查看筹码分布、五维因子与多周期诊断。";
        planBox.innerHTML = `
            <div class="sqd-plan-title">${escapeHtml(pred.signal_title || "结构速览提示")}</div>
            <p class="sqd-plan-desc">${escapeHtml(hint)}</p>
        `;
    }

    syncQuickWatchlistBtn();
    if (!data._skipChart) {
        setTimeout(() => renderQuickChart(data), 30);
    }
}

function renderQuickIntradayT(tData, dailyData) {
    const waveBanner = document.getElementById("sqdWaveBanner");
    if (waveBanner) waveBanner.style.display = "none";
    if (dailyData) {
        renderQuickBody({ ...dailyData, _skipChart: true });
    }
    const sumGrid = document.getElementById("sqdSummaryGrid");
    const planBox = document.getElementById("sqdPlanBox");
    const env = tData?.environment || {};
    const bm = tData?.benchmark || {};
    if (tData?.available) {
        if (sumGrid) {
            const bias = Number(env.current_bias_pct ?? 0);
            const rs = Number(bm.rs_diff_pct ?? 0);
            sumGrid.innerHTML = `
                <div class="sqd-stat-card">
                    <span class="sqd-st-lbl">⚡ 做T环境闸门</span>
                    <strong class="sqd-st-val">${escapeHtml(env.label || "--")}</strong>
                </div>
                <div class="sqd-stat-card">
                    <span class="sqd-st-lbl">🧭 ${escapeHtml(bm.name || "大盘")}联动</span>
                    <strong class="sqd-st-val">${escapeHtml(bm.sync_label || "--")} (${rs >= 0 ? "+" : ""}${rs.toFixed(2)}%)</strong>
                </div>
                <div class="sqd-stat-card">
                    <span class="sqd-st-lbl">⚖️ 均价线乖离</span>
                    <strong class="sqd-st-val ${bias >= 0 ? "up-r" : "up-s"}">${bias >= 0 ? "+" : ""}${bias.toFixed(2)}% (±${env.bias_thr_pct ?? "--"}%)</strong>
                </div>
                <div class="sqd-stat-card">
                    <span class="sqd-st-lbl">📊 日内振幅 / 触发</span>
                    <strong class="sqd-st-val">${env.amplitude_pct ?? "--"}% / ${(tData.signals || []).length}点</strong>
                </div>
            `;
        }
        if (planBox) {
            const lastSig = (tData.signals || []).slice(-1)[0];
            const tip = lastSig
                ? `最近信号 [${lastSig.time}] ${lastSig.label} @ ${Number(lastSig.price).toFixed(2)}：${lastSig.reason}`
                : (env.desc || "当前暂未触发达到阈值与右侧拐头的做T信号。");
            planBox.innerHTML = `
                <div class="sqd-plan-title">${escapeHtml(env.label || "分时做T作战诊断")}</div>
                <p class="sqd-plan-desc">${escapeHtml(tip)}</p>
            `;
        }
    } else if (planBox) {
        planBox.innerHTML = `<div class="sqd-plan-title">分时做T提示</div><p class="sqd-plan-desc">${escapeHtml(tData?.message || "暂无可用分时数据。")}</p>`;
    }
    const el = document.getElementById("sqdKlineChart");
    if (el) {
        const chart = getOrInitChart(el);
        if (chart) setTimeout(() => renderIntradayTChart(chart, tData, { compact: true }), 30);
    }
}

function resetQuickDrawerForTransition(cleanCode, meta = {}) {
    const setText = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    const knownName = resolveStockName(cleanCode, meta?.name || "");
    const knownInd = resolveStockIndustry(cleanCode, meta?.industry || "");
    setText("sqdTitle", knownName || `代码 ${cleanCode}`);
    setText("sqdCodeBadge", formatCodeBadge(cleanCode));
    setText("sqdIndustryBadge", knownInd || (knownName ? "同步中…" : "名称同步中…"));
    const priceEl = document.getElementById("sqdPrice");
    if (priceEl) { priceEl.textContent = "--"; priceEl.style.color = "#64748b"; }
    const chgEl = document.getElementById("sqdChg");
    if (chgEl) { chgEl.textContent = "--%"; chgEl.className = "sqd-chg"; }
    setText("sqdScorePill", "规则评分 --");
    setText("sqdDateNote", "");
    const atlasBadge = document.getElementById("sqdAtlasBadge");
    if (atlasBadge) atlasBadge.style.display = "none";
    const waveBanner = document.getElementById("sqdWaveBanner");
    if (waveBanner) waveBanner.style.display = "none";
    const sumGrid = document.getElementById("sqdSummaryGrid");
    if (sumGrid) sumGrid.innerHTML = "";
    const planBox = document.getElementById("sqdPlanBox");
    if (planBox) planBox.innerHTML = `<div class="sqd-plan-title">同步中...</div><p class="sqd-plan-desc">正在拉取 ${escapeHtml(knownName || cleanCode)} 行情与结构位...</p>`;
    const chartEl = document.getElementById("sqdKlineChart");
    if (chartEl) {
        const inst = getOrInitChart(chartEl);
        inst?.clear?.();
    }
}

async function loadQuickDrawerData() {
    if (!drawerCode) return;
    const { token: reqId, signal } = drawerGuard.next();
    const dateStr = store.selectedDate;
    const loadingEl = document.getElementById("sqdLoading");
    if (loadingEl) loadingEl.style.display = "flex";
    try {
        if (drawerPeriod === "intraday_t") {
            const [tData, dailyData] = await Promise.all([
                fetchIntradayT(drawerCode, dateStr, { signal }).catch(e => {
                    if (isAbortError(e)) throw e;
                    return { available: false, message: e?.message || "分时加载失败" };
                }),
                (drawerData && normalizeStockCode(drawerData.code) === drawerCode && ((drawerData.is_replay ? drawerData.asof_date : null) || null) === (dateStr || null))
                    ? Promise.resolve(drawerData)
                    : fetchStockAnalysisCached(drawerCode, "daily", dateStr, { signal }).catch(() => null),
            ]);
            if (!drawerGuard.isLatest(reqId) || !drawerOpen) return;
            if (dailyData && normalizeStockCode(dailyData.code) === drawerCode) drawerData = dailyData;
            renderQuickIntradayT(tData, dailyData);
            return;
        }
        const cached = peekStockAnalysisCache(drawerCode, drawerPeriod, dateStr);
        const data = cached || await fetchStockAnalysisCached(drawerCode, drawerPeriod, dateStr, { signal });
        if (!drawerGuard.isLatest(reqId) || !drawerOpen) return;
        drawerData = data;
        renderQuickBody(data);
    } catch (err) {
        if (isAbortError(err)) return;
        if (!drawerGuard.isLatest(reqId) || !drawerOpen) return;
        const planBox = document.getElementById("sqdPlanBox");
        if (planBox) {
            planBox.innerHTML = `<div class="sqd-plan-title">暂未能加载个股数据</div><p class="sqd-plan-desc">${escapeHtml(err?.message || "请检查股票代码或点击「进入完整看板 →」重试。")}</p>`;
        }
    } finally {
        if (drawerGuard.isLatest(reqId) && loadingEl) {
            loadingEl.style.display = "none";
        }
    }
}

export function openStockQuickDrawer(code, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return;
    ensureQuickDrawerDom();
    toggleWatchlistDrawer(false);

    if (opts?.name || opts?.industry) {
        rememberStockName(cleanCode, opts.name || "", opts.industry || "");
    }
    const prevSame = drawerData && normalizeStockCode(drawerData.code) === cleanCode;
    drawerCode = cleanCode;
    drawerMeta = { name: opts?.name || "", industry: opts?.industry || "" };
    drawerPeriod = opts.period || ((!store.selectedDate && isCnTradingHoursNow()) ? "intraday_t" : "daily");
    drawerOpen = true;
    store.stockQuickCode = cleanCode;

    document.querySelectorAll("#sqdPeriodGroup .sqd-ptab[data-sqd-period]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.sqdPeriod === drawerPeriod);
    });
    const waveToggleBtn = document.getElementById("sqdWaveToggleBtn");
    if (waveToggleBtn) {
        waveToggleBtn.classList.toggle("active", drawerWave);
        waveToggleBtn.style.display = drawerPeriod === "intraday_t" ? "none" : "inline-flex";
    }

    const mask = document.getElementById("stockQuickMask");
    const drawer = document.getElementById("stockQuickDrawer");
    if (mask) mask.style.display = "block";
    if (drawer) drawer.style.display = "flex";

    if (!prevSame) {
        drawerData = null;
        resetQuickDrawerForTransition(cleanCode, drawerMeta);
    }
    syncQuickWatchlistBtn();
    loadQuickDrawerData();
}

export function closeStockQuickDrawer() {
    if (!drawerOpen) return;
    drawerOpen = false;
    drawerGuard.abort();
    store.stockQuickCode = null;
    const mask = document.getElementById("stockQuickMask");
    const drawer = document.getElementById("stockQuickDrawer");
    if (mask) mask.style.display = "none";
    if (drawer) drawer.style.display = "none";
    const chartEl = document.getElementById("sqdKlineChart");
    if (chartEl) disposeChart(chartEl);
}

export function isStockQuickDrawerOpen() {
    return drawerOpen;
}

export function initStockQuickDrawer() {
    if (drawerBound) return;
    drawerBound = true;
    ensureQuickDrawerDom();

    on("stock:quick-view", ({ code, opts } = {}) => {
        if (code) openStockQuickDrawer(code, opts);
    });

    onWatchlistChange(() => {
        if (drawerOpen) syncQuickWatchlistBtn();
    });

    if (typeof document !== "undefined") {
        document.getElementById("sqdCloseBtn")?.addEventListener("click", () => closeStockQuickDrawer());
        document.getElementById("sqdGotoFullBtn")?.addEventListener("click", () => {
            const target = drawerCode;
            const meta = {
                name: resolveStockName(target, drawerData?.name || drawerMeta?.name || ""),
                industry: resolveStockIndustry(target, drawerData?.industry || drawerMeta?.industry || ""),
            };
            closeStockQuickDrawer();
            if (target) navigateToStock(target, meta);
        });
        document.getElementById("sqdPeriodGroup")?.addEventListener("click", (e) => {
            const waveBtn = e.target.closest?.("#sqdWaveToggleBtn");
            if (waveBtn) {
                drawerWave = !drawerWave;
                waveBtn.classList.toggle("active", drawerWave);
                if (drawerData && drawerPeriod !== "intraday_t") renderQuickChart(drawerData);
                return;
            }
            const btn = e.target.closest?.("[data-sqd-period]");
            if (!btn) return;
            const nextP = btn.dataset.sqdPeriod || "daily";
            if (nextP === drawerPeriod) return;
            drawerPeriod = nextP;
            document.querySelectorAll("#sqdPeriodGroup .sqd-ptab[data-sqd-period]").forEach(b => b.classList.toggle("active", b === btn));
            const wb = document.getElementById("sqdWaveToggleBtn");
            if (wb) wb.style.display = drawerPeriod === "intraday_t" ? "none" : "inline-flex";
            loadQuickDrawerData();
        });
        document.getElementById("sqdWatchlistBtn")?.addEventListener("click", async () => {
            if (!drawerCode) return;
            const d = drawerData;
            const ac = d?.atlas_context;
            const s1 = d?.clustered_levels?.supports?.[0];
            const plan = d?.prediction?.trade_plan;
            const dipZone = ac?.dip_zone || (s1?.price_range?.length >= 2 ? s1.price_range : (s1?.center_price ? [s1.center_price * 0.99, s1.center_price * 1.01] : null));
            const defP = ac?.defense_price ?? plan?.stop_loss ?? null;
            await toggleWatchlistStock({
                code: drawerCode,
                name: d?.name || drawerCode,
                group: ac ? "图谱低吸" : "观察跟踪",
                dip_zone: dipZone,
                defense_price: defP,
                pattern: ac?.primary_pattern || "",
                trigger_date: ac?.trigger_date || "",
            });
            syncQuickWatchlistBtn();
        });
    }

    if (typeof window !== "undefined") {
        window.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && drawerOpen) {
                closeStockQuickDrawer();
            }
        });
    }
}

