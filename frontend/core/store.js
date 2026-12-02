/**
 * 全局轻量响应式 Store 与跨页导航事件总线
 */

export const REPLAY_SUPPORTED_TABS = new Set([
    "index",
    "mrdi",
    "intraday",
    "review",
    "focus",
    "stock",
    "atlas",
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
    intradayData: null,
    atlasData: null,
};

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
 * 跨模块导航到个股分析页并加载指定股票
 * @param {string} code
 */
export function navigateToStock(code) {
    emit("nav:stock", { code });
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

