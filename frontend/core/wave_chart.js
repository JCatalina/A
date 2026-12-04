/**
 * 艾略特波浪 (推动浪 1-5 + 调整浪 A-B-C) 图表叠加与点位卡片共享渲染器
 * 供 A股大盘、美股大盘、个股量化看板、右侧速览抽屉共用，默认关闭按需开启。
 */
import { escapeHtml } from "./format.js";

/**
 * 基于 wave_data 与当前 K 线日期数组生成 ECharts 叠加层
 * @param {object} waveData
 * @param {string[]} dates
 * @param {{compact?: boolean}} [opts]
 * @returns {{series: object[], markLines: object[], markPoints: object[]}}
 */
export function buildWaveChartOverlays(waveData, dates = [], opts = {}) {
    if (!waveData || !waveData.available || !Array.isArray(waveData.pivots) || !waveData.pivots.length || !Array.isArray(dates) || !dates.length) {
        return { series: [], markLines: [], markPoints: [] };
    }

    const dateIdxMap = new Map();
    dates.forEach((d, idx) => dateIdxMap.set(String(d), idx));

    const mapped = waveData.pivots
        .map((p) => {
            let idx = dateIdxMap.get(String(p.date));
            if (idx === undefined && Number.isInteger(p.index) && p.index >= 0 && p.index < dates.length) {
                idx = p.index;
            }
            if (idx === undefined) return null;
            return { ...p, xIdx: idx, xDate: dates[idx] };
        })
        .filter(Boolean);

    if (mapped.length < 2) {
        return { series: [], markLines: [], markPoints: [] };
    }

    const n = dates.length;
    const confirmedEnd = mapped.length - (mapped[mapped.length - 1].confirmed === false ? 1 : 0);

    // 区分推动浪线段 (0..5) 与 ABC 调整浪线段 (5/0'..A..B..C)
    const impPts = [];
    const abcPts = [];
    mapped.slice(0, confirmedEnd).forEach((pt) => {
        if (pt.wave_group === "impulse") {
            impPts.push(pt);
        } else if (pt.wave_group === "bridge") {
            impPts.push(pt);
            abcPts.push(pt);
        } else {
            abcPts.push(pt);
        }
    });

    const series = [];
    const buildLineArr = (pts) => {
        const arr = new Array(n).fill(null);
        pts.forEach((pt) => {
            arr[pt.xIdx] = pt.price;
        });
        return arr;
    };

    if (impPts.length >= 2) {
        series.push({
            name: "🌊 推动浪(1-5)",
            type: "line",
            data: buildLineArr(impPts),
            connectNulls: true,
            symbol: "circle",
            symbolSize: opts.compact ? 6 : 8,
            itemStyle: { color: "#2563eb", borderColor: "#ffffff", borderWidth: 1.5 },
            lineStyle: { color: "#2563eb", width: opts.compact ? 2 : 2.4 },
            z: 18,
            silent: true,
        });
    }

    if (abcPts.length >= 2) {
        series.push({
            name: "🌊 调整浪(A-B-C)",
            type: "line",
            data: buildLineArr(abcPts),
            connectNulls: true,
            symbol: "circle",
            symbolSize: opts.compact ? 6 : 8,
            itemStyle: { color: "#7c3aed", borderColor: "#ffffff", borderWidth: 1.5 },
            lineStyle: { color: "#7c3aed", width: opts.compact ? 2.2 : 2.8 },
            z: 19,
            silent: true,
        });
    }

    // 末端在途演化虚线 (连接最后一个已确认点 -> 当前在途拐点)
    const lastPt = mapped[mapped.length - 1];
    if (lastPt.confirmed === false && mapped.length >= 2) {
        const prevPt = mapped[mapped.length - 2];
        const liveArr = new Array(n).fill(null);
        liveArr[prevPt.xIdx] = prevPt.price;
        liveArr[lastPt.xIdx] = lastPt.price;
        const isAbcLive = lastPt.wave_group !== "impulse";
        series.push({
            name: "🌊 在途演化浪",
            type: "line",
            data: liveArr,
            connectNulls: true,
            symbol: "diamond",
            symbolSize: opts.compact ? 7 : 9,
            itemStyle: { color: isAbcLive ? "#a855f7" : "#3b82f6", borderColor: "#ffffff", borderWidth: 1.5 },
            lineStyle: { color: isAbcLive ? "#a855f7" : "#3b82f6", width: 2, type: "dashed" },
            z: 20,
            silent: true,
        });
    }

    // 拐点胶囊标注
    const markPoints = mapped.map((pt) => {
        const isHigh = pt.kind === "H";
        const isAbc = pt.wave_group === "abc" || pt.wave_group === "bridge";
        const bg = !pt.confirmed
            ? "#9333ea"
            : (isAbc ? "#7c3aed" : "#2563eb");
        const priceTxt = Number(pt.price).toFixed(2);
        return {
            name: `波浪${pt.label}`,
            coord: [pt.xDate, pt.price],
            value: `${pt.label} ${priceTxt}`,
            symbol: "circle",
            symbolSize: 8,
            itemStyle: { color: bg, borderColor: "#ffffff", borderWidth: 1.5 },
            label: {
                show: true,
                position: isHigh ? "top" : "bottom",
                distance: 6,
                formatter: `${pt.label} · ${priceTxt}`,
                backgroundColor: bg,
                color: "#ffffff",
                fontSize: opts.compact ? 9.5 : 10.5,
                fontWeight: 700,
                padding: [2, 6],
                borderRadius: 4,
                borderColor: "rgba(255,255,255,0.85)",
                borderWidth: 1,
            },
        };
    });

    // 斐波那契与结构防守水平线 (遵守 show_on_chart 防压缩保护，最多 3 条)
    const chartLevels = (waveData.key_levels || [])
        .filter((lv) => lv && lv.show_on_chart !== false && Number.isFinite(Number(lv.price)))
        .slice(0, opts.compact ? 2 : 3);

    const markLines = chartLevels.map((lv) => {
        const color = lv.role === "resistance"
            ? "#be123c"
            : (lv.role === "confirm" ? "#0369a1" : "#7c3aed");
        return {
            yAxis: Number(lv.price),
            lineStyle: { color, type: "dotted", width: 1.5 },
            label: {
                show: true,
                position: "insideStartTop",
                formatter: `🌊 ${lv.name}: ${Number(lv.price).toFixed(2)}`,
                color,
                fontSize: 10,
                fontWeight: 700,
                backgroundColor: "rgba(245, 243, 255, 0.92)",
                padding: [2, 6],
                borderRadius: 3,
                borderColor: "rgba(124, 58, 237, 0.25)",
                borderWidth: 1,
            },
        };
    });

    return { series, markLines, markPoints };
}

/**
 * 渲染波浪结构与 ABC 点位详情解析条 HTML
 * @param {object} waveData
 * @param {{compact?: boolean}} [opts]
 * @returns {string}
 */
export function renderWaveBannerHtml(waveData, opts = {}) {
    if (!waveData) {
        return `<div class="wave-banner-empty">暂无当前周期波浪数据，请刷新 K 线后重试。</div>`;
    }
    if (!waveData.available) {
        return `<div class="wave-banner-empty">🌊 波浪结构：${escapeHtml(waveData.reason || "当前样本不足以划分有效波浪结构")}</div>`;
    }

    const pivots = waveData.pivots || [];
    const abc = waveData.abc_summary;
    const levels = waveData.key_levels || [];

    const pivotChainHtml = pivots.map((p) => {
        const isAbc = p.wave_group === "abc" || p.wave_group === "bridge";
        const cls = !p.confirmed ? "is-live" : (isAbc ? "is-abc" : "is-imp");
        return `<span class="wave-pivot-chip ${cls}" title="${escapeHtml(String(p.date))}">
            <b>${escapeHtml(String(p.label))}</b> ${Number(p.price).toFixed(2)}
            <small>${escapeHtml(String(p.date).slice(5, 10))}</small>
        </span>`;
    }).join(`<span class="wave-arrow">→</span>`);

    const abcMetricsHtml = abc ? `
        <div class="wave-abc-strip">
            <span class="wave-abc-pill">A浪起点→终点：<b>${Number(abc.a_start).toFixed(2)} → ${Number(abc.a_end).toFixed(2)}</b></span>
            <span class="wave-abc-pill">B浪回撤比例：<b>${(Number(abc.b_retrace_ratio) * 100).toFixed(1)}%</b> (${Number(abc.b_end).toFixed(2)})</span>
            <span class="wave-abc-pill">C浪推进比：<b>${Number(abc.c_vs_a_ratio).toFixed(2)}×A</b> (当前 ${Number(abc.c_current).toFixed(2)})</span>
            ${abc.c_0618_target != null ? `<span class="wave-abc-pill fib">0.618×A：<b>${Number(abc.c_0618_target).toFixed(2)}</b></span>` : ""}
            ${abc.c_1000_target != null ? `<span class="wave-abc-pill fib">1.000×A：<b>${Number(abc.c_1000_target).toFixed(2)}</b></span>` : ""}
        </div>
    ` : "";

    const levelsHtml = levels.length ? `
        <div class="wave-levels-grid">
            ${levels.slice(0, opts.compact ? 4 : 6).map((lv) => `
                <div class="wave-lvl-item role-${escapeHtml(lv.role || "reference")}" title="${escapeHtml(lv.desc || "")}">
                    <span class="wl-name">${escapeHtml(lv.name || "")}</span>
                    <strong class="wl-price">${Number(lv.price).toFixed(2)}</strong>
                    ${lv.show_on_chart === false ? `<span class="wl-offchart" title="点位偏离当前视窗较远，未画线以免压缩K线">视窗外</span>` : ""}
                </div>
            `).join("")}
        </div>
    ` : "";

    return `
        <div class="wave-banner-head">
            <div class="wave-banner-title-wrap">
                <span class="wave-badge">🌊 艾略特波浪</span>
                <strong class="wave-structure-name">${escapeHtml(waveData.structure_label || "波浪结构")}</strong>
                <span class="wave-current-pill">${escapeHtml(waveData.current_wave || "")}</span>
            </div>
            <span class="wave-zigzag-meta">ATR转向阈值 ±${waveData.zigzag_pct ?? "--"}%</span>
        </div>
        <p class="wave-summary-text">${escapeHtml(waveData.summary || "")}</p>
        <div class="wave-pivots-chain">${pivotChainHtml}</div>
        ${abcMetricsHtml}
        ${levelsHtml}
        <p class="wave-disclaimer-note">${escapeHtml(waveData.disclaimer || "")}</p>
    `;
}

