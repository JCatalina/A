/**
 * 全局股票名称与行业元数据注册中心（单一事实来源）
 * - 统一识别并拒收空串、纯6位代码、'标的600xxx' 等占位名
 * - 在列表渲染、搜索、自选、图谱、放量、龙虎榜、个股详情与速览抽屉间自动学习共享中文名称
 * - 使用 sessionStorage 轻量持久化，刷新页面后仍能秒出中文名
 */

const STORAGE_KEY = "aquant_stock_meta_v1";
const MAX_CACHE_ENTRIES = 1200;

export const BUILTIN_STOCK_NAMES = {
    "600519": "贵州茅台", "300750": "宁德时代", "300308": "中际旭创", "002594": "比亚迪",
    "300033": "同花顺", "601127": "赛力斯", "002475": "立讯精密", "600900": "长江电力",
    "601318": "中国平安", "000858": "五粮液", "300059": "东方财富", "002230": "科大讯飞",
    "601899": "紫金矿业", "600036": "招商银行", "603259": "药明康德", "002415": "海康威视",
    "300274": "阳光电源", "002460": "赣锋锂业", "600418": "江淮汽车", "300418": "昆仑万维",
    "601138": "工业富联", "600111": "北方稀土", "000333": "美的集团", "600030": "中信证券",
    "002241": "歌尔股份", "603993": "洛阳钼业", "300124": "汇川技术", "601988": "中国银行",
    "600050": "中国联通", "000001": "平安银行", "601857": "中国石油", "601288": "农业银行",
    "600028": "中国石化", "000002": "万科A", "600276": "恒瑞医药", "601012": "隆基绿能",
    "300760": "迈瑞医疗", "601668": "中国建筑", "601398": "工商银行", "600019": "宝钢股份",
};

const PLACEHOLDER_RE = /^(?:标的\s*)?\d{6}$|^(?:未知|暂无|加载中.*|--|—)$/;
const nameMap = new Map();
const industryMap = new Map();
let loaded = false;
let flushTimer = null;

export function normalizeStockCode(code) {
    const raw = String(code || "").trim();
    if (!raw) return "";
    const stripped = raw.replace(/^(?:sh|sz|bj)/i, "").replace(/\.(?:sh|sz|bj)$/i, "").trim();
    const m = stripped.match(/^(\d{6})$/);
    return m ? m[1] : stripped;
}

export function isPlaceholderStockName(name, code = "") {
    const s = String(name || "").trim();
    if (!s) return true;
    const norm = normalizeStockCode(code);
    if (norm && (s === norm || s === `标的${norm}` || s === `标的 ${norm}`)) return true;
    return PLACEHOLDER_RE.test(s);
}

function ensureLoaded() {
    if (loaded) return;
    loaded = true;
    try {
        if (typeof sessionStorage === "undefined") return;
        const raw = sessionStorage.getItem(STORAGE_KEY);
        if (!raw) return;
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
            for (const [k, v] of Object.entries(parsed)) {
                const nc = normalizeStockCode(k);
                if (!nc || !v) continue;
                const nm = typeof v === "string" ? v : v.n;
                const ind = typeof v === "object" ? v.i : "";
                if (nm && !isPlaceholderStockName(nm, nc)) nameMap.set(nc, String(nm).trim());
                if (ind && String(ind).trim() && String(ind).trim() !== "主板") industryMap.set(nc, String(ind).trim());
            }
        }
    } catch (_) {
        // 无头环境或存储受限时静默忽略
    }
}

function scheduleFlush() {
    if (flushTimer || typeof sessionStorage === "undefined") return;
    flushTimer = setTimeout(() => {
        flushTimer = null;
        try {
            const obj = {};
            const keys = [...nameMap.keys()].slice(-MAX_CACHE_ENTRIES);
            for (const k of keys) {
                const ind = industryMap.get(k);
                obj[k] = ind ? { n: nameMap.get(k), i: ind } : nameMap.get(k);
            }
            sessionStorage.setItem(STORAGE_KEY, JSON.stringify(obj));
        } catch (_) {}
    }, 80);
}

export function rememberStockName(code, name, industry = "") {
    ensureLoaded();
    const nc = normalizeStockCode(code);
    if (!nc) return "";
    const nm = String(name || "").trim();
    const ind = String(industry || "").trim();
    let changed = false;
    if (nm && !isPlaceholderStockName(nm, nc)) {
        if (nameMap.get(nc) !== nm) {
            nameMap.set(nc, nm);
            changed = true;
        }
    }
    if (ind && ind !== "主板" && ind !== "--") {
        if (industryMap.get(nc) !== ind) {
            industryMap.set(nc, ind);
            changed = true;
        }
    }
    if (changed) scheduleFlush();
    return nameMap.get(nc) || BUILTIN_STOCK_NAMES[nc] || "";
}

export function rememberStockList(items) {
    if (!Array.isArray(items) || !items.length) return;
    for (const it of items) {
        if (!it || typeof it !== "object") continue;
        const c = it.code || it.stock_code;
        const n = it.name || it.stock_name;
        const ind = it.industry || it.board_name || "";
        if (c && n) rememberStockName(c, n, ind);
    }
}

export function resolveStockName(code, preferredName = "") {
    ensureLoaded();
    const nc = normalizeStockCode(code);
    const pref = String(preferredName || "").trim();
    if (pref && !isPlaceholderStockName(pref, nc)) {
        rememberStockName(nc, pref);
        return pref;
    }
    if (nc && nameMap.has(nc)) return nameMap.get(nc);
    if (nc && BUILTIN_STOCK_NAMES[nc]) return BUILTIN_STOCK_NAMES[nc];
    return "";
}

export function resolveStockIndustry(code, preferredIndustry = "") {
    ensureLoaded();
    const nc = normalizeStockCode(code);
    const pref = String(preferredIndustry || "").trim();
    if (pref && pref !== "--") {
        if (pref !== "主板") rememberStockName(nc, "", pref);
        return pref;
    }
    return (nc && industryMap.get(nc)) || "";
}

export function formatStockDisplayTitle(code, preferredName = "") {
    const nc = normalizeStockCode(code);
    const nm = resolveStockName(nc, preferredName);
    return nm || (nc ? `代码 ${nc}` : "--");
}
