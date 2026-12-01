/**
 * 全局轻量响应式 Store 与跨页导航事件总线
 */

export const store = {
    activeTab: "index",         // index | us | mrdi | news | intraday | review | focus | stock | guide
    macroSubView: "single",     // single | resonance | volume_pulse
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

