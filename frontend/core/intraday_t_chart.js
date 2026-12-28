/**
 * 共享「⚡ 分时做T（T+0）」数据缓存、ECharts 分时图表与环境/信号渲染模块
 * 供个股量化看板与右侧宽幅速览抽屉共用
 */
import { escapeHtml } from "./format.js";
import { handleUnauthorized } from "./api.js";
import { normalizeStockCode, resolveStockName, rememberStockName, isPlaceholderStockName } from "./stock_meta.js";

const T_CACHE_TTL_MS = 20000;
const intradayTCache = new Map();

export function isCnTradingHoursNow(nowDate = new Date()) {
    try {
        // 统一按东八区北京时间判断，避免跨时区误差
        const utcMs = nowDate.getTime() + nowDate.getTimezoneOffset() * 60000;
        const bj = new Date(utcMs + 8 * 3600000);
        const day = bj.getDay();
        if (day === 0 || day === 6) return false;
        const hhmm = bj.getHours() * 100 + bj.getMinutes();
        return (hhmm >= 925 && hhmm <= 1135) || (hhmm >= 1255 && hhmm <= 1505);
    } catch (_) {
        return false;
    }
}

export function peekIntradayTCache(code, dateStr = null, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return null;
    const hit = intradayTCache.get(`${cleanCode}|${dateStr || "live"}`);
    if (!hit) return null;
    if (!opts.allowStale && (Date.now() - hit.ts) >= T_CACHE_TTL_MS) return null;
    return hit.data;
}

export async function fetchIntradayT(code, dateStr = null, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return null;
    const key = `${cleanCode}|${dateStr || "live"}`;
    const now = Date.now();
    if (!opts.force) {
        const hit = intradayTCache.get(key);
        if (hit && (now - hit.ts) < T_CACHE_TTL_MS) {
            return hit.data;
        }
    }
    const qs = new URLSearchParams({ code: cleanCode });
    if (dateStr) qs.set("date", dateStr);
    if (opts.force) qs.set("force", "true");
    const fetchOpts = opts.signal ? { signal: opts.signal } : {};
    const res = await fetch(`/api/stock/intraday-t?${qs.toString()}`, fetchOpts);
    if (res.status === 401) {
        handleUnauthorized();
        const err = new Error("登录状态已失效，请重新登录");
        err.status = 401;
        throw err;
    }
    let json = null;
    try {
        json = await res.json();
    } catch (_) {
        throw new Error(`分时做T接口返回异常（HTTP ${res.status}）`);
    }
    if (res.ok && json?.status === "success" && json.data) {
        const d = json.data;
        const bestName = resolveStockName(cleanCode, d.name);
        if (bestName && isPlaceholderStockName(d.name, cleanCode)) d.name = bestName;
        else if (d.name && !isPlaceholderStockName(d.name, cleanCode)) rememberStockName(cleanCode, d.name);
        intradayTCache.set(key, { ts: now, data: d });
        return d;
    }
    throw new Error(json?.message || `分时做T数据获取失败（HTTP ${res.status}）`);
}

export function clearIntradayTCache() {
    intradayTCache.clear();
}

export function renderIntradayTEnvHtml(payload) {
    if (!payload) return "";
    if (!payload.available) {
        return `<div class="it-env-empty">${escapeHtml(payload.message || "暂无可用分时数据")}</div>`;
    }
    const env = payload.environment || {};
    const bm = payload.benchmark || {};
    const granBadge = payload.granularity === "5m" ? "5m历史回放" : (payload.is_replay ? "1m历史回放" : "1m实时");
    const bias = Number(env.current_bias_pct ?? 0);
    const rs = Number(bm.rs_diff_pct ?? 0);
    const vwSlope = Number(env.vwap_slope_pct ?? 0);
    const slopeTag = vwSlope >= 0.10 ? "均线向上" : (vwSlope <= -0.10 ? "均线向下" : "均线走平");
    return `
        <div class="it-env-grid">
            <div class="it-env-pill tone-${escapeHtml(env.tone || "ok")}" title="${escapeHtml(env.desc || "")}">
                <span class="it-ep-k">做T环境闸门 <small>(${escapeHtml(granBadge)})</small></span>
                <strong class="it-ep-v">${escapeHtml(env.label || "--")}</strong>
            </div>
            <div class="it-env-pill">
                <span class="it-ep-k">联动 · ${escapeHtml(bm.name || "指数")}</span>
                <strong class="it-ep-v">${escapeHtml(bm.sync_label || "--")} <small class="${rs >= 0 ? "up" : "down"}">(超额 ${rs >= 0 ? "+" : ""}${rs.toFixed(2)}%)</small></strong>
            </div>
            <div class="it-env-pill">
                <span class="it-ep-k">现价偏离均价线 (VWAP)</span>
                <strong class="it-ep-v ${bias >= 0 ? "up" : "down"}">${bias >= 0 ? "+" : ""}${bias.toFixed(2)}% <small>(阈值 ±${env.bias_thr_pct ?? "--"}%)</small></strong>
            </div>
            <div class="it-env-pill">
                <span class="it-ep-k">日内振幅 / 均线斜率</span>
                <strong class="it-ep-v">${env.amplitude_pct ?? "--"}% <small>/ ${slopeTag} ${vwSlope >= 0 ? "+" : ""}${vwSlope.toFixed(2)}% (站上 ${env.above_vwap_pct ?? "--"}%)</small></strong>
            </div>
        </div>
        <div class="it-env-desc">${escapeHtml(env.desc || "")}</div>
    `;
}

export function renderIntradayTSignalsHtml(payload) {
    if (!payload || !payload.available) {
        return `<div class="it-sig-empty">${escapeHtml(payload?.message || "暂无分时做T信号")}</div>`;
    }
    const sigs = payload.signals || [];
    if (!sigs.length) {
        return `
            <div class="it-sig-head">
                <strong>⚡ 当日因果分时做T信号流水（${escapeHtml(payload.asof_date || "")}）</strong>
                <span class="it-sig-tip">严格按逐分钟已发生数据判定，无未来函数</span>
            </div>
            <div class="it-sig-empty">当日暂未触发达到乖离阈值与右侧拐头条件的做T观察点（避免震荡磨损）。</div>
        `;
    }
    const rows = sigs.map((s) => {
        const isBuy = s.kind === "T-BUY" || s.kind === "VWAP-SUP";
        const cls = s.kind === "T-BUY" ? "buy" : (s.kind === "T-SELL" ? "sell" : "ref");
        const tag = s.kind === "T-BUY" ? "🟢 做T买" : (s.kind === "T-SELL" ? "🔴 做T卖" : "⚪ 均线参考");
        return `
            <div class="it-sig-item kind-${cls}">
                <span class="it-si-time">${escapeHtml(s.time)}</span>
                <span class="it-si-badge ${cls}">${tag} · ${escapeHtml(s.label)}</span>
                <strong class="it-si-px ${isBuy ? "down" : "up"}">${Number(s.price).toFixed(2)}</strong>
                <span class="it-si-bias">偏离 ${Number(s.bias_pct) >= 0 ? "+" : ""}${Number(s.bias_pct).toFixed(2)}%</span>
                <span class="it-si-reason">${escapeHtml(s.reason)}</span>
            </div>
        `;
    }).join("");
    return `
        <div class="it-sig-head">
            <strong>⚡ 当日因果分时做T信号流水（${escapeHtml(payload.asof_date || "")} · 共 ${sigs.length} 条）</strong>
            <span class="it-sig-tip">${escapeHtml(payload.disclaimer || "严格因果无未来函数，仅供参考")}</span>
        </div>
        <div class="it-sig-list">${rows}</div>
    `;
}

export function renderIntradayTChart(chartInst, payload, opts = {}) {
    if (!chartInst) return;
    if (!payload || !payload.available || !payload.series?.times?.length) {
        const msg = payload?.message || "暂无可用分时数据，可切换「日K线」查看完整结构";
        chartInst.setOption({
            backgroundColor: "transparent",
            animation: false,
            xAxis: { show: false },
            yAxis: { show: false },
            series: [],
            graphic: [{
                type: "text",
                left: "center",
                top: "middle",
                style: {
                    text: msg,
                    fill: "#64748b",
                    fontSize: 13,
                    fontWeight: 600,
                    align: "center",
                },
            }],
        }, true);
        return;
    }

    const s = payload.series;
    const times = s.times;
    const prices = s.prices;
    const vwaps = s.vwaps;
    const upperBand = s.upper_band;
    const lowerBand = s.lower_band;
    const idxMapped = s.index_mapped_prices;
    const vols = s.vols;
    const prevClose = Number(payload.prev_close);
    const bmName = payload.benchmark?.name || "基准指数";

    const allP = [...prices, ...vwaps, ...upperBand, ...lowerBand].filter(v => Number.isFinite(Number(v)));
    if (Number.isFinite(prevClose)) allP.push(prevClose);
    const minP = Math.min(...allP);
    const maxP = Math.max(...allP);
    const span = Math.max(maxP - prevClose, prevClose - minP, prevClose * 0.008);
    const yMin = Number((prevClose - span * 1.12).toFixed(2));
    const yMax = Number((prevClose + span * 1.12).toFixed(2));

    const markLines = [
        {
            yAxis: prevClose,
            lineStyle: { color: "#64748b", type: "dashed", width: 1 },
            label: { show: true, position: "insideStartTop", formatter: `昨收 ${prevClose.toFixed(2)}`, color: "#475569", fontSize: 10 },
        },
    ];
    const lv = payload.levels || {};
    if (lv.s1 != null) {
        markLines.push({
            yAxis: lv.s1,
            lineStyle: { color: "#059669", type: "dotted", width: 1.5 },
            label: { show: true, position: "insideEndBottom", formatter: `S1 ${Number(lv.s1).toFixed(2)}`, color: "#059669", fontSize: 10 },
        });
    }
    if (lv.r1 != null) {
        markLines.push({
            yAxis: lv.r1,
            lineStyle: { color: "#dc2626", type: "dotted", width: 1.5 },
            label: { show: true, position: "insideEndTop", formatter: `R1 ${Number(lv.r1).toFixed(2)}`, color: "#dc2626", fontSize: 10 },
        });
    }
    if (lv.defense_price != null) {
        markLines.push({
            yAxis: lv.defense_price,
            lineStyle: { color: "#ea580c", type: "dashed", width: 1.5 },
            label: { show: true, position: "insideStartBottom", formatter: `图谱防守 ${Number(lv.defense_price).toFixed(2)}`, color: "#c2410c", fontSize: 10 },
        });
    }

    const markPoints = (payload.signals || []).map((sig) => {
        const tStr = sig.time;
        const pVal = Number(sig.price);
        if (sig.kind === "T-BUY") {
            const isCaution = sig.strength === "caution";
            return {
                name: sig.label,
                coord: [tStr, pVal],
                value: isCaution ? "接" : "买",
                symbol: "pin",
                symbolSize: opts.compact ? 28 : 34,
                symbolRotate: 180,
                itemStyle: { color: isCaution ? "#d97706" : "#059669" },
                label: { color: "#fff", fontWeight: "bold", fontSize: 11, offset: [0, 2] },
                sigMeta: sig,
            };
        }
        if (sig.kind === "T-SELL") {
            return {
                name: sig.label,
                coord: [tStr, pVal],
                value: "抛",
                symbol: "pin",
                symbolSize: opts.compact ? 28 : 34,
                itemStyle: { color: "#dc2626" },
                label: { color: "#fff", fontWeight: "bold", fontSize: 11 },
                sigMeta: sig,
            };
        }
        return {
            name: sig.label,
            coord: [tStr, pVal],
            value: sig.kind === "VWAP-SUP" ? "撑" : "压",
            symbol: "circle",
            symbolSize: 16,
            itemStyle: { color: sig.kind === "VWAP-SUP" ? "#0284c7" : "#64748b", opacity: 0.85 },
            label: { color: "#fff", fontSize: 9 },
            sigMeta: sig,
        };
    });

    const sigByIdx = new Map((payload.signals || []).map(x => [x.idx, x]));

    const option = {
        backgroundColor: "transparent",
        animation: false,
        legend: {
            top: 2,
            left: opts.compact ? 10 : 42,
            textStyle: { color: "#475569", fontSize: 11 },
            data: ["分时价", "均价线(VWAP)", "+乖离带", "-乖离带", bmName],
        },
        tooltip: {
            trigger: "axis",
            axisPointer: { type: "cross", lineStyle: { color: "rgba(15, 23, 42, 0.35)", type: "dashed" } },
            backgroundColor: "rgba(255, 255, 255, 0.98)",
            borderColor: "#e2e8f0",
            borderWidth: 1,
            textStyle: { color: "#0f172a", fontSize: 12 },
            formatter: (params) => {
                if (!Array.isArray(params) || !params.length) return "";
                const i = params[0].dataIndex;
                const px = prices[i];
                const pct = s.pcts?.[i];
                const vw = vwaps[i];
                const bias = s.bias_pcts?.[i];
                const idxP = s.index_pcts?.[i];
                const sig = sigByIdx.get(i);
                const lines = [
                    `<strong>${escapeHtml(times[i])}</strong>`,
                    `现价：<b>${px != null ? Number(px).toFixed(2) : "--"}</b> (${pct >= 0 ? "+" : ""}${pct}%)`,
                    `均价线：<b style="color:#d97706">${vw != null ? Number(vw).toFixed(2) : "--"}</b> · 偏离 <b>${bias >= 0 ? "+" : ""}${bias}%</b>`,
                    `${escapeHtml(bmName)}：${idxP >= 0 ? "+" : ""}${idxP}%`,
                ];
                if (sig) {
                    const clr = sig.kind === "T-BUY" ? "#059669" : (sig.kind === "T-SELL" ? "#dc2626" : "#0284c7");
                    lines.push(`<div style="margin-top:4px;padding-top:4px;border-top:1px dashed #cbd5e1;color:${clr};font-weight:700;">⚡ ${escapeHtml(sig.label)}：${escapeHtml(sig.reason)}</div>`);
                }
                return lines.join("<br/>");
            },
        },
        axisPointer: { link: [{ xAxisIndex: "all" }] },
        grid: [
            { left: opts.compact ? 16 : 45, right: opts.compact ? 48 : 54, top: 32, height: "60%" },
            { left: opts.compact ? 16 : 45, right: opts.compact ? 48 : 54, top: "74%", height: "19%" },
        ],
        xAxis: [
            { type: "category", data: times, boundaryGap: false, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { show: false } },
            { type: "category", gridIndex: 1, data: times, boundaryGap: false, axisLine: { lineStyle: { color: "#cbd5e1" } }, axisLabel: { color: "#64748b", fontSize: 10 } },
        ],
        yAxis: [
            {
                min: yMin,
                max: yMax,
                position: "right",
                axisLabel: {
                    color: "#64748b",
                    fontSize: 11,
                    formatter: (val) => `${Number(val).toFixed(2)}`,
                },
                splitLine: { lineStyle: { color: "#f1f5f9" } },
            },
            { gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, splitLine: { lineStyle: { color: "#f8fafc" } } },
        ],
        series: [
            {
                name: "分时价",
                type: "line",
                data: prices,
                showSymbol: false,
                lineStyle: { color: "#0284c7", width: 1.8 },
                areaStyle: {
                    color: {
                        type: "linear", x: 0, y: 0, x2: 0, y2: 1,
                        colorStops: [
                            { offset: 0, color: "rgba(2, 132, 199, 0.20)" },
                            { offset: 1, color: "rgba(2, 132, 199, 0.01)" },
                        ],
                    },
                },
                markLine: { symbol: ["none", "none"], silent: true, data: markLines },
                markPoint: markPoints.length ? { data: markPoints } : undefined,
            },
            { name: "均价线(VWAP)", type: "line", data: vwaps, showSymbol: false, lineStyle: { color: "#f59e0b", width: 2 } },
            { name: "+乖离带", type: "line", data: upperBand, showSymbol: false, lineStyle: { color: "rgba(14, 165, 233, 0.45)", width: 1, type: "dashed" } },
            { name: "-乖离带", type: "line", data: lowerBand, showSymbol: false, lineStyle: { color: "rgba(14, 165, 233, 0.45)", width: 1, type: "dashed" } },
            { name: bmName, type: "line", data: idxMapped, showSymbol: false, lineStyle: { color: "rgba(100, 116, 139, 0.55)", width: 1.2, type: "dashed" } },
            {
                name: "成交量",
                type: "bar",
                xAxisIndex: 1,
                yAxisIndex: 1,
                data: vols.map((v, idx) => ({
                    value: v,
                    itemStyle: {
                        color: (idx === 0 ? prices[0] >= prevClose : prices[idx] >= prices[idx - 1]) ? "#e11d48" : "#059669",
                        opacity: 0.78,
                    },
                })),
            },
        ],
    };

    chartInst.setOption(option, true);
}

