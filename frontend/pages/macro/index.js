/**
 * A股大盘多周期研判、冰点波动概率、六指数共振与五指数量价脉搏主工作区
 */
import { store, emit } from "../../core/store.js";
import { getChart, resizeCharts } from "../../core/charts.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import {
    loadMacroIndexAnalysis,
    abortMacroPanelRequest,
    renderMacroAnalysis,
    renderMacroHeader,
    renderMacroConclusion,
    renderMacroLevels,
    renderPeriodsQuad,
    renderMacroKlineChart,
    bindMacroCapsules,
    bindMacroScaleButtons,
} from "../../core/macro_panel.js";
import { macroTemplate } from "./template.js";
import { loadIceRebound, abortIceRequest, renderIcePanel } from "./ice_panel.js";
import { loadResonanceData, abortResonanceRequest, renderResonancePanel, renderMacroResonanceLink } from "./resonance_view.js";
import { loadReboundPicks, abortReboundPicksRequest, renderReboundPicks, bindReboundPicksEvents } from "./rebound_picks.js";
import {
    loadVolumePulseData,
    abortVolumePulseRequest,
    renderVolumePulsePanel,
    renderPulseDualChart,
    resizeVolumePulseChart,
    bindVolumePulseEvents,
} from "./volume_pulse_view.js";
import {
    loadBottomSignalData,
    abortBottomSignalRequest,
    renderBottomSignalPanel,
    renderMacroBottomLink,
    bindBottomSignalEvents,
} from "./bottom_signal_view.js";

const macroCache = {};
let macroPollPending = false;
let macroRenderedUpdateTime = "";
let mountedEl = null;
let justMounted = false;

export const CN_MACRO_PANEL = {
    key: "cn",
    supportsReplay: true,
    api: "/api/index/analysis",
    chartTitle: "大盘指数多周期走势图",
    chartTitleSel: "#indexWorkspace .m-chart-title",
    seriesName: "大盘K线",
    scaleNames: { "240": "日K线", "1200": "周K线", "60": "60分钟", "30": "30分钟" },
    longDateScales: ["1200"],
    cache: macroCache,
    get symbol() { return store.currentMacroSymbol; },
    get scale() { return store.currentMacroScale; },
    set scale(v) { store.currentMacroScale = v; },
    get data() { return store.currentMacroData; },
    set data(v) { store.currentMacroData = v; },
    get chartInst() { return getChart("macroKlineChart"); },
    set chartInst(_) {},
    get pollPending() { return macroPollPending; },
    set pollPending(v) { macroPollPending = v; },
    get renderedUpdateTime() { return macroRenderedUpdateTime; },
    set renderedUpdateTime(v) { macroRenderedUpdateTime = v; },
    ids: {
        name: "macroIndexName", price: "macroIndexPrice", chg: "macroIndexChg", desc: "macroIndexDesc",
        updateMeta: "macroUpdateMeta",
        opMain: "opLicenseMain", opDesc: "opLicenseDesc", opPos: "opPosText",
        pointTitles: ["macroPoint1Title", "macroPoint2Title", "macroPoint3Title", "macroPoint4Title"],
        pointContents: ["macroPoint1Content", "macroPoint2Content", "macroPoint3Content", "macroPoint4Content"],
        supports: "macroSupportItems", resistances: "macroResistanceItems",
        periodsGrid: "periodsQuadGrid",
        chartDom: "macroKlineChart",
        waveBanner: "macroWaveBanner",
    },
};

export function selectMacroIndex(symbol) {
    if (!symbol) return;
    store.currentMacroSymbol = symbol;
    document.querySelectorAll("#indexCapsuleTabs .index-capsule-btn").forEach(b => {
        b.classList.toggle("active", b.dataset.symbol === symbol);
    });
    loadMacroIndexAnalysis(symbol, { panel: CN_MACRO_PANEL });
    loadIceRebound(symbol);
}

export function switchMacroSubView(view, opts = {}) {
    if (view === "resonance") store.macroSubView = "resonance";
    else if (view === "volume_pulse") store.macroSubView = "volume_pulse";
    else if (view === "bottom") store.macroSubView = "bottom";
    else store.macroSubView = "single";

    const singleEl = document.getElementById("macroSingleView");
    const resEl = document.getElementById("macroResonanceView");
    const pulseEl = document.getElementById("macroPulseView");
    const bottomEl = document.getElementById("macroBottomView");
    const btnSingle = document.getElementById("subTabSingleMacro");
    const btnRes = document.getElementById("subTabResonance");
    const btnPulse = document.getElementById("subTabVolumePulse");
    const btnBottom = document.getElementById("subTabBottomSignal");

    if (singleEl) singleEl.style.display = store.macroSubView === "single" ? "block" : "none";
    if (resEl) resEl.style.display = store.macroSubView === "resonance" ? "flex" : "none";
    if (pulseEl) pulseEl.style.display = store.macroSubView === "volume_pulse" ? "flex" : "none";
    if (bottomEl) bottomEl.style.display = store.macroSubView === "bottom" ? "flex" : "none";

    btnSingle?.classList?.toggle?.("active", store.macroSubView === "single");
    btnRes?.classList?.toggle?.("active", store.macroSubView === "resonance");
    btnPulse?.classList?.toggle?.("active", store.macroSubView === "volume_pulse");
    btnBottom?.classList?.toggle?.("active", store.macroSubView === "bottom");

    if (store.macroSubView === "single") {
        setTimeout(() => resizeCharts(["macroKlineChart"]), 60);
    } else if (store.macroSubView === "resonance") {
        if (!store.resonanceData) loadResonanceData();
        else renderResonancePanel(store.resonanceData);
        if (!store.reboundPicksData) loadReboundPicks();
        else renderReboundPicks(store.reboundPicksData);
    } else if (store.macroSubView === "bottom") {
        const bDate = store.bottomSignalData?.is_replay ? store.bottomSignalData.asof_date : null;
        if (store.bottomSignalData && (bDate || null) === (store.selectedDate || null)) {
            renderBottomSignalPanel(store.bottomSignalData);
        } else {
            loadBottomSignalData({ date: store.selectedDate });
        }
    } else {
        const pulseDate = store.volumePulseData?.is_replay ? store.volumePulseData.trade_date : null;
        if (store.volumePulseData && (pulseDate || null) === (store.selectedDate || null)) {
            renderVolumePulsePanel(store.volumePulseData);
        } else {
            loadVolumePulseData({ date: store.selectedDate });
        }
        setTimeout(() => resizeVolumePulseChart(), 60);
    }

    if (!opts.silentRoute) {
        emit("macro:subview-changed", store.macroSubView);
    }
}

function bindMacroEvents() {
    bindMacroCapsules(CN_MACRO_PANEL, "#indexCapsuleTabs", selectMacroIndex);
    bindMacroScaleButtons(CN_MACRO_PANEL, "#indexWorkspace .macro-chart-toolbar");

    document.getElementById("macroAdvToggleBtn")?.addEventListener("click", (e) => {
        const btn = e.currentTarget;
        const panel = document.getElementById("macroAdvPanel");
        const willOpen = !panel?.classList?.contains?.("is-open");
        panel?.classList?.toggle?.("is-open", willOpen);
        btn?.classList?.toggle?.("is-active", willOpen);
        btn?.setAttribute?.("aria-expanded", willOpen ? "true" : "false");
        if (btn) btn.textContent = willOpen ? "⚙️ 指标与图层 ▴" : "⚙️ 指标与图层 ▾";
    });

    document.getElementById("macroSubviewBar")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-macro-subview]");
        if (btn) switchMacroSubView(btn.dataset.macroSubview);
    });

    document.getElementById("resonanceRefreshBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try {
            await Promise.all([loadResonanceData({ force: true }), loadReboundPicks({ force: true })]);
        } finally {
            btn.classList.remove("is-loading");
        }
    });

    document.getElementById("macroResonanceLink")?.addEventListener("click", (e) => {
        if (e.target.closest("[data-open-resonance]")) {
            switchMacroSubView("resonance");
            if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
        }
    });

    document.getElementById("macroBottomSignalLink")?.addEventListener("click", (e) => {
        if (e.target.closest("[data-open-bottom]")) {
            switchMacroSubView("bottom");
            if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
        }
    });

    bindReboundPicksEvents();
    bindVolumePulseEvents();
    bindBottomSignalEvents();
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = macroTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindMacroEvents();

    justMounted = true;
    loadMacroIndexAnalysis(store.currentMacroSymbol, { panel: CN_MACRO_PANEL });
    loadIceRebound(store.currentMacroSymbol);

    registerWorkspace("index", () => {
        if (store.selectedDate) return;
        const sv = store.macroSubView || "single";
        if (sv === "single") {
            loadMacroIndexAnalysis(store.currentMacroSymbol, { panel: CN_MACRO_PANEL, silent: true });
        } else if (sv === "resonance") {
            loadResonanceData({ silent: true });
            loadReboundPicks({ silent: true });
        } else if (sv === "volume_pulse") {
            loadVolumePulseData({ silent: true });
        } else if (sv === "bottom") {
            loadBottomSignalData({ silent: true });
        }
    }, 60000, "index:macro60s");

    registerWorkspace("index", () => {
        if (store.selectedDate) return;
        loadIceRebound(store.currentMacroSymbol, { silent: true });
    }, 120000, "index:ice120s");

    // SSE 实时推送接力：后台刷完最新快照时仅在当前页签激活且非历史回放时静默秒更
    subscribeChannel("macro:*", (ev) => {
        if (store.activeTab !== "index" || store.selectedDate) return;
        if ((store.macroSubView || "single") !== "single") return;
        const ch = String(ev?.channel || "");
        if (ch === `macro:${store.currentMacroSymbol}` || ch === "macro") {
            loadMacroIndexAnalysis(store.currentMacroSymbol, { panel: CN_MACRO_PANEL, silent: true });
        }
    });
    subscribeChannel("ice:*", (ev) => {
        if (store.activeTab !== "index" || store.selectedDate) return;
        if ((store.macroSubView || "single") !== "single") return;
        const ch = String(ev?.channel || "");
        if (ch === `ice:${store.currentMacroSymbol}` || ch === "ice") {
            loadIceRebound(store.currentMacroSymbol, { silent: true });
        }
    });
    subscribeChannel(["resonance", "rebound_picks"], (ev) => {
        if (store.activeTab !== "index" || store.selectedDate) return;
        if (store.macroSubView !== "resonance") return;
        if (ev?.channel === "rebound_picks") loadReboundPicks({ silent: true });
        else loadResonanceData({ silent: true });
    });
    subscribeChannel("volume_pulse", () => {
        if (store.activeTab !== "index" || store.selectedDate) return;
        if (store.macroSubView === "volume_pulse") loadVolumePulseData({ silent: true });
    });
    subscribeChannel("bottom_signal", () => {
        if (store.activeTab !== "index" || store.selectedDate) return;
        if (store.macroSubView === "bottom") loadBottomSignalData({ silent: true });
    });

    return mountedEl;
}

export function onEnter(opts = {}) {
    const targetDate = opts?.date !== undefined ? opts.date : store.selectedDate;
    const loadedDate = store.currentMacroData?.is_replay ? store.currentMacroData.asof_date : null;
    const dateMismatch = (targetDate || null) !== (loadedDate || null);

    const skipInitialDup = justMounted;
    justMounted = false;

    if (opts.symbol && opts.symbol !== store.currentMacroSymbol) {
        selectMacroIndex(opts.symbol);
    } else if (dateMismatch) {
        onDateChange(targetDate);
    } else if (!skipInitialDup) {
        loadMacroIndexAnalysis(store.currentMacroSymbol, { panel: CN_MACRO_PANEL, silent: true });
    }
    if (opts.subView) {
        switchMacroSubView(opts.subView, { silentRoute: true });
    } else if (store.macroSubView && store.macroSubView !== "single") {
        switchMacroSubView(store.macroSubView, { silentRoute: true });
    }
    setTimeout(() => {
        resizeCharts(["macroKlineChart"]);
        if (store.macroSubView === "volume_pulse") resizeVolumePulseChart();
    }, 80);
}

export function onDateChange(date) {
    loadMacroIndexAnalysis(store.currentMacroSymbol, { panel: CN_MACRO_PANEL, date });
    loadIceRebound(store.currentMacroSymbol, { date });
    loadVolumePulseData({ date });
    loadBottomSignalData({ date });
}

export function onLeave() {
    abortMacroPanelRequest(CN_MACRO_PANEL);
    abortIceRequest();
    abortResonanceRequest();
    abortReboundPicksRequest();
    abortVolumePulseRequest();
    abortBottomSignalRequest();
}

export {
    loadMacroIndexAnalysis,
    renderMacroAnalysis,
    renderMacroHeader,
    renderMacroConclusion,
    renderMacroLevels,
    renderPeriodsQuad,
    renderMacroKlineChart,
    loadIceRebound,
    renderIcePanel,
    loadResonanceData,
    renderResonancePanel,
    renderMacroResonanceLink,
    loadReboundPicks,
    renderReboundPicks,
    loadVolumePulseData,
    renderVolumePulsePanel,
    renderPulseDualChart,
    loadBottomSignalData,
    renderBottomSignalPanel,
    renderMacroBottomLink,
};

