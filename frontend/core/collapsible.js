/**
 * 渐进式信息披露（Collapsible / Disclosure）通用组件
 * - 支持默认收起/展开 + localStorage 持久化用户个人偏好
 * - 展开后自动触发回调与 ECharts 容器 resizeAllCharts()
 * - 兼容无 DOM / 无 localStorage 的 Node 无头回归测试环境
 */
import { resizeAllCharts } from "./charts.js";

const PREF_PREFIX = "aqm_fold_v1:";
const listeners = new Set();

function safeReadPref(key) {
    if (!key) return null;
    try {
        if (typeof localStorage === "undefined") return null;
        const val = localStorage.getItem(PREF_PREFIX + key);
        if (val === "1") return true;
        if (val === "0") return false;
    } catch (_) {}
    return null;
}

function safeWritePref(key, open) {
    if (!key) return;
    try {
        if (typeof localStorage === "undefined") return;
        localStorage.setItem(PREF_PREFIX + key, open ? "1" : "0");
    } catch (_) {}
}

export function getDisclosurePreference(key, fallbackOpen = false) {
    const saved = safeReadPref(key);
    return saved === null ? Boolean(fallbackOpen) : saved;
}

export function applyDisclosureState(el, open, opts = {}) {
    if (!el) return;
    const isOpen = Boolean(open);
    el.classList?.toggle?.("is-open", isOpen);
    el.dataset && (el.dataset.open = isOpen ? "1" : "0");

    const toggleBtn = el.querySelector?.(".aqm-disc-toggle");
    if (toggleBtn) {
        toggleBtn.setAttribute?.("aria-expanded", isOpen ? "true" : "false");
        const caret = toggleBtn.querySelector?.(".aqm-disc-caret");
        if (caret) caret.textContent = isOpen ? "收起 ▴" : "展开 ▾";
    }
    const body = el.querySelector?.(".aqm-disc-body");
    if (body && body.style) {
        body.style.display = isOpen ? (el.dataset?.bodyDisplay || "block") : "none";
    }

    if (opts.persist !== false && el.dataset?.discKey) {
        safeWritePref(el.dataset.discKey, isOpen);
    }
    if (isOpen && opts.resize !== false) {
        if (typeof requestAnimationFrame === "function") {
            requestAnimationFrame(() => resizeAllCharts());
        }
        setTimeout(() => resizeAllCharts(), 80);
    }
    if (opts.notify !== false) {
        const key = el.dataset?.discKey || el.id || "";
        for (const cb of listeners) {
            try { cb({ key, open: isOpen, el }); } catch (_) {}
        }
    }
}

export function setDisclosureOpen(idOrEl, open, opts = {}) {
    const el = typeof idOrEl === "string"
        ? (typeof document !== "undefined" ? document.getElementById(idOrEl) : null)
        : idOrEl;
    if (!el) return false;
    applyDisclosureState(el, open, opts);
    return true;
}

export function isDisclosureOpen(idOrEl) {
    const el = typeof idOrEl === "string"
        ? (typeof document !== "undefined" ? document.getElementById(idOrEl) : null)
        : idOrEl;
    if (!el) return false;
    return el.classList?.contains?.("is-open") || el.dataset?.open === "1";
}

export function onDisclosureToggle(cb) {
    if (typeof cb === "function") listeners.add(cb);
    return () => listeners.delete(cb);
}

/**
 * 扫描并初始化容器内全部 `[data-disc-key]` 折叠区块（幂等，重复调用不重复绑事件）
 * @param {HTMLElement|Document} [rootEl]
 */
export function initDisclosures(rootEl) {
    const scope = rootEl || (typeof document !== "undefined" ? document : null);
    if (!scope || typeof scope.querySelectorAll !== "function") return;
    scope.querySelectorAll(".aqm-disclosure").forEach((el) => {
        if (el.dataset?.discBound === "1") return;
        if (el.dataset) el.dataset.discBound = "1";

        const key = el.dataset?.discKey || el.id || "";
        const defaultOpen = el.dataset?.discDefault === "open";
        const initialOpen = getDisclosurePreference(key, defaultOpen);
        applyDisclosureState(el, initialOpen, { persist: false, resize: false, notify: false });

        const toggleBtn = el.querySelector?.(".aqm-disc-toggle");
        if (toggleBtn) {
            toggleBtn.addEventListener("click", (e) => {
                e?.preventDefault?.();
                const nextOpen = !isDisclosureOpen(el);
                applyDisclosureState(el, nextOpen, { persist: true, resize: true, notify: true });
            });
        }
    });
}
