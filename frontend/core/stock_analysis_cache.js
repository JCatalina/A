/**
 * 个股分析接口客户端短缓存 + 请求取消/鉴权保护 + 主图/速览抽屉共享的 K 线结构标注构建器
 */
import { handleUnauthorized } from "./api.js";
import { normalizeStockCode, resolveStockName, rememberStockName, isPlaceholderStockName } from "./stock_meta.js";

const CACHE_TTL_MS = 30000;
const MAX_CACHE_SIZE = 40;
const analysisCache = new Map();

function makeKey(code, period, dateStr) {
    return `${normalizeStockCode(code)}|${period || "daily"}|${dateStr || "live"}`;
}

function enrichStockPayload(data, code) {
    if (!data || typeof data !== "object") return data;
    const targetCode = normalizeStockCode(data.code || code);
    const bestName = resolveStockName(targetCode, data.name);
    if (bestName && isPlaceholderStockName(data.name, targetCode)) {
        data.name = bestName;
    } else if (data.name && !isPlaceholderStockName(data.name, targetCode)) {
        rememberStockName(targetCode, data.name, data.industry || "");
    }
    return data;
}

/**
 * 同步读取仍有效（或允许过期快照）的个股分析缓存，供 0ms 瞬切渲染使用
 */
export function peekStockAnalysisCache(code, period = "daily", dateStr = null, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return null;
    const hit = analysisCache.get(makeKey(cleanCode, period, dateStr));
    if (!hit) return null;
    const age = Date.now() - hit.ts;
    if (!opts.allowStale && age >= CACHE_TTL_MS) return null;
    return enrichStockPayload(hit.data, cleanCode);
}

/**
 * 复用 /api/stock/analysis 的客户端短缓存请求（30秒 TTL，历史回放自动按 date 隔离，支持 AbortSignal 与 401 处理）
 * @param {string} code
 * @param {string} [period="daily"]
 * @param {string|null} [dateStr=null]
 * @param {{force?: boolean, signal?: AbortSignal}} [opts={}]
 */
export async function fetchStockAnalysisCached(code, period = "daily", dateStr = null, opts = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return null;
    const key = makeKey(cleanCode, period, dateStr);
    const now = Date.now();
    if (!opts.force) {
        const hit = analysisCache.get(key);
        if (hit && (now - hit.ts) < CACHE_TTL_MS) {
            return enrichStockPayload(hit.data, cleanCode);
        }
    }
    const qs = new URLSearchParams({ code: cleanCode, period: period || "daily" });
    if (dateStr) qs.set("date", dateStr);
    const fetchOpts = opts.signal ? { signal: opts.signal } : {};
    const res = await fetch(`/api/stock/analysis?${qs.toString()}`, fetchOpts);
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
        const err = new Error(`接口返回异常（HTTP ${res.status}）`);
        err.status = res.status;
        throw err;
    }
    if (res.ok && json?.status === "success" && json.data) {
        const enriched = enrichStockPayload(json.data, cleanCode);
        analysisCache.delete(key);
        analysisCache.set(key, { ts: now, data: enriched });
        while (analysisCache.size > MAX_CACHE_SIZE) {
            const oldestKey = analysisCache.keys().next().value;
            analysisCache.delete(oldestKey);
        }
        return enriched;
    }
    const err = new Error(json?.message || `未能获取 ${cleanCode} 行情数据（HTTP ${res.status}）`);
    err.status = res.status;
    err.payload = json;
    throw err;
}

export function clearStockAnalysisCache() {
    analysisCache.clear();
}

/**
 * 构建 K 线图共用的支撑/压力/图谱分歧低吸区与防守线标注（供个股看板与右侧速览抽屉复用）
 * @param {object} data
 * @param {string} period
 * @param {{support?: boolean, resistance?: boolean, atlas?: boolean}} [layers]
 */
export function buildStockKlineMarkings(data, period = "daily", layers = { support: true, resistance: true, atlas: true }) {
    const rawK = data?.kline_chart_data || [];
    const dates = rawK.map(item => item.date);
    const markLines = [];
    const markAreas = [];
    const markPoints = [];

    const ac = data?.atlas_context;
    if (layers.atlas && ac && period === "daily") {
        if (Array.isArray(ac.dip_zone) && ac.dip_zone.length >= 2) {
            const dLow = Number(ac.dip_zone[0]);
            const dHigh = Number(ac.dip_zone[1]);
            if (Number.isFinite(dLow) && Number.isFinite(dHigh) && dLow > 0 && dHigh > 0) {
                markAreas.push([
                    {
                        yAxis: Math.min(dLow, dHigh),
                        name: "分歧低吸区",
                        itemStyle: { color: "rgba(245, 158, 11, 0.14)" },
                        label: { show: true, position: "insideLeft", formatter: `🎯 分歧低吸带 ${dLow.toFixed(2)}~${dHigh.toFixed(2)}`, color: "#b45309", fontSize: 10 },
                    },
                    { yAxis: Math.max(dLow, dHigh) },
                ]);
            }
        }
        const defP = Number(ac.defense_price);
        if (Number.isFinite(defP) && defP > 0) {
            markLines.push({
                yAxis: defP,
                lineStyle: { color: "#ea580c", type: "dashed", width: 2 },
                label: {
                    show: true,
                    formatter: `🛡️ 图谱防守 ${defP.toFixed(2)}`,
                    position: "insideStartBottom",
                    color: "#c2410c",
                    fontSize: 11,
                    backgroundColor: "rgba(234, 88, 12, 0.14)",
                    padding: [2, 6],
                    borderRadius: 3,
                },
            });
        }
        if (ac.trigger_date) {
            const tIdx = dates.indexOf(String(ac.trigger_date).slice(0, 10));
            if (tIdx >= 0 && rawK[tIdx]) {
                markPoints.push({
                    name: "图谱起爆",
                    coord: [dates[tIdx], rawK[tIdx].low],
                    value: "🚀 起爆",
                    symbol: "pin",
                    symbolSize: 34,
                    itemStyle: { color: "#d97706" },
                    label: { fontSize: 10, color: "#fff" },
                });
            }
        }
    }

    const levels = data?.clustered_levels || {};
    const maxLabels = Number.isFinite(Number(layers.maxLabelCount))
        ? Math.max(0, Number(layers.maxLabelCount))
        : (typeof window !== "undefined" && window.innerWidth < 768 ? 1 : 2);
    const showAllLabels = Boolean(layers.showAllLabels);

    if (layers.support && levels.supports) {
        levels.supports.forEach((s, idx) => {
            const cp = Number(s?.center_price);
            if (!Number.isFinite(cp)) return;
            const stars = Math.max(0, Number(s?.stars) || 0);
            const showLbl = showAllLabels || idx < maxLabels;
            markLines.push({
                yAxis: cp,
                lineStyle: { color: "#059669", type: "dashed", width: idx === 0 ? 1.8 : (stars >= 4 ? 1.4 : 1), opacity: showLbl ? 0.95 : 0.45 },
                label: showLbl ? {
                    show: true,
                    formatter: `${s.label || `S${idx + 1}`} ${cp.toFixed(2)}`,
                    position: "insideEndBottom",
                    color: "#047857",
                    fontSize: 10.5,
                    fontWeight: 700,
                    backgroundColor: "rgba(255, 255, 255, 0.88)",
                    borderColor: "rgba(5, 150, 105, 0.35)",
                    borderWidth: 1,
                    padding: [1, 5],
                    borderRadius: 3,
                } : { show: false },
            });
            if (Array.isArray(s.price_range) && s.price_range.length === 2 && idx < 2) {
                markAreas.push([
                    { yAxis: s.price_range[0], itemStyle: { color: "rgba(5, 150, 105, 0.06)" } },
                    { yAxis: s.price_range[1] },
                ]);
            }
        });
    }

    if (layers.resistance && levels.resistances) {
        levels.resistances.forEach((r, idx) => {
            const cp = Number(r?.center_price);
            if (!Number.isFinite(cp)) return;
            const stars = Math.max(0, Number(r?.stars) || 0);
            const showLbl = showAllLabels || idx < maxLabels;
            markLines.push({
                yAxis: cp,
                lineStyle: { color: "#dc2626", type: "dashed", width: idx === 0 ? 1.8 : (stars >= 4 ? 1.4 : 1), opacity: showLbl ? 0.95 : 0.45 },
                label: showLbl ? {
                    show: true,
                    formatter: `${r.label || `R${idx + 1}`} ${cp.toFixed(2)}`,
                    position: "insideEndTop",
                    color: "#b91c1c",
                    fontSize: 10.5,
                    fontWeight: 700,
                    backgroundColor: "rgba(255, 255, 255, 0.88)",
                    borderColor: "rgba(220, 38, 38, 0.35)",
                    borderWidth: 1,
                    padding: [1, 5],
                    borderRadius: 3,
                } : { show: false },
            });
            if (Array.isArray(r.price_range) && r.price_range.length === 2 && idx < 2) {
                markAreas.push([
                    { yAxis: r.price_range[0], itemStyle: { color: "rgba(220, 38, 38, 0.06)" } },
                    { yAxis: r.price_range[1] },
                ]);
            }
        });
    }

    return { markLines, markAreas, markPoints };
}
