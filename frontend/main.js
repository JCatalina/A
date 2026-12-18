/**
 * A-QUANT MASTER 前端模块化应用入口（按需挂载 Keep-Alive 工作区 + Hash 路由 + 智能轮询）
 */
import { store, on, setSelectedDate, REPLAY_SUPPORTED_TABS, getWorkspaceLabel } from "./core/store.js";
import { resizeAllCharts } from "./core/charts.js";
import { notifyTabActivated, startPoller, setWorkspacePollingPaused } from "./core/poller.js";
import { initStockQuickDrawer, closeStockQuickDrawer } from "./core/stock_drawer.js";
import { mountHeader } from "./pages/header.js";
import * as macroPage from "./pages/macro/index.js";
import * as usPage from "./pages/us_macro/index.js";
import * as mrdiPage from "./pages/mrdi/index.js";
import * as newsPage from "./pages/news/index.js";
import * as intradayPage from "./pages/intraday/index.js";
import * as reviewPage from "./pages/report/review_view.js";
import * as focusPage from "./pages/report/focus_view.js";
import * as stockPage from "./pages/stock/index.js";
import * as atlasPage from "./pages/atlas/index.js";
import * as volumeSurgePage from "./pages/volume_surge/index.js";
import * as guidePage from "./pages/guide/index.js";

export const WORKSPACE_REGISTRY = {
    index: { tabId: "tabIndexView", wsId: "indexWorkspace", display: "flex", mod: macroPage },
    us: { tabId: "tabUsView", wsId: "usWorkspace", display: "flex", mod: usPage },
    mrdi: { tabId: "tabMrdiView", wsId: "mrdiWorkspace", display: "flex", mod: mrdiPage },
    news: { tabId: "tabNewsView", wsId: "newsWorkspace", display: "flex", mod: newsPage },
    intraday: { tabId: "tabIntradayView", wsId: "intradayWorkspace", display: "flex", mod: intradayPage },
    review: { tabId: "tabReviewView", wsId: "reviewWorkspace", display: "flex", mod: reviewPage },
    focus: { tabId: "tabFocusView", wsId: "focusWorkspace", display: "flex", mod: focusPage },
    stock: { tabId: "tabStockView", wsId: "stockWorkspace", display: "grid", mod: stockPage },
    atlas: { tabId: "tabAtlasView", wsId: "atlasWorkspace", display: "flex", mod: atlasPage },
    volume_surge: { tabId: "tabVolumeSurgeView", wsId: "volumeSurgeWorkspace", display: "flex", mod: volumeSurgePage },
    guide: { tabId: "tabGuideView", wsId: "guideWorkspace", display: "flex", mod: guidePage },
};

const mountedWorkspaces = new Map();
let appStarted = false;

export function parseHashRoute(hashStr = "") {
    const cleaned = String(hashStr || "").replace(/^#\/?/, "").trim();
    const qIdx = cleaned.indexOf("?");
    const raw = (qIdx >= 0 ? cleaned.slice(0, qIdx) : cleaned).trim();
    const queryStr = qIdx >= 0 ? cleaned.slice(qIdx + 1) : "";
    let dateOpt = null;
    if (queryStr) {
        const params = new URLSearchParams(queryStr);
        const d = (params.get("date") || "").trim();
        if (/^\d{4}-\d{2}-\d{2}$/.test(d)) {
            dateOpt = d;
        }
    }
    const attach = (tab, opts = {}) => {
        if (dateOpt) opts.date = dateOpt;
        return { tab, opts };
    };

    if (!raw || raw === "macro" || raw === "macro/single") {
        return attach("index", { subView: "single" });
    }
    if (raw === "macro/resonance") return attach("index", { subView: "resonance" });
    if (raw === "macro/pulse") return attach("index", { subView: "volume_pulse" });
    if (raw === "macro/bottom") return attach("index", { subView: "bottom" });
    if (raw === "us") return attach("us");
    if (raw === "mrdi") return attach("mrdi");
    if (raw === "news") return attach("news");
    if (raw === "intraday") return attach("intraday");
    if (raw === "review") return attach("review");
    if (raw === "focus") return attach("focus");
    if (raw === "guide") return attach("guide");
    if (raw === "atlas") return attach("atlas");
    if (raw === "volume-surge") return attach("volume_surge");
    if (raw === "stock") return attach("stock");
    if (raw.startsWith("stock/")) {
        const code = decodeURIComponent(raw.slice(6).trim());
        return attach("stock", code ? { code } : {});
    }
    return attach("index", { subView: "single" });
}

export function buildHashRoute(tabKey, opts = {}) {
    let base = "#/macro";
    if (tabKey === "index") {
        const sv = opts.subView ?? store.macroSubView;
        if (sv === "resonance") base = "#/macro/resonance";
        else if (sv === "volume_pulse") base = "#/macro/pulse";
        else if (sv === "bottom") base = "#/macro/bottom";
    } else if (tabKey === "stock") {
        const c = opts.code || store.currentStockCode;
        base = c ? `#/stock/${encodeURIComponent(c)}` : "#/stock";
    } else if (tabKey === "volume_surge") {
        base = "#/volume-surge";
    } else if (WORKSPACE_REGISTRY[tabKey]) {
        base = `#/${tabKey}`;
    }
    const d = opts.date !== undefined ? opts.date : store.selectedDate;
    return d ? `${base}?date=${encodeURIComponent(d)}` : base;
}

export function updateReplayNotice() {
    const notice = document.getElementById("globalReplayNotice");
    const noticeText = document.getElementById("globalReplayNoticeText");
    if (!notice || !noticeText) return;
    const d = store.selectedDate;
    if (!d) {
        notice.style.display = "none";
        return;
    }
    if (REPLAY_SUPPORTED_TABS.has(store.activeTab)) {
        noticeText.textContent = `当前全局锁定历史交易日 ${d} 复盘模式，已暂停工作区自动轮询并隔离实时报价。`;
    } else {
        noticeText.textContent = `当前处于历史回放日 ${d}（本视图维持最新视角）；切至「复盘日报 / 盘中情绪 / 明日重点 / 大盘 / MRDI / 个股 / 图谱选股 / 放量选股」生效历史快照。`;
    }
    notice.style.display = "flex";
}

export function switchWorkspace(tabKey, opts = {}) {
    const rootEl = document.getElementById("workspaceRoot");
    if (!rootEl) return;
    const targetKey = WORKSPACE_REGISTRY[tabKey] ? tabKey : "index";
    const entry = WORKSPACE_REGISTRY[targetKey];

    const prevKey = store.activeTab;
    if (prevKey && prevKey !== "stock" && targetKey === "stock") {
        store.lastNonStockOrigin = {
            tabKey: prevKey,
            macroSubView: store.macroSubView || "single",
            label: getWorkspaceLabel(prevKey, store.macroSubView),
            scrollY: (typeof window !== "undefined" && Number.isFinite(window.scrollY)) ? window.scrollY : 0,
        };
    }

    if (prevKey && prevKey !== targetKey && mountedWorkspaces.has(prevKey)) {
        try {
            WORKSPACE_REGISTRY[prevKey]?.mod?.onLeave?.();
        } catch (err) {
            console.warn("[main] onLeave error:", prevKey, err);
        }
    }

    if (!mountedWorkspaces.has(targetKey)) {
        const node = entry.mod.mount(rootEl);
        if (node) mountedWorkspaces.set(targetKey, node);
    }

    for (const [key, reg] of Object.entries(WORKSPACE_REGISTRY)) {
        document.getElementById(reg.tabId)?.classList.toggle("active", key === targetKey);
        const wsEl = mountedWorkspaces.get(key) || document.getElementById(reg.wsId);
        if (wsEl) {
            wsEl.style.display = key === targetKey ? reg.display : "none";
        }
    }

    store.activeTab = targetKey;
    notifyTabActivated(targetKey);
    updateReplayNotice();

    try {
        entry.mod.onEnter?.({ ...opts, date: store.selectedDate });
    } catch (err) {
        console.warn("[main] onEnter error:", targetKey, err);
    }

    const canRestoreScroll = (opts.restoreScroll || (opts.fromHash && prevKey === "stock"))
        && targetKey !== "stock"
        && store.lastNonStockOrigin?.tabKey === targetKey;
    if (canRestoreScroll && typeof window !== "undefined" && typeof window.scrollTo === "function") {
        const restoreY = Number(store.lastNonStockOrigin.scrollY || 0);
        setTimeout(() => {
            try { window.scrollTo({ top: restoreY, behavior: "auto" }); } catch (_) {}
        }, 50);
    }

    if (!opts.fromHash && typeof window !== "undefined" && window.location) {
        const nextHash = buildHashRoute(targetKey, opts);
        if (window.location.hash !== nextHash) {
            if (opts.historyMode === "push" && typeof window.history?.pushState === "function") {
                window.history.pushState(null, "", nextHash);
            } else if (typeof window.history?.replaceState === "function") {
                window.history.replaceState(null, "", nextHash);
            } else {
                window.location.hash = nextHash;
            }
        }
    }
}

export function bootstrapApp() {
    if (appStarted) return;
    appStarted = true;

    mountHeader();
    initStockQuickDrawer();

    for (const [key, reg] of Object.entries(WORKSPACE_REGISTRY)) {
        document.getElementById(reg.tabId)?.addEventListener("click", () => {
            closeStockQuickDrawer();
            switchWorkspace(key, { historyMode: "push" });
        });
    }

    on("nav:go", ({ tabKey, opts }) => {
        closeStockQuickDrawer();
        switchWorkspace(tabKey, { historyMode: "push", ...(opts || {}) });
    });
    on("nav:stock", ({ code }) => {
        closeStockQuickDrawer();
        switchWorkspace("stock", { code, historyMode: "push" });
    });
    on("nav:return-origin", () => {
        closeStockQuickDrawer();
        const ori = store.lastNonStockOrigin;
        if (ori && ori.tabKey && ori.tabKey !== "stock") {
            switchWorkspace(ori.tabKey, {
                subView: ori.tabKey === "index" ? ori.macroSubView : undefined,
                restoreScroll: true,
                historyMode: "push",
            });
        } else {
            switchWorkspace("atlas", { historyMode: "push" });
        }
    });
    on("nav:macro-index", ({ symbol, market }) => {
        closeStockQuickDrawer();
        if (market === "us") {
            switchWorkspace("us", { symbol, historyMode: "push" });
        } else {
            switchWorkspace("index", { symbol, subView: "single", historyMode: "push" });
        }
    });
    on("nav:macro-subview", ({ subView }) => {
        closeStockQuickDrawer();
        switchWorkspace("index", { subView, historyMode: "push" });
    });
    on("macro:subview-changed", (subView) => {
        if (store.activeTab !== "index" || typeof window === "undefined") return;
        const nextHash = buildHashRoute("index", { subView });
        if (window.location.hash !== nextHash) {
            if (typeof window.history?.pushState === "function") {
                window.history.pushState(null, "", nextHash);
            } else if (typeof window.history?.replaceState === "function") {
                window.history.replaceState(null, "", nextHash);
            }
        }
    });
    on("date:changed", ({ date }) => {
        setWorkspacePollingPaused(Boolean(date));
        updateReplayNotice();
        if (typeof window !== "undefined" && window.location) {
            const nextHash = buildHashRoute(store.activeTab, { date });
            if (window.location.hash !== nextHash && typeof window.history?.replaceState === "function") {
                window.history.replaceState(null, "", nextHash);
            }
        }
        const reg = WORKSPACE_REGISTRY[store.activeTab];
        if (reg && mountedWorkspaces.has(store.activeTab)) {
            try {
                if (typeof reg.mod.onDateChange === "function") {
                    reg.mod.onDateChange(date);
                } else {
                    reg.mod.onEnter?.({ date });
                }
            } catch (err) {
                console.warn("[main] onDateChange error:", store.activeTab, err);
            }
        }
    });

    if (typeof window !== "undefined") {
        let lastBrowserHash = "";
        const syncFromLocation = () => {
            const curHash = window.location?.hash || "";
            if (curHash === lastBrowserHash) return;
            lastBrowserHash = curHash;
            closeStockQuickDrawer();
            const { tab, opts } = parseHashRoute(curHash);
            if ((opts.date || null) !== store.selectedDate) {
                setSelectedDate(opts.date || null);
            }
            switchWorkspace(tab, { ...opts, fromHash: true });
        };
        window.addEventListener("hashchange", syncFromLocation);
        window.addEventListener("popstate", syncFromLocation);
        window.addEventListener("resize", () => {
            resizeAllCharts();
        });
    }

    const initial = parseHashRoute(typeof window !== "undefined" ? window.location.hash : "");
    if (initial.opts.date) {
        setSelectedDate(initial.opts.date);
    }
    setWorkspacePollingPaused(Boolean(store.selectedDate));
    switchWorkspace(initial.tab, { ...initial.opts, fromHash: true });
    updateReplayNotice();
    startPoller();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootstrapApp);
    } else {
        bootstrapApp();
    }
}

