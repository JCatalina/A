/**
 * A-QUANT MASTER 前端模块化应用入口（按需挂载 Keep-Alive 工作区 + Hash 路由 + 精确来源返回栈 + 智能轮询）
 */
import {
    store,
    on,
    setSelectedDate,
    REPLAY_SUPPORTED_TABS,
    getWorkspaceLabel,
    persistOrigin,
    loadPersistedOrigin,
} from "./core/store.js";
import { normalizeStockCode } from "./core/stock_meta.js";
import { resizeAllCharts } from "./core/charts.js";
import { initDisclosures } from "./core/collapsible.js";
import { notifyTabActivated, startPoller, setWorkspacePollingPaused } from "./core/poller.js";
import { connectRealtime, reportActiveTab } from "./core/realtime.js";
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
let lastBrowserHash = "";
let cancelScrollRestore = null;
let pendingOriginRestore = null;
let backFallbackTimer = null;

function updateBrowserHash(nextHash, mode = "replace", stateObj = null) {
    if (typeof window === "undefined" || !window.location) return;
    if (window.location.hash !== nextHash) {
        if (mode === "push" && typeof window.history?.pushState === "function") {
            window.history.pushState(stateObj, "", nextHash);
        } else if (typeof window.history?.replaceState === "function") {
            window.history.replaceState(stateObj, "", nextHash);
        } else {
            window.location.hash = nextHash;
        }
    } else if (stateObj && typeof window.history?.replaceState === "function") {
        window.history.replaceState(stateObj, "", nextHash);
    }
    lastBrowserHash = window.location.hash || nextHash;
}

function findOriginAnchorEl(targetKey, code) {
    const clean = normalizeStockCode(code);
    if (!clean || typeof document === "undefined") return null;
    const reg = WORKSPACE_REGISTRY[targetKey];
    const scope = (reg && document.getElementById(reg.wsId)) || document;
    if (typeof scope.querySelector !== "function") return null;
    const selectors = [
        `.atlas-stock-card[data-code="${clean}"]`,
        `tr[data-watch-code="${clean}"]`,
        `tr:has([data-vs-open-stock="${clean}"])`,
        `[data-vs-open-stock="${clean}"]`,
        `[data-jump-code="${clean}"]`,
        `[data-jump-stock="${clean}"]`,
        `[data-fa-jump="${clean}"]`,
    ];
    for (const sel of selectors) {
        try {
            const el = scope.querySelector(sel);
            if (el) return el;
        } catch (_) {
            // 兼容不支持 :has() 的环境
        }
    }
    return null;
}

function flashAnchorElement(el) {
    if (!el || !el.classList) return;
    el.classList.remove("origin-return-flash");
    void el.offsetWidth;
    el.classList.add("origin-return-flash");
    setTimeout(() => {
        try { el.classList.remove("origin-return-flash"); } catch (_) {}
    }, 1900);
}

function restoreWorkspaceScroll(origin) {
    if (typeof window === "undefined" || typeof window.scrollTo !== "function") return;
    if (cancelScrollRestore) {
        cancelScrollRestore();
        cancelScrollRestore = null;
    }

    const targetY = Math.max(0, Number(origin?.scrollY || 0));
    const targetKey = origin?.tabKey || "";
    const sourceCode = origin?.sourceCode || "";
    let cancelled = false;
    const timers = [];

    const cleanup = () => {
        cancelled = true;
        timers.forEach((id) => clearTimeout(id));
        if (typeof window.removeEventListener === "function") {
            window.removeEventListener("wheel", onUserInteract);
            window.removeEventListener("touchstart", onUserInteract);
            window.removeEventListener("keydown", onUserKey);
        }
    };
    const onUserInteract = () => cleanup();
    const onUserKey = (e) => {
        if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e?.key)) {
            cleanup();
        }
    };

    if (typeof window.addEventListener === "function") {
        window.addEventListener("wheel", onUserInteract, { passive: true, once: true });
        window.addEventListener("touchstart", onUserInteract, { passive: true, once: true });
        window.addEventListener("keydown", onUserKey, { passive: true });
    }
    cancelScrollRestore = cleanup;

    const applyScroll = (isFinal = false) => {
        if (cancelled) return;
        try {
            window.scrollTo({ top: targetY, behavior: "auto" });
        } catch (_) {}
        if (isFinal && sourceCode) {
            const anchorEl = findOriginAnchorEl(targetKey, sourceCode);
            if (anchorEl) {
                flashAnchorElement(anchorEl);
                try {
                    const rect = anchorEl.getBoundingClientRect?.();
                    const vh = window.innerHeight || 800;
                    if (rect && (rect.bottom < 0 || rect.top > vh)) {
                        anchorEl.scrollIntoView?.({ behavior: "auto", block: "center" });
                    }
                } catch (_) {}
            }
        }
        if (isFinal) cleanup();
    };

    if (typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => requestAnimationFrame(() => applyScroll(false)));
    }
    timers.push(setTimeout(() => applyScroll(false), 90));
    timers.push(setTimeout(() => applyScroll(true), 240));
}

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
    if (backFallbackTimer) {
        clearTimeout(backFallbackTimer);
        backFallbackTimer = null;
    }
    const targetKey = WORKSPACE_REGISTRY[tabKey] ? tabKey : "index";
    const entry = WORKSPACE_REGISTRY[targetKey];

    const prevKey = store.activeTab;
    const curScrollY = (typeof window !== "undefined" && Number.isFinite(window.scrollY)) ? window.scrollY : 0;

    // 捕获来源工作区完整快照（含子视图、滚动位置、点击锚点代码与历史栈深度）
    if (prevKey && prevKey !== "stock" && targetKey === "stock") {
        const ori = {
            tabKey: prevKey,
            macroSubView: store.macroSubView || "single",
            label: getWorkspaceLabel(prevKey, store.macroSubView),
            scrollY: curScrollY,
            sourceCode: opts.code ? normalizeStockCode(opts.code) : (opts.meta?.sourceCode || null),
            historyDepth: opts.historyMode === "push" ? 1 : 0,
            ts: Date.now(),
        };
        store.lastNonStockOrigin = ori;
        persistOrigin(ori);
    } else if (prevKey === "stock" && targetKey === "stock" && store.lastNonStockOrigin) {
        // 在个股看板内连续切换其他股票：保留最初的非个股来源页与滚动位置，只累计 historyDepth
        if (opts.historyMode === "push") {
            const nextDepth = Math.min(50, Number(store.lastNonStockOrigin.historyDepth || 0) + 1);
            store.lastNonStockOrigin = { ...store.lastNonStockOrigin, historyDepth: nextDepth };
            persistOrigin(store.lastNonStockOrigin);
        }
    }

    const restoreCandidate = pendingOriginRestore || (
        (opts.restoreScroll || (opts.fromHash && prevKey === "stock"))
        && targetKey !== "stock"
        && store.lastNonStockOrigin?.tabKey === targetKey
            ? { ...store.lastNonStockOrigin }
            : null
    );
    pendingOriginRestore = null;

    if (prevKey && prevKey !== targetKey && mountedWorkspaces.has(prevKey)) {
        try {
            WORKSPACE_REGISTRY[prevKey]?.mod?.onLeave?.();
        } catch (err) {
            console.warn("[main] onLeave error:", prevKey, err);
        }
    }

    if (!mountedWorkspaces.has(targetKey)) {
        const node = entry.mod.mount(rootEl);
        if (node) {
            mountedWorkspaces.set(targetKey, node);
            initDisclosures(node);
        }
    }

    for (const [key, reg] of Object.entries(WORKSPACE_REGISTRY)) {
        document.getElementById(reg.tabId)?.classList.toggle("active", key === targetKey);
        const wsEl = mountedWorkspaces.get(key) || document.getElementById(reg.wsId);
        if (wsEl) {
            wsEl.style.display = key === targetKey ? reg.display : "none";
        }
    }
    // 同步移动端底部导航与「更多」抽屉激活态
    const primaryMobTabs = new Set(["index", "intraday", "atlas", "stock"]);
    document.querySelectorAll("#mobileBottomNav [data-mob-tab]").forEach((btn) => {
        btn.classList?.toggle?.("active", btn.dataset?.mobTab === targetKey);
    });
    document.getElementById("mobileMoreNavBtn")?.classList?.toggle?.("active", !primaryMobTabs.has(targetKey));
    document.querySelectorAll("#mobileMoreSheet [data-mob-tab]").forEach((btn) => {
        btn.classList?.toggle?.("active", btn.dataset?.mobTab === targetKey);
    });

    store.activeTab = targetKey;
    notifyTabActivated(targetKey);
    reportActiveTab(targetKey);
    updateReplayNotice();

    const shouldRestoreOrigin = Boolean(
        restoreCandidate
        && restoreCandidate.tabKey === targetKey
        && targetKey !== "stock"
    );

    // 若返回的是大盘子视图，确保恢复到原 subView（防止 hash 与 store 不一致）
    const enterOpts = { ...opts, date: store.selectedDate };
    if (shouldRestoreOrigin && targetKey === "index" && restoreCandidate.macroSubView && !enterOpts.subView) {
        enterOpts.subView = restoreCandidate.macroSubView;
    }
    if (shouldRestoreOrigin) {
        enterOpts.returningFromStock = true;
    }

    try {
        entry.mod.onEnter?.(enterOpts);
    } catch (err) {
        console.warn("[main] onEnter error:", targetKey, err);
    }

    if (shouldRestoreOrigin) {
        restoreWorkspaceScroll(restoreCandidate);
    } else if (prevKey !== "stock" && targetKey === "stock" && typeof window !== "undefined" && typeof window.scrollTo === "function") {
        // 从任意长列表深处进入个股看板时，立即滚回顶部以便 0ms 看到个股标题卡片（来源 scrollY 已提前保存）
        try { window.scrollTo({ top: 0, behavior: "auto" }); } catch (_) {}
    }

    if (!opts.fromHash && typeof window !== "undefined" && window.location) {
        const nextHash = buildHashRoute(targetKey, enterOpts);
        const stateObj = targetKey === "stock" && store.lastNonStockOrigin
            ? { aqmFromTab: store.lastNonStockOrigin.tabKey, aqmOrigin: store.lastNonStockOrigin }
            : { aqmTab: targetKey };
        updateBrowserHash(nextHash, opts.historyMode === "push" ? "push" : "replace", stateObj);
    }
}

export function bootstrapApp() {
    if (appStarted) return;
    appStarted = true;

    if (typeof window !== "undefined" && window.location) {
        lastBrowserHash = window.location.hash || "";
    }

    mountHeader();
    initStockQuickDrawer();

    for (const [key, reg] of Object.entries(WORKSPACE_REGISTRY)) {
        document.getElementById(reg.tabId)?.addEventListener("click", () => {
            closeStockQuickDrawer();
            switchWorkspace(key, { historyMode: "push" });
        });
    }

    // 绑定移动端底部导航与「更多」抽屉
    const mobMask = document.getElementById("mobileMoreMask");
    const mobSheet = document.getElementById("mobileMoreSheet");
    const closeMobSheet = () => {
        mobMask?.classList?.remove?.("is-open");
        mobSheet?.classList?.remove?.("is-open");
    };
    document.getElementById("mobileMoreNavBtn")?.addEventListener("click", () => {
        const willOpen = !mobSheet?.classList?.contains?.("is-open");
        mobMask?.classList?.toggle?.("is-open", willOpen);
        mobSheet?.classList?.toggle?.("is-open", willOpen);
    });
    mobMask?.addEventListener("click", closeMobSheet);
    document.getElementById("mobileMoreCloseBtn")?.addEventListener("click", closeMobSheet);
    document.querySelectorAll("[data-mob-tab]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const tabKey = btn.dataset?.mobTab;
            closeMobSheet();
            closeStockQuickDrawer();
            if (tabKey) switchWorkspace(tabKey, { historyMode: "push" });
        });
    });

    on("nav:go", ({ tabKey, opts }) => {
        closeStockQuickDrawer();
        switchWorkspace(tabKey, { historyMode: "push", ...(opts || {}) });
    });
    on("nav:stock", ({ code, meta }) => {
        closeStockQuickDrawer();
        switchWorkspace("stock", { code, meta: meta || {}, historyMode: "push" });
    });
    on("nav:hash-synced", (h) => {
        if (typeof h === "string") lastBrowserHash = h;
    });
    on("nav:return-origin", () => {
        closeStockQuickDrawer();
        const ori = store.lastNonStockOrigin || loadPersistedOrigin();
        if (ori && ori.tabKey && ori.tabKey !== "stock") {
            store.lastNonStockOrigin = ori;
            const canUseHistoryBack = Boolean(
                Number(ori.historyDepth) === 1
                && typeof window !== "undefined"
                && window.history?.state?.aqmFromTab === ori.tabKey
                && typeof window.history?.back === "function"
            );
            if (canUseHistoryBack) {
                pendingOriginRestore = { ...ori };
                window.history.back();
                backFallbackTimer = setTimeout(() => {
                    backFallbackTimer = null;
                    if (store.activeTab === "stock") {
                        pendingOriginRestore = null;
                        switchWorkspace(ori.tabKey, {
                            subView: ori.tabKey === "index" ? ori.macroSubView : undefined,
                            restoreScroll: true,
                            historyMode: "replace",
                        });
                    }
                }, 140);
                return;
            }
            switchWorkspace(ori.tabKey, {
                subView: ori.tabKey === "index" ? ori.macroSubView : undefined,
                restoreScroll: true,
                historyMode: "replace",
            });
        } else {
            switchWorkspace("index", { subView: "single", historyMode: "replace" });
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
        updateBrowserHash(nextHash, "push", { aqmTab: "index", subView });
    });
    on("date:changed", ({ date }) => {
        setWorkspacePollingPaused(Boolean(date));
        updateReplayNotice();
        if (typeof window !== "undefined" && window.location) {
            const nextHash = buildHashRoute(store.activeTab, { date });
            updateBrowserHash(nextHash, "replace", window.history?.state || null);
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
        const syncFromLocation = () => {
            const curHash = window.location?.hash || "";
            if (curHash === lastBrowserHash) return;
            lastBrowserHash = curHash;
            closeStockQuickDrawer();
            const { tab, opts } = parseHashRoute(curHash);
            if ((opts.date || null) !== store.selectedDate) {
                setSelectedDate(opts.date || null);
            }
            if (tab === "stock" && window.history?.state?.aqmOrigin) {
                store.lastNonStockOrigin = window.history.state.aqmOrigin;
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
    // F5 刷新停在个股页时，从 history.state / sessionStorage 完整恢复来源页，确保返回按钮直达原处
    if (initial.tab === "stock") {
        const stateOrigin = typeof window !== "undefined" ? window.history?.state?.aqmOrigin : null;
        const recovered = (stateOrigin && stateOrigin.tabKey && stateOrigin.tabKey !== "stock")
            ? stateOrigin
            : loadPersistedOrigin();
        if (recovered) {
            store.lastNonStockOrigin = { ...recovered, historyDepth: 0 };
        }
    }
    if (initial.opts.date) {
        setSelectedDate(initial.opts.date);
    }
    setWorkspacePollingPaused(Boolean(store.selectedDate));
    switchWorkspace(initial.tab, { ...initial.opts, fromHash: true });
    updateReplayNotice();
    connectRealtime();
    startPoller();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootstrapApp);
    } else {
        bootstrapApp();
    }
}
