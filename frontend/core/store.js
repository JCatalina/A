/**
 * 全局轻量响应式 Store 与跨页导航事件总线
 */

import { rememberStockName, normalizeStockCode } from "./stock_meta.js";

export const ORIGIN_STORAGE_KEY = "aquant_last_origin_v1";

export const REPLAY_SUPPORTED_TABS = new Set([
    "index",
    "mrdi",
    "intraday",
    "review",
    "focus",
    "stock",
    "atlas",
    "volume_surge",
]);

export const store = {
    activeTab: "index",         // index | us | mrdi | news | intraday | review | focus | stock | atlas | guide
    macroSubView: "single",     // single | resonance | volume_pulse
    selectedDate: null,         // null=实时/最新, "YYYY-MM-DD"=历史交易日全局回放
    latestTradingDate: null,    // 最近交易日（来自 /api/market/trading-dates）
    tradingDates: [],           // 最近交易日列表及本地存档覆盖信息
    currentStockCode: "600519",
    currentPeriod: "daily",
    currentSubchart: "MACD",
    currentStockData: null,
    currentScreenerStrategy: "ALL",
    scanActive: false,

    currentMacroSymbol: "sh000001",
    currentMacroScale: "240",
    currentMacroData: null,

    currentUsSymbol: "usdji",
    currentUsScale: "day",
    currentUsData: null,

    currentMrdiSymbol: "sh000001",
    currentMrdiData: null,

    resonanceData: null,
    reboundPicksData: null,
    volumePulseData: null,
    bottomSignalData: null,
    intradayData: null,
    atlasData: null,
    volumeSurgeData: null,
    lastNonStockOrigin: null,   // { tabKey, label, macroSubView, scrollY, sourceCode, historyDepth, ts }
    pendingScrollRestore: null, // { tabKey, scrollY, sourceCode }
};

export function persistOrigin(origin) {
    try {
        if (typeof sessionStorage === "undefined") return;
        if (origin && origin.tabKey && origin.tabKey !== "stock") {
            sessionStorage.setItem(ORIGIN_STORAGE_KEY, JSON.stringify(origin));
        } else {
            sessionStorage.removeItem(ORIGIN_STORAGE_KEY);
        }
    } catch (_) {}
}

export function loadPersistedOrigin() {
    try {
        if (typeof sessionStorage === "undefined") return null;
        const raw = sessionStorage.getItem(ORIGIN_STORAGE_KEY);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || !parsed.tabKey || parsed.tabKey === "stock") return null;
        return parsed;
    } catch (_) {
        return null;
    }
}

export function getWorkspaceLabel(tabKey, macroSubView = "single") {
    if (tabKey === "index") {
        if (macroSubView === "resonance") return "六指数共振";
        if (macroSubView === "volume_pulse") return "分时量价脉搏";
        if (macroSubView === "bottom") return "周期底部雷达";
        return "大盘研判";
    }
    const map = {
        us: "美股研判",
        mrdi: "MRDI 动量共振",
        news: "金融消息面",
        intraday: "盘中情绪",
        review: "A股复盘",
        focus: "明日重点",
        atlas: "图谱选股",
        volume_surge: "放量选股",
        guide: "专业解说",
        stock: "个股量化看板",
    };
    return map[tabKey] || "大盘研判";
}

const listeners = new Map();

export function on(eventName, handler) {
    if (!listeners.has(eventName)) {
        listeners.set(eventName, new Set());
    }
    listeners.get(eventName).add(handler);
    return () => off(eventName, handler);
}

export function off(eventName, handler) {
    listeners.get(eventName)?.delete(handler);
}

export function emit(eventName, payload) {
    const handlers = listeners.get(eventName);
    if (!handlers) return;
    for (const fn of [...handlers]) {
        try {
            fn(payload);
        } catch (err) {
            console.error(`[store] event "${eventName}" handler error:`, err);
        }
    }
}

/**
 * 跨模块导航到指定主工作区
 * @param {string} tabKey
 * @param {object} [opts]
 */
export function navigateTo(tabKey, opts = {}) {
    emit("nav:go", { tabKey, opts });
}

/**
 * 跨模块导航到个股分析页并加载指定股票（可附带名称/行业/来源锚点等元数据实现 0ms 标题呈现）
 * @param {string} code
 * @param {{name?: string, industry?: string, sourceCode?: string}} [meta]
 */
export function navigateToStock(code, meta = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return;
    if (meta?.name || meta?.industry) {
        rememberStockName(cleanCode, meta.name || "", meta.industry || "");
    }
    emit("nav:stock", { code: cleanCode, meta: meta || {} });
}

/**
 * 打开右侧宽幅「👁 个股速览抽屉」而不离开当前选股列表
 * @param {string} code
 * @param {{name?: string, industry?: string, period?: string}} [meta]
 */
export function openStockQuickView(code, meta = {}) {
    const cleanCode = normalizeStockCode(code);
    if (!cleanCode) return;
    if (meta?.name || meta?.industry) {
        rememberStockName(cleanCode, meta.name || "", meta.industry || "");
    }
    emit("stock:quick-view", { code: cleanCode, opts: meta || {} });
}

/**
 * 从个股看板一键直达跳出前的非个股来源工作区，并恢复其滚动位置
 */
export function returnToOriginWorkspace() {
    emit("nav:return-origin");
}

/**
 * 跨模块导航到大盘研判页（A股或美股）并切换到指定指数
 * @param {string} symbol
 * @param {string} [market='cn']
 */
export function navigateToMacroIndex(symbol, market = "cn") {
    emit("nav:macro-index", { symbol, market });
}

/**
 * 跨模块导航到大盘研判的指定子视图（single | resonance | volume_pulse）
 * @param {string} subView
 */
export function navigateToMacroSubView(subView) {
    emit("nav:macro-subview", { subView });
}

/**
 * 全局切换历史交易日回放（null 表示恢复实时模式）
 * @param {string | null} dateStr
 * @returns {string | null}
 */
export function setSelectedDate(dateStr) {
    const raw = typeof dateStr === "string" ? dateStr.trim().slice(0, 10) : "";
    const next = /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : null;
    const prev = store.selectedDate;
    if (next === prev) return next;
    store.selectedDate = next;
    emit("date:changed", { date: next, prev });
    return next;
}

