/**
 * 美股大盘三周期研判工作区
 */
import { escapeHtml } from "../../core/format.js";
import { getChart, resizeCharts } from "../../core/charts.js";
import { store } from "../../core/store.js";
import { registerWorkspace } from "../../core/poller.js";
import {
    loadMacroIndexAnalysis,
    bindMacroCapsules,
    bindMacroScaleButtons,
} from "../../core/macro_panel.js";
import { usMacroTemplate } from "./template.js";

const usMacroCache = {};
let usMacroPollPending = false;
let usMacroRenderedUpdateTime = "";
let mountedEl = null;

export const US_MACRO_PANEL = {
    key: "us",
    api: "/api/us/index/analysis",
    chartTitle: "美股指数多周期走势图",
    chartTitleSel: "#usWorkspace .m-chart-title",
    seriesName: "美股指数K线",
    scaleNames: { day: "日K线", week: "周K线", month: "月K线" },
    longDateScales: ["week", "month"],
    cache: usMacroCache,
    get symbol() { return store.currentUsSymbol; },
    get scale() { return store.currentUsScale; },
    set scale(v) { store.currentUsScale = v; },
    get data() { return store.currentUsData; },
    set data(v) { store.currentUsData = v; },
    get chartInst() { return getChart("usMacroKlineChart"); },
    set chartInst(_) {},
    get pollPending() { return usMacroPollPending; },
    set pollPending(v) { usMacroPollPending = v; },
    get renderedUpdateTime() { return usMacroRenderedUpdateTime; },
    set renderedUpdateTime(v) { usMacroRenderedUpdateTime = v; },
    ids: {
        name: "usMacroIndexName", price: "usMacroIndexPrice", chg: "usMacroIndexChg", desc: "usMacroIndexDesc",
        updateMeta: "usMacroUpdateMeta",
        opMain: "usOpLicenseMain", opDesc: "usOpLicenseDesc", opPos: "usOpPosText",
        pointTitles: ["usMacroPoint1Title", "usMacroPoint2Title", "usMacroPoint3Title", "usMacroPoint4Title"],
        pointContents: ["usMacroPoint1Content", "usMacroPoint2Content", "usMacroPoint3Content", "usMacroPoint4Content"],
        supports: "usMacroSupportItems", resistances: "usMacroResistanceItems",
        periodsGrid: "usPeriodsQuadGrid",
        chartDom: "usMacroKlineChart",
        waveBanner: "usMacroWaveBanner",
    },
};

export function selectUsIndex(symbol) {
    if (!symbol) return;
    store.currentUsSymbol = symbol;
    document.querySelectorAll("#usIndexCapsuleTabs .index-capsule-btn").forEach(b => {
        b.classList.toggle("active", b.dataset.symbol === symbol);
    });
    loadMacroIndexAnalysis(symbol, { panel: US_MACRO_PANEL });
}

export async function loadUsMarketIndices() {
    const el = document.getElementById("usMarketTicker");
    if (!el) return;
    try {
        const res = await fetch("/api/us/market/indices");
        const json = await res.json();
        const list = json.data || [];
        if (list.length === 0) {
            el.innerHTML = '<div class="ticker-loading">暂未获取到美股指数行情</div>';
            return;
        }
        const items = list.map(idx => {
            const isUp = Number(idx.change_pct) >= 0;
            const active = idx.code === store.currentUsSymbol ? " active" : "";
            return `
                <div class="us-ticker-item ${isUp ? "up" : "down"}${active}" data-symbol="${escapeHtml(idx.code)}">
                    <span class="ut-name">${escapeHtml(idx.name)}</span>
                    <span class="ut-price">${Number(idx.price).toFixed(2)}</span>
                    <span class="ut-chg">${isUp ? "+" : ""}${Number(idx.change_pct).toFixed(2)}%</span>
                </div>`;
        }).join("");
        el.innerHTML = `${items}<div class="us-ticker-time">行情源报价 ${escapeHtml(list[0].quote_time || "--")}</div>`;
    } catch (e) {
        console.error("Error loading US indices", e);
        el.innerHTML = '<div class="ticker-loading">美股指数行情获取失败</div>';
    }
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = usMacroTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindMacroCapsules(US_MACRO_PANEL, "#usIndexCapsuleTabs", selectUsIndex);
    bindMacroScaleButtons(US_MACRO_PANEL, "#usWorkspace .macro-chart-toolbar");

    document.getElementById("usMarketTicker")?.addEventListener("click", (e) => {
        const item = e.target.closest(".us-ticker-item");
        if (item?.dataset.symbol) selectUsIndex(item.dataset.symbol);
    });

    registerWorkspace("us", () => {
        loadUsMarketIndices();
        loadMacroIndexAnalysis(store.currentUsSymbol, { panel: US_MACRO_PANEL, silent: true });
    }, 60000, "us:poll");

    return mountedEl;
}

export function onEnter(opts = {}) {
    loadUsMarketIndices();
    if (opts.symbol && opts.symbol !== store.currentUsSymbol) {
        selectUsIndex(opts.symbol);
    } else {
        loadMacroIndexAnalysis(store.currentUsSymbol, { panel: US_MACRO_PANEL });
    }
    setTimeout(() => resizeCharts(["usMacroKlineChart"]), 120);
}

export function onLeave() {}

