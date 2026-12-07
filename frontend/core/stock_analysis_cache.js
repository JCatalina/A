/**
 * 个股分析接口客户端短缓存 + 主图/速览抽屉共享的 K 线结构标注构建器
 */

const CACHE_TTL_MS = 30000;
const analysisCache = new Map();

function makeKey(code, period, dateStr) {
    return `${String(code || "").trim()}|${period || "daily"}|${dateStr || "live"}`;
}

/**
 * 复用 /api/stock/analysis 的客户端短缓存请求（30秒 TTL，历史回放自动按 date 隔离）
 * @param {string} code
 * @param {string} [period="daily"]
 * @param {string|null} [dateStr=null]
 * @param {{force?: boolean}} [opts={}]
 */
export async function fetchStockAnalysisCached(code, period = "daily", dateStr = null, opts = {}) {
    const cleanCode = String(code || "").trim();
    if (!cleanCode) return null;
    const key = makeKey(cleanCode, period, dateStr);
    const now = Date.now();
    if (!opts.force) {
        const hit = analysisCache.get(key);
        if (hit && (now - hit.ts) < CACHE_TTL_MS) {
            return hit.data;
        }
    }
    const qs = new URLSearchParams({ code: cleanCode, period: period || "daily" });
    if (dateStr) qs.set("date", dateStr);
    const res = await fetch(`/api/stock/analysis?${qs.toString()}`);
    const json = await res.json();
    if (json?.status === "success" && json.data) {
        analysisCache.set(key, { ts: now, data: json.data });
        return json.data;
    }
    const err = new Error(json?.message || "未能获取股票数据");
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
    if (layers.support && levels.supports) {
        levels.supports.forEach((s) => {
            markLines.push({
                yAxis: s.center_price,
                lineStyle: { color: "#059669", type: "dashed", width: s.stars >= 4 ? 2 : 1 },
                label: {
                    show: true,
                    formatter: `${s.label || "S"} 强支撑 ${s.center_price.toFixed(2)} (⭐${s.stars})`,
                    position: "insideEndBottom",
                    color: "#059669",
                    fontSize: 11,
                    backgroundColor: "rgba(5, 150, 105, 0.12)",
                    padding: [2, 6],
                    borderRadius: 3,
                },
            });
            if (s.price_range && s.price_range.length === 2) {
                markAreas.push([
                    { yAxis: s.price_range[0], itemStyle: { color: "rgba(5, 150, 105, 0.08)" } },
                    { yAxis: s.price_range[1] },
                ]);
            }
        });
    }

    if (layers.resistance && levels.resistances) {
        levels.resistances.forEach((r) => {
            markLines.push({
                yAxis: r.center_price,
                lineStyle: { color: "#dc2626", type: "dashed", width: r.stars >= 4 ? 2 : 1 },
                label: {
                    show: true,
                    formatter: `${r.label || "R"} 强压力 ${r.center_price.toFixed(2)} (⭐${r.stars})`,
                    position: "insideEndTop",
                    color: "#dc2626",
                    fontSize: 11,
                    backgroundColor: "rgba(220, 38, 38, 0.12)",
                    padding: [2, 6],
                    borderRadius: 3,
                },
            });
            if (r.price_range && r.price_range.length === 2) {
                markAreas.push([
                    { yAxis: r.price_range[0], itemStyle: { color: "rgba(220, 38, 38, 0.08)" } },
                    { yAxis: r.price_range[1] },
                ]);
            }
        });
    }

    return { markLines, markAreas, markPoints };
}

