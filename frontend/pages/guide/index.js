/**
 * 专业指标解说与快速上手指南工作区
 */
import { escapeHtml } from "../../core/format.js";
import { navigateTo } from "../../core/store.js";
import { guideTemplate } from "./template.js";
import { GUIDE_DATA } from "./guide_data.js";

const TAB_ID_TO_KEY = {
    tabIndexView: "index",
    tabUsView: "us",
    tabMrdiView: "mrdi",
    tabNewsView: "news",
    tabIntradayView: "intraday",
    tabReviewView: "review",
    tabFocusView: "focus",
    tabStockView: "stock",
    tabGuideView: "guide",
};

let currentGuideCat = "all";
let currentGuideQuery = "";
let guideRenderedOnce = false;
const expandedGuideIds = new Set();
let currentGuideVisibleIds = [];
let mountedEl = null;

function updateGuideToggleAllBtn() {
    const btn = document.getElementById("guideToggleAllBtn");
    if (!btn) return;
    const allOpen = currentGuideVisibleIds.length > 0
        && currentGuideVisibleIds.every(id => expandedGuideIds.has(id));
    btn.textContent = allOpen ? "全部收起" : "展开全部";
}

function toggleGuideCardDom(cardEl, id) {
    if (!cardEl || !id) return;
    const willExpand = !expandedGuideIds.has(id);
    if (willExpand) expandedGuideIds.add(id);
    else expandedGuideIds.delete(id);
    cardEl.classList.toggle("is-expanded", willExpand);
    const head = cardEl.querySelector("[data-guide-toggle]");
    if (head) head.setAttribute("aria-expanded", willExpand ? "true" : "false");
    const chip = cardEl.querySelector(".guide-toggle-chip");
    if (chip) chip.textContent = willExpand ? "收起 ▴" : "展开 ▾";
    updateGuideToggleAllBtn();
}

export function renderGuideWorkspace() {
    const data = GUIDE_DATA;
    if (!data) return;

    const sopEl = document.getElementById("guideSopGrid");
    if (sopEl && !guideRenderedOnce) {
        sopEl.innerHTML = (data.sopSteps || []).map(s => `
            <article class="guide-sop-card">
                <div class="guide-sop-top">
                    <span class="guide-sop-step">${escapeHtml(s.step || "")}</span>
                    <span class="guide-sop-time">${escapeHtml(s.time || "")}</span>
                </div>
                <h3>${escapeHtml(s.action || "")}</h3>
                <p>${escapeHtml(s.detail || "")}</p>
                <button type="button" class="guide-jump-btn" data-jump-tab="${escapeHtml(s.tabId || "")}">
                    前往 ${escapeHtml(s.tabLabel || "")} →
                </button>
            </article>
        `).join("");
    }

    const tabsEl = document.getElementById("guideCategoryTabs");
    if (tabsEl && !guideRenderedOnce) {
        tabsEl.innerHTML = (data.categories || []).map(c => `
            <button type="button" class="report-dim-tab${c.id === currentGuideCat ? " active" : ""}" data-guide-cat="${escapeHtml(c.id)}">
                ${escapeHtml(c.label)}
            </button>
        `).join("");
    }

    const pitEl = document.getElementById("guidePitfallsGrid");
    if (pitEl && !guideRenderedOnce) {
        pitEl.innerHTML = (data.pitfalls || []).map(p => `
            <article class="guide-pitfall-card">
                <h4>${escapeHtml(p.title || "")}</h4>
                <p>${escapeHtml(p.desc || "")}</p>
            </article>
        `).join("");
    }

    guideRenderedOnce = true;
    renderGuideCards();
}

export function renderGuideCards() {
    const data = GUIDE_DATA;
    const gridEl = document.getElementById("guideCardsGrid");
    const countEl = document.getElementById("guideCountText");
    if (!data || !gridEl) return;

    const q = (currentGuideQuery || "").trim().toLowerCase();
    const catMap = Object.fromEntries((data.categories || []).map(c => [c.id, c.label]));
    const items = (data.indicators || []).filter(item => {
        if (currentGuideCat !== "all" && item.category !== currentGuideCat) return false;
        if (!q) return true;
        const hay = `${item.name} ${item.en} ${item.plain} ${item.source} ${item.purpose} ${item.proUsage} ${item.pitfall} ${item.tabLabel}`.toLowerCase();
        return hay.includes(q);
    });

    currentGuideVisibleIds = items.map(item => String(item.id || ""));
    if (countEl) countEl.textContent = `当前展示 ${items.length} / ${(data.indicators || []).length} 项指标`;

    if (!items.length) {
        gridEl.innerHTML = `<div class="focus-empty">未找到包含「${escapeHtml(currentGuideQuery)}」的指标，请换个关键词试试。</div>`;
        updateGuideToggleAllBtn();
        return;
    }

    gridEl.innerHTML = items.map(item => {
        const gid = String(item.id || "");
        const isExpanded = expandedGuideIds.has(gid);
        return `
        <article class="guide-card${isExpanded ? " is-expanded" : ""}" data-guide-id="${escapeHtml(gid)}">
            <header class="guide-card-head" data-guide-toggle="${escapeHtml(gid)}" role="button" tabindex="0" aria-expanded="${isExpanded ? "true" : "false"}">
                <div class="guide-head-main">
                    <span class="guide-cat-badge">${escapeHtml(catMap[item.category] || item.category || "")}</span>
                    <h3>${escapeHtml(item.name || "")}</h3>
                    <small class="guide-en">${escapeHtml(item.en || "")}</small>
                </div>
                <div class="guide-head-actions">
                    <button type="button" class="guide-jump-btn" data-jump-tab="${escapeHtml(item.tabId || "")}">
                        看 ${escapeHtml(item.tabLabel || "")} →
                    </button>
                    <span class="guide-toggle-chip">${isExpanded ? "收起 ▴" : "展开 ▾"}</span>
                </div>
            </header>

            <div class="guide-card-body">
                <div class="guide-plain-box">
                    <span class="guide-block-tag plain">💡 小白大白话</span>
                    <p>${escapeHtml(item.plain || "")}</p>
                </div>

                <div class="guide-detail-rows">
                    <div class="guide-detail-item">
                        <span class="guide-block-tag src">📡 数据与公式来源</span>
                        <p>${escapeHtml(item.source || "")}</p>
                    </div>
                    <div class="guide-detail-item">
                        <span class="guide-block-tag use">🎯 核心用处</span>
                        <p>${escapeHtml(item.purpose || "")}</p>
                    </div>
                    <div class="guide-detail-item">
                        <span class="guide-block-tag pro">🧠 专业实战用法</span>
                        <p>${escapeHtml(item.proUsage || "")}</p>
                    </div>
                </div>

                <div class="guide-pitfall-box">
                    <strong>⚠️ 避坑与口径红线：</strong>
                    <span>${escapeHtml(item.pitfall || "")}</span>
                </div>
            </div>
        </article>`;
    }).join("");
    updateGuideToggleAllBtn();
}

function bindGuideEvents() {
    const ws = document.getElementById("guideWorkspace");
    if (!ws) return;
    renderGuideWorkspace();

    ws.addEventListener("click", (e) => {
        const catBtn = e.target.closest("[data-guide-cat]");
        if (catBtn) {
            currentGuideCat = catBtn.dataset.guideCat || "all";
            ws.querySelectorAll("[data-guide-cat]").forEach(b => b.classList.toggle("active", b === catBtn));
            renderGuideCards();
            return;
        }
        const jumpBtn = e.target.closest("[data-jump-tab]");
        if (jumpBtn) {
            const tabId = jumpBtn.dataset.jumpTab;
            const key = TAB_ID_TO_KEY[tabId];
            if (key) {
                navigateTo(key);
                if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
            }
            return;
        }
        const toggleAllBtn = e.target.closest("#guideToggleAllBtn");
        if (toggleAllBtn) {
            const allOpen = currentGuideVisibleIds.length > 0
                && currentGuideVisibleIds.every(id => expandedGuideIds.has(id));
            if (allOpen) currentGuideVisibleIds.forEach(id => expandedGuideIds.delete(id));
            else currentGuideVisibleIds.forEach(id => expandedGuideIds.add(id));
            renderGuideCards();
            return;
        }
        const toggleHead = e.target.closest("[data-guide-toggle]");
        if (toggleHead) {
            const id = toggleHead.dataset.guideToggle || "";
            const cardEl = toggleHead.closest(".guide-card");
            toggleGuideCardDom(cardEl, id);
        }
    });

    ws.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        if (e.target.closest("button, input")) return;
        const toggleHead = e.target.closest("[data-guide-toggle]");
        if (!toggleHead) return;
        e.preventDefault();
        const id = toggleHead.dataset.guideToggle || "";
        const cardEl = toggleHead.closest(".guide-card");
        toggleGuideCardDom(cardEl, id);
    });

    const input = document.getElementById("guideSearchInput");
    let timer = null;
    input?.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
            currentGuideQuery = input.value || "";
            renderGuideCards();
        }, 180);
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = guideTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindGuideEvents();
    return mountedEl;
}

export function onEnter() {
    renderGuideWorkspace();
}

export function onLeave() {}

export { GUIDE_DATA };

