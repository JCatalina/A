/**
 * A-QUANT MASTER 前端模块化应用入口（按需挂载 Keep-Alive 工作区 + Hash 路由 + 智能轮询）
 */
import { store, on } from "./core/store.js";
import { resizeAllCharts } from "./core/charts.js";
import { notifyTabActivated, startPoller } from "./core/poller.js";
import { mountHeader } from "./pages/header.js";
import * as macroPage from "./pages/macro/index.js";
import * as usPage from "./pages/us_macro/index.js";
import * as mrdiPage from "./pages/mrdi/index.js";
import * as newsPage from "./pages/news/index.js";
import * as intradayPage from "./pages/intraday/index.js";
import * as reviewPage from "./pages/report/review_view.js";
import * as focusPage from "./pages/report/focus_view.js";
import * as stockPage from "./pages/stock/index.js";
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
    guide: { tabId: "tabGuideView", wsId: "guideWorkspace", display: "flex", mod: guidePage },
};

const mountedWorkspaces = new Map();
let appStarted = false;

export function parseHashRoute(hashStr = "") {
    const raw = String(hashStr || "").replace(/^#\/?/, "").trim();
    if (!raw || raw === "macro" || raw === "macro/single") {
        return { tab: "index", opts: { subView: "single" } };
    }
    if (raw === "macro/resonance") return { tab: "index", opts: { subView: "resonance" } };
    if (raw === "macro/pulse") return { tab: "index", opts: { subView: "volume_pulse" } };
    if (raw === "us") return { tab: "us", opts: {} };
    if (raw === "mrdi") return { tab: "mrdi", opts: {} };
    if (raw === "news") return { tab: "news", opts: {} };
    if (raw === "intraday") return { tab: "intraday", opts: {} };
    if (raw === "review") return { tab: "review", opts: {} };
    if (raw === "focus") return { tab: "focus", opts: {} };
    if (raw === "guide") return { tab: "guide", opts: {} };
    if (raw === "stock") return { tab: "stock", opts: {} };
    if (raw.startsWith("stock/")) {
        const code = decodeURIComponent(raw.slice(6).trim());
        return { tab: "stock", opts: code ? { code } : {} };
    }
    return { tab: "index", opts: { subView: "single" } };
}

export function buildHashRoute(tabKey, opts = {}) {
    if (tabKey === "index") {
        const sv = opts.subView ?? store.macroSubView;
        if (sv === "resonance") return "#/macro/resonance";
        if (sv === "volume_pulse") return "#/macro/pulse";
        return "#/macro";
    }
    if (tabKey === "stock") {
        const c = opts.code || store.currentStockCode;
        return c ? `#/stock/${encodeURIComponent(c)}` : "#/stock";
    }
    if (WORKSPACE_REGISTRY[tabKey]) return `#/${tabKey}`;
    return "#/macro";
}

export function switchWorkspace(tabKey, opts = {}) {
    const rootEl = document.getElementById("workspaceRoot");
    if (!rootEl) return;
    const targetKey = WORKSPACE_REGISTRY[tabKey] ? tabKey : "index";
    const entry = WORKSPACE_REGISTRY[targetKey];

    const prevKey = store.activeTab;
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

    try {
        entry.mod.onEnter?.(opts);
    } catch (err) {
        console.warn("[main] onEnter error:", targetKey, err);
    }

    if (!opts.fromHash && typeof window !== "undefined" && window.location) {
        const nextHash = buildHashRoute(targetKey, opts);
        if (window.location.hash !== nextHash) {
            if (typeof window.history?.replaceState === "function") {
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

    for (const [key, reg] of Object.entries(WORKSPACE_REGISTRY)) {
        document.getElementById(reg.tabId)?.addEventListener("click", () => {
            switchWorkspace(key);
        });
    }

    on("nav:go", ({ tabKey, opts }) => switchWorkspace(tabKey, opts || {}));
    on("nav:stock", ({ code }) => switchWorkspace("stock", { code }));
    on("nav:macro-index", ({ symbol, market }) => {
        if (market === "us") {
            switchWorkspace("us", { symbol });
        } else {
            switchWorkspace("index", { symbol, subView: "single" });
        }
    });
    on("nav:macro-subview", ({ subView }) => {
        switchWorkspace("index", { subView });
    });
    on("macro:subview-changed", (subView) => {
        if (store.activeTab !== "index" || typeof window === "undefined") return;
        const nextHash = buildHashRoute("index", { subView });
        if (window.location.hash !== nextHash && typeof window.history?.replaceState === "function") {
            window.history.replaceState(null, "", nextHash);
        }
    });

    if (typeof window !== "undefined") {
        window.addEventListener("hashchange", () => {
            const { tab, opts } = parseHashRoute(window.location.hash);
            switchWorkspace(tab, { ...opts, fromHash: true });
        });
        window.addEventListener("resize", () => {
            resizeAllCharts();
        });
    }

    const initial = parseHashRoute(typeof window !== "undefined" ? window.location.hash : "");
    switchWorkspace(initial.tab, { ...initial.opts, fromHash: true });
    startPoller();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootstrapApp);
    } else {
        bootstrapApp();
    }
}

