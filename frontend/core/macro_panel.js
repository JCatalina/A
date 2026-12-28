/**
 * A股 / 美股共用大盘多周期研判渲染与交互基座
 */
import { escapeHtml } from "./format.js";
import { isAbortError } from "./api.js";
import { store } from "./store.js";
import { getOrInitChart } from "./charts.js";
import { buildWaveChartOverlays, renderWaveBannerHtml } from "./wave_chart.js";

/**
 * 载入大盘指数多周期深度研判数据
 */
const _inFlightMacro = new Map();
const _panelAbortCtrls = new Map();

export function abortMacroPanelRequest(panel) {
    if (!panel?.key) return;
    const ctrl = _panelAbortCtrls.get(panel.key);
    if (ctrl) {
        try { ctrl.abort(); } catch (_) {}
        _panelAbortCtrls.delete(panel.key);
    }
}

export async function loadMacroIndexAnalysis(symbol, opts = {}) {
    const panel = opts.panel;
    if (!panel) return;
    const silent = !!opts.silent;
    const dateStr = panel.supportsReplay
        ? (opts.date !== undefined ? opts.date : store.selectedDate)
        : null;
    if (silent && dateStr) return;
    if (silent && panel.pollPending) return;
    const cacheKey = dateStr ? `${symbol}:${dateStr}` : symbol;
    const reqKey = `${panel.key}:${cacheKey}:${panel.scale}`;
    if (_inFlightMacro.has(reqKey)) return _inFlightMacro.get(reqKey);
    if (silent) panel.pollPending = true;

    let ctrl = null;
    if (!silent && typeof AbortController === "function") {
        abortMacroPanelRequest(panel);
        ctrl = new AbortController();
        _panelAbortCtrls.set(panel.key, ctrl);
    }

    const task = (async () => {
    try {
        if (!silent && panel.cache[cacheKey]) {
            const cached = panel.cache[cacheKey];
            const cachedSig = `${symbol}|${dateStr || ""}|${panel.scale}|${cached.update_time || ""}|${cached.current_price ?? ""}`;
            if (panel._lastRenderSig !== cachedSig) {
                renderMacroAnalysis(cached, panel);
                panel._lastRenderSig = cachedSig;
            }
        }

        const qs = new URLSearchParams({ symbol, scale: panel.scale });
        if (dateStr) qs.set("date", dateStr);
        const fetchOpts = ctrl ? { signal: ctrl.signal } : {};
        const res = await fetch(`${panel.api}?${qs.toString()}`, fetchOpts);
        const json = await res.json();
        if (json.status !== "success" || !json.data) {
            if (!silent && !panel.cache[cacheKey]) console.warn("未能获取指数研判数据", panel.key, symbol);
            return;
        }
        panel.cache[cacheKey] = json.data;
        const activeDate = panel.supportsReplay ? (store.selectedDate || null) : null;
        if (activeDate !== (dateStr || null)) return;
        const nextSig = `${symbol}|${dateStr || ""}|${panel.scale}|${json.data.update_time || ""}|${json.data.current_price ?? ""}`;
        if (symbol === panel.symbol && (!silent || nextSig !== panel._lastRenderSig)) {
            if (nextSig !== panel._lastRenderSig) {
                renderMacroAnalysis(json.data, panel);
                panel._lastRenderSig = nextSig;
            }
            panel.renderedUpdateTime = json.data.update_time || "";
        }
    } catch (e) {
        if (isAbortError(e)) return;
        console.error("Error loading macro index analysis", panel.key, e);
    } finally {
        if (silent) panel.pollPending = false;
        if (ctrl && _panelAbortCtrls.get(panel.key) === ctrl) {
            _panelAbortCtrls.delete(panel.key);
        }
        _inFlightMacro.delete(reqKey);
    }
    })();
    _inFlightMacro.set(reqKey, task);
    return task;
}

export function renderMacroAnalysis(data, panel) {
    if (!panel || !data) return;
    panel.data = data;
    renderMacroHeader(data, panel);
    renderMacroConclusion(data.conclusion, panel);
    renderMacroLevels(data.clustered_levels, panel);
    renderPeriodsQuad(data.periods, panel);

    const kData = (data.all_kline_data && data.all_kline_data[panel.scale])
        ? data.all_kline_data[panel.scale]
        : data.kline_data;
    renderMacroKlineChart(kData, data.clustered_levels, panel);
    setTimeout(() => panel.chartInst?.resize(), 80);
}

export function renderMacroHeader(data, panel) {
    const ids = panel.ids;
    const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.innerText = txt; };
    setText(ids.name, data.name);
    setText(ids.price, Number(data.current_price).toFixed(2));

    const isUp = data.change_pct >= 0;
    const chgEl = document.getElementById(ids.chg);
    if (chgEl) {
        chgEl.innerText = `${isUp ? "+" : ""}${Number(data.change_pct).toFixed(2)}%`;
        chgEl.style.background = isUp ? "rgba(225, 29, 72, 0.12)" : "rgba(5, 150, 105, 0.12)";
        chgEl.style.color = isUp ? "#e11d48" : "#059669";
    }

    setText(ids.desc, data.desc);

    const updateMetaEl = document.getElementById(ids.updateMeta);
    if (updateMetaEl) {
        const quoteTime = data.quote_time && data.quote_time !== "--"
            ? ` · 行情源报价: <strong style="color:#0f172a; font-family:var(--font-mono);">${escapeHtml(data.quote_time)}</strong>`
            : "";
        const updateTime = escapeHtml(String(data.update_time || new Date().toLocaleString()));
        const statusPrefix = data.is_replay
            ? `<span style="color:#d97706; font-weight:700;">⏪ 历史收盘回放 (${escapeHtml(data.asof_date || "")})</span>`
            : `<span style="color:var(--neon-green)">🟢 实时行情已直连</span>`;
        updateMetaEl.innerHTML = `${statusPrefix} · 最新数据时间: <strong style="color:#0f172a; font-family:var(--font-mono);">${updateTime}</strong>${quoteTime}`;
    }
}

export function renderMacroConclusion(conclusion, panel) {
    if (!conclusion) return;
    const ids = panel.ids;

    const opMain = document.getElementById(ids.opMain);
    const opDesc = document.getElementById(ids.opDesc);
    const opPos = document.getElementById(ids.opPos);

    if (opMain) {
        opMain.innerText = conclusion.op_license || "大方向不明，先观望";
        opMain.style.color = conclusion.op_color || "var(--neon-gold)";
    }
    if (opDesc) opDesc.innerText = conclusion.op_license_desc || "";
    if (opPos) opPos.innerText = conclusion.suggested_pos || "30% ~ 50%";

    const fallbackTitles = ["中期大级别方向", "当前时点节奏", "相较上一收盘", "下一步等待与防守"];
    [conclusion.macro_direction, conclusion.short_term_timing,
    conclusion.compare_prev, conclusion.next_step].forEach((point, i) => {
        const p = point || {};
        const tEl = document.getElementById(ids.pointTitles[i]);
        const cEl = document.getElementById(ids.pointContents[i]);
        if (tEl) tEl.innerText = p.title || fallbackTitles[i];
        if (cEl) cEl.innerText = p.content || "";
    });
}

export function renderMacroLevels(levels, panel) {
    if (!levels) return;

    const sContainer = document.getElementById(panel.ids.supports);
    const rContainer = document.getElementById(panel.ids.resistances);

    const supports = levels.supports || [];
    const resistances = levels.resistances || [];

    if (sContainer) {
        sContainer.innerHTML = supports.length === 0 ? '<div style="color:#64748b; font-size:12px;">暂无密集支撑带</div>' : supports.slice(0, 3).map(s => `
            <div class="macro-lvl-row">
                <span class="macro-lvl-tag" style="color: var(--neon-green);">${escapeHtml(s.label)} [${s.price_range[0]} - ${s.price_range[1]}]</span>
                <span class="macro-lvl-price" style="color: var(--neon-green);">${s.center_price.toFixed(2)}点 (${"⭐".repeat(s.stars)})</span>
                <span class="macro-lvl-src">${s.sources.slice(0, 2).map(escapeHtml).join(" · ")}</span>
            </div>
        `).join("");
    }

    if (rContainer) {
        rContainer.innerHTML = resistances.length === 0 ? '<div style="color:#64748b; font-size:12px;">上方暂无强阻力压制</div>' : resistances.slice(0, 3).map(r => `
            <div class="macro-lvl-row">
                <span class="macro-lvl-tag" style="color: var(--neon-red);">${escapeHtml(r.label)} [${r.price_range[0]} - ${r.price_range[1]}]</span>
                <span class="macro-lvl-price" style="color: var(--neon-red);">${r.center_price.toFixed(2)}点 (${"⭐".repeat(r.stars)})</span>
                <span class="macro-lvl-src">${r.sources.slice(0, 2).map(escapeHtml).join(" · ")}</span>
            </div>
        `).join("");
    }
}

export function renderPeriodsQuad(periods, panel) {
    const grid = document.getElementById(panel.ids.periodsGrid);
    if (!grid || !periods) return;

    grid.innerHTML = periods.map(p => `
        <div class="period-quad-card">
            <div class="p-card-header">
                <span class="p-card-title">${escapeHtml(p.period_name)}</span>
                <span class="p-card-badge" style="color: ${p.status_color}; border-color: ${p.status_color}; background: ${p.status_color}15;">
                    ${escapeHtml(p.status_tag)}
                </span>
            </div>

            <div class="p-metrics-trio">
                <div class="p-metric-item">
                    <span class="pm-lbl">反弹条件</span>
                    <span class="pm-val">${escapeHtml(p.rebound_cond)}</span>
                </div>
                <div class="p-metric-item">
                    <span class="pm-lbl">回调风险</span>
                    <span class="pm-val">${escapeHtml(p.pullback_risk)}</span>
                </div>
                <div class="p-metric-item">
                    <span class="pm-lbl">方向分 G</span>
                    <span class="pm-val direction">${p.direction_score}</span>
                </div>
            </div>

            <div class="p-slope-row">
                <span>斜率: <strong class="p-slope-val">${escapeHtml(p.slope_text)}</strong></span>
                <span>量比: <strong class="p-vol-val">${p.volume_ratio}</strong></span>
            </div>

            <div class="p-tech-desc">
                <div style="font-size: 10px; color: var(--color-text-dim); margin-bottom: 2px;">时间: ${escapeHtml(p.last_time)}${p.in_progress ? ' · <span style="color: var(--neon-gold); font-weight: 700;">周期进行中</span>' : ""}</div>
                <div>${escapeHtml(p.status_desc)}</div>
            </div>

            <div class="p-understanding-box">
                <span class="pu-title">💡 本周期怎么理解</span>
                <p class="pu-text">${escapeHtml(p.understanding)}</p>
            </div>
        </div>
    `).join("");
}

export function renderMacroKlineChart(klineData, levels, panel) {
    const macroKlineDom = document.getElementById(panel.ids.chartDom);
    if (!macroKlineDom) return;

    const chartInst = panel.chartInst || getOrInitChart(macroKlineDom);
    if (!chartInst) return;
    panel.chartInst = chartInst;

    const scaleNameMap = panel.scaleNames;
    const chartTitleEl = document.querySelector(panel.chartTitleSel);
    if (chartTitleEl) {
        const curScaleName = scaleNameMap[panel.scale] || "日K线";
        chartTitleEl.innerHTML = `${panel.chartTitle} <span style="font-size:12px; color:var(--neon-cyan); font-weight:700; margin-left:8px; background:rgba(2,132,199,0.12); padding:2px 8px; border-radius:4px; border:1px solid rgba(2,132,199,0.3);">[${curScaleName}]</span>`;
    }

    if (!klineData || klineData.length === 0) {
        chartInst.clear();
        return;
    }

    const activeLayers = panel.layers || { levels: true, boll: true, bbi: true, wave: false };
    if (!panel.layers) panel.layers = activeLayers;
    const activeSub = panel.subchart || "MACD";
    if (!panel.subchart) panel.subchart = activeSub;

    const dates = klineData.map(item => item.date);
    const kValues = klineData.map(item => [item.open, item.close, item.low, item.high]);
    const ma5 = klineData.map(item => item.ma5);
    const ma20 = klineData.map(item => item.ma20);
    const ma60 = klineData.map(item => item.ma60);
    const bbiLine = klineData.map(item => item.bbi);
    const bollUpper = klineData.map(item => item.boll_upper);
    const bollLower = klineData.map(item => item.boll_lower);

    const markLines = [];
    if (activeLayers.levels && levels && levels.supports) {
        levels.supports.forEach(s => {
            markLines.push({
                yAxis: s.center_price,
                lineStyle: { color: "#059669", type: "dashed", width: 1.5 },
                label: {
                    show: true,
                    formatter: `${s.label} 支撑 ${s.center_price.toFixed(0)}`,
                    color: "#059669",
                    backgroundColor: "rgba(5, 150, 105, 0.12)",
                    padding: [2, 6],
                    borderRadius: 3
                }
            });
        });
    }
    if (activeLayers.levels && levels && levels.resistances) {
        levels.resistances.forEach(r => {
            markLines.push({
                yAxis: r.center_price,
                lineStyle: { color: "#dc2626", type: "dashed", width: 1.5 },
                label: {
                    show: true,
                    formatter: `${r.label} 压力 ${r.center_price.toFixed(0)}`,
                    color: "#dc2626",
                    backgroundColor: "rgba(220, 38, 38, 0.12)",
                    padding: [2, 6],
                    borderRadius: 3
                }
            });
        });
    }

    let subSeries = [];
    if (activeSub === "VOL") {
        const vols = klineData.map((item, idx) => {
            const isUp = item.close >= item.open;
            return {
                value: item.volume || 0,
                itemStyle: { color: isUp ? "rgba(225, 29, 72, 0.8)" : "rgba(5, 150, 105, 0.8)" },
            };
        });
        const volMa5 = klineData.map((_, idx) => {
            if (idx < 4) return null;
            let sum = 0;
            for (let j = idx - 4; j <= idx; j++) sum += (klineData[j].volume || 0);
            return Math.round(sum / 5);
        });
        subSeries = [
            { name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: vols },
            { name: "VOL5", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: volMa5, showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
        ];
    } else if (activeSub === "SKDJ") {
        subSeries = [
            { name: "SKDJ·K", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.skdj_k), showSymbol: false, lineStyle: { color: "#0284c7", width: 1.5 } },
            { name: "SKDJ·D", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.skdj_d), showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
        ];
    } else if (activeSub === "KDJ") {
        subSeries = [
            { name: "K", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.kdj_k), showSymbol: false, lineStyle: { color: "#0284c7", width: 1.2 } },
            { name: "D", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.kdj_d), showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } },
            { name: "J", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.kdj_j), showSymbol: false, lineStyle: { color: "#e11d48", width: 1.5 } },
        ];
    } else if (activeSub === "DMI") {
        subSeries = [
            { name: "+DI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.dmi_pdi), showSymbol: false, lineStyle: { color: "#e11d48", width: 1.2 } },
            { name: "-DI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.dmi_mdi), showSymbol: false, lineStyle: { color: "#059669", width: 1.2 } },
            {
                name: "ADX", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.dmi_adx), showSymbol: false,
                lineStyle: { color: "#f59e0b", width: 1.8 },
                markLine: {
                    symbol: ["none", "none"], silent: true, label: { show: false },
                    lineStyle: { color: "rgba(217, 119, 6, 0.45)", type: "dashed", width: 1 },
                    data: [{ yAxis: 25 }],
                },
            },
            { name: "ADXR", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.dmi_adxr), showSymbol: false, lineStyle: { color: "rgba(217, 119, 6, 0.65)", width: 1, type: "dashed" } },
        ];
    } else if (activeSub === "MFI") {
        subSeries = [
            {
                name: "MFI", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.mfi), showSymbol: false,
                lineStyle: { color: "#7c3aed", width: 1.5 },
                markLine: {
                    symbol: ["none", "none"], silent: true, label: { show: false },
                    lineStyle: { color: "rgba(124, 58, 237, 0.35)", type: "dashed", width: 1 },
                    data: [{ yAxis: 80 }, { yAxis: 20 }],
                },
            },
        ];
    } else if (activeSub === "OBV") {
        subSeries = [
            {
                name: "OBV", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: klineData.map(k => k.obv), showSymbol: false,
                lineStyle: { color: "#0ea5e9", width: 1.5 }, areaStyle: { color: "rgba(14, 165, 233, 0.08)" },
            },
        ];
    } else {
        const dif = klineData.map(item => item.macd_dif);
        const dea = klineData.map(item => item.macd_dea);
        const hist = klineData.map(item => item.macd_hist);
        subSeries = [
            {
                name: "MACD柱",
                type: "bar",
                xAxisIndex: 1,
                yAxisIndex: 1,
                data: hist.map(val => ({
                    value: val,
                    itemStyle: { color: val >= 0 ? "#e11d48" : "#059669" }
                }))
            },
            { name: "DIF", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: dif, showSymbol: false, lineStyle: { color: "#0284c7", width: 1.2 } },
            { name: "DEA", type: "line", xAxisIndex: 1, yAxisIndex: 1, data: dea, showSymbol: false, lineStyle: { color: "#d97706", width: 1.2 } }
        ];
    }

    const markPoints = [];
    const waveBannerEl = panel.ids?.waveBanner ? document.getElementById(panel.ids.waveBanner) : null;
    let waveOverlays = { series: [], markLines: [], markPoints: [] };
    if (activeLayers.wave) {
        const waveData = panel.data?.all_wave_data?.[panel.scale] || panel.data?.wave_data;
        waveOverlays = buildWaveChartOverlays(waveData, dates);
        markLines.push(...waveOverlays.markLines);
        markPoints.push(...waveOverlays.markPoints);
        if (waveBannerEl) {
            waveBannerEl.innerHTML = renderWaveBannerHtml(waveData);
            waveBannerEl.style.display = "block";
        }
    } else if (waveBannerEl) {
        waveBannerEl.style.display = "none";
    }

    const mainSeries = [
        {
            name: panel.seriesName,
            type: "candlestick",
            data: kValues,
            itemStyle: {
                color: "#e11d48",
                color0: "#059669",
                borderColor: "#e11d48",
                borderColor0: "#059669"
            },
            markLine: markLines.length > 0 ? {
                symbol: ["none", "none"],
                data: markLines
            } : undefined,
            markPoint: markPoints.length > 0 ? {
                data: markPoints
            } : undefined
        },
        { name: "MA5", type: "line", data: ma5, smooth: true, showSymbol: false, lineStyle: { color: "#2563eb", width: 1.5 } },
        { name: "MA20", type: "line", data: ma20, smooth: true, showSymbol: false, lineStyle: { color: "#d97706", width: 1.5 } },
        { name: "MA60", type: "line", data: ma60, smooth: true, showSymbol: false, lineStyle: { color: "#7c3aed", width: 1.5 } },
    ];
    if (activeLayers.bbi) {
        mainSeries.push({ name: "BBI", type: "line", data: bbiLine, smooth: true, showSymbol: false, lineStyle: { color: "#c026d3", width: 1.8 } });
    }
    if (activeLayers.boll) {
        mainSeries.push(
            { name: "布林上轨", type: "line", data: bollUpper, smooth: true, showSymbol: false, lineStyle: { color: "rgba(100, 116, 139, 0.5)", width: 1.2, type: "dashed" } },
            { name: "布林下轨", type: "line", data: bollLower, smooth: true, showSymbol: false, lineStyle: { color: "rgba(100, 116, 139, 0.5)", width: 1.2, type: "dashed" } }
        );
    }
    if (activeLayers.wave && waveOverlays.series.length > 0) {
        mainSeries.push(...waveOverlays.series);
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
            formatter: function (params) {
                if (!params || params.length === 0) return "";
                const dateStr = escapeHtml(String(params[0].axisValue ?? ""));
                const curScaleName = escapeHtml(scaleNameMap[panel.scale] || "日K线");
                let resHtml = `<div style="font-weight:800; color:var(--neon-cyan); margin-bottom:4px; border-bottom:1px solid #e2e8f0; padding-bottom:3px;">
                    ${dateStr} <span style="font-size:11px; color:#64748b; font-weight:normal;">(${curScaleName})</span>
                </div>`;

                params.forEach(p => {
                    if (p.seriesType === "candlestick") {
                        const o = p.data[0], c = p.data[1], l = p.data[2], h = p.data[3];
                        const isUp = c >= o;
                        const chgPct = o > 0 ? ((c - o) / o * 100).toFixed(2) : "0.00";
                        resHtml += `
                            <div style="display:flex; justify-content:space-between; gap:16px; margin:2px 0;">
                                <span style="color:#64748b">开 / 收:</span>
                                <span style="font-family:var(--font-mono); font-weight:700; color:${isUp ? "#e11d48" : "#059669"}">${o.toFixed(2)} / ${c.toFixed(2)} (${isUp ? "+" : ""}${chgPct}%)</span>
                            </div>
                            <div style="display:flex; justify-content:space-between; gap:16px; margin:2px 0;">
                                <span style="color:#64748b">高 / 低:</span>
                                <span style="font-family:var(--font-mono); font-weight:600; color:#0f172a;">${h.toFixed(2)} / ${l.toFixed(2)}</span>
                            </div>
                        `;
                    } else if (p.seriesType === "line" && p.value !== undefined && p.value !== null && !String(p.seriesName || "").startsWith("🌊 ")) {
                        const safeColor = escapeHtml(String(p.color || "#0f172a"));
                        const safeName = escapeHtml(String(p.seriesName || ""));
                        const safeVal = typeof p.value === "number" ? p.value.toFixed(2) : escapeHtml(String(p.value));
                        resHtml += `
                            <div style="display:flex; justify-content:space-between; gap:16px; margin:1px 0; font-size:11px;">
                                <span style="color:${safeColor}; font-weight:600;">● ${safeName}:</span>
                                <span style="font-family:var(--font-mono); font-weight:600; color:#0f172a;">${safeVal}</span>
                            </div>
                        `;
                    } else if (p.seriesType === "bar" && p.value !== undefined) {
                        const val = typeof p.value === "object" ? p.value.value : p.value;
                        const safeColor = escapeHtml(String(p.color || "#0f172a"));
                        const safeName = escapeHtml(String(p.seriesName || ""));
                        const safeVal = typeof val === "number" ? val.toFixed(3) : escapeHtml(String(val ?? ""));
                        resHtml += `
                            <div style="display:flex; justify-content:space-between; gap:16px; margin:1px 0; font-size:11px;">
                                <span style="color:${safeColor}; font-weight:600;">■ ${safeName}:</span>
                                <span style="font-family:var(--font-mono); font-weight:700; color:${val >= 0 ? "#e11d48" : "#059669"}">${safeVal}</span>
                            </div>
                        `;
                    }
                });
                return resHtml;
            }
        },
        axisPointer: { link: [{ xAxisIndex: "all" }] },
        grid: [
            { left: 50, right: 30, top: 20, height: "62%" },
            { left: 50, right: 30, top: "72%", height: "22%" }
        ],
        xAxis: [
            {
                type: "category",
                data: dates,
                boundaryGap: true,
                axisLine: { lineStyle: { color: "#cbd5e1" } },
                axisLabel: { show: false },
                splitLine: { show: false }
            },
            {
                type: "category",
                gridIndex: 1,
                data: dates,
                boundaryGap: true,
                axisLine: { lineStyle: { color: "#cbd5e1" } },
                axisLabel: {
                    color: "#64748b",
                    fontSize: 10,
                    formatter: function (val) {
                        if (!val) return "";
                        if (val.length > 10) return val.substring(5, 16);
                        if (panel.longDateScales.includes(panel.scale)) return val.substring(2);
                        return val.substring(5);
                    }
                },
                splitLine: { show: false }
            }
        ],
        yAxis: [
            {
                scale: true,
                position: "right",
                axisLabel: { color: "#64748b", fontSize: 11 },
                splitLine: { lineStyle: { color: "#f1f5f9" } }
            },
            {
                gridIndex: 1,
                scale: true,
                splitNumber: 2,
                axisLabel: { color: "#64748b", fontSize: 10 },
                splitLine: { lineStyle: { color: "#f1f5f9" } }
            }
        ],
        dataZoom: [
            { type: "inside", xAxisIndex: [0, 1], start: 20, end: 100 }
        ],
        series: [...mainSeries, ...subSeries]
    };

    chartInst.setOption(option, true);
    setTimeout(() => {
        chartInst?.resize();
    }, 40);
}

export function bindMacroCapsules(panel, containerSel, onSelect) {
    const btnSel = `${containerSel} .index-capsule-btn`;
    document.querySelectorAll(btnSel).forEach(btn => {
        btn.addEventListener("click", (e) => {
            const targetBtn = e.target.closest(".index-capsule-btn");
            if (!targetBtn) return;
            document.querySelectorAll(btnSel).forEach(b => b.classList.remove("active"));
            targetBtn.classList.add("active");
            onSelect(targetBtn.dataset.symbol || panel.symbol);
        });
    });
}

export function bindMacroScaleButtons(panel, toolbarSel) {
    const btnSel = `${toolbarSel} .m-btn`;
    const chartBox = document.getElementById(panel.ids?.chartDom)?.closest?.(".macro-chart-box")
        || document.querySelector(toolbarSel)?.closest?.(".macro-chart-box");

    const redrawCurrentScale = () => {
        if (!panel.data) return;
        const kData = panel.data.all_kline_data?.[panel.scale] || panel.data.kline_data;
        if (kData && kData.length > 0) {
            renderMacroKlineChart(kData, panel.data.clustered_levels, panel);
        }
    };

    if (chartBox) {
        panel.layers = panel.layers || { levels: true, boll: true, bbi: true, wave: false };
        panel.subchart = panel.subchart || "MACD";
        chartBox.querySelectorAll(".m-layer-group input[data-mlayer]").forEach(chk => {
            chk.addEventListener("change", (e) => {
                const key = e.target.dataset.mlayer;
                if (!key) return;
                panel.layers[key] = !!e.target.checked;
                redrawCurrentScale();
            });
        });
        chartBox.querySelectorAll(".m-subchart-btns .m-sub-btn").forEach(subBtn => {
            subBtn.addEventListener("click", (e) => {
                const target = e.target.closest(".m-sub-btn");
                if (!target) return;
                chartBox.querySelectorAll(".m-subchart-btns .m-sub-btn").forEach(b => b.classList.remove("active"));
                target.classList.add("active");
                panel.subchart = target.dataset.msub || "MACD";
                redrawCurrentScale();
            });
        });
    }

    document.querySelectorAll(btnSel).forEach(btn => {
        btn.addEventListener("click", async (e) => {
            const targetBtn = e.target.closest(".m-btn");
            if (!targetBtn) return;
            document.querySelectorAll(btnSel).forEach(b => b.classList.remove("active"));
            targetBtn.classList.add("active");
            panel.scale = targetBtn.dataset.scale || panel.scale;

            const cachedK = panel.data?.all_kline_data?.[panel.scale];
            if (cachedK && cachedK.length > 0) {
                renderMacroKlineChart(cachedK, panel.data.clustered_levels, panel);
                setTimeout(() => panel.chartInst?.resize(), 50);
                return;
            }
            try {
                const res = await fetch(`${panel.api}?symbol=${encodeURIComponent(panel.symbol)}&scale=${encodeURIComponent(panel.scale)}`);
                const json = await res.json();
                if (json.data) {
                    panel.data = json.data;
                    const kData = json.data.all_kline_data?.[panel.scale] || json.data.kline_data;
                    renderMacroKlineChart(kData, json.data.clustered_levels, panel);
                    setTimeout(() => panel.chartInst?.resize(), 50);
                }
            } catch (err) {
                console.error("Scale change error", panel.key, err);
            }
        });
    });
}

