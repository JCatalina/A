/**
 * 全局个人自选盯盘抽屉 & 盘中触线预警中心 (v4.4.0)
 * - 跨任意页面一键展开抽屉，支持分组筛选、行内编辑低吸区/防守线/目标价
 * - 盘中定时同步实时行情并计算 5 档触线预警，当日同股同状态去重 Toast + 可选提示音
 */
import { escapeHtml } from "./format.js";
import { store, navigateToStock, openStockQuickView } from "./store.js";
import { rememberStockList, resolveStockName } from "./stock_meta.js";
import { registerGlobal } from "./poller.js";
import { subscribeChannel } from "./realtime.js";

const ALERT_TOAST_CODES = new Set(["broken_defense", "in_dip_zone", "hit_target"]);
const SOUND_PREF_KEY = "aquant_wl_sound_v1";
const DEDUP_PREFIX = "aquant_wl_alert_";

let wlState = {
    items: [],
    groups: ["图谱低吸", "核心持仓", "观察跟踪"],
    alert_summary: { total: 0, alert_count: 0, broken: 0, in_dip: 0, hit_target: 0, near_defense: 0 },
    updated_at: "--",
};
let wlGroupFilter = "ALL";
let wlDrawerOpen = false;
let wlInitialized = false;
let wlEditingCode = null;
let wlLastRenderSig = "";
const wlListeners = new Set();

function safeGetStorage(key) {
    try {
        return typeof sessionStorage !== "undefined" ? sessionStorage.getItem(key) : null;
    } catch (_) {
        return null;
    }
}

function safeSetStorage(key, val) {
    try {
        if (typeof sessionStorage !== "undefined") sessionStorage.setItem(key, val);
    } catch (_) {}
}

function isSoundEnabled() {
    try {
        return typeof localStorage !== "undefined" && localStorage.getItem(SOUND_PREF_KEY) === "1";
    } catch (_) {
        return false;
    }
}

function setSoundEnabled(on) {
    try {
        if (typeof localStorage !== "undefined") localStorage.setItem(SOUND_PREF_KEY, on ? "1" : "0");
    } catch (_) {}
}

function playGentleChime() {
    try {
        const AudioCtx = typeof window !== "undefined" && (window.AudioContext || window.webkitAudioContext);
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        const now = ctx.currentTime;
        [523.25, 659.25].forEach((freq, idx) => {
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = "sine";
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.06, now + idx * 0.14);
            gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.14 + 0.25);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start(now + idx * 0.14);
            osc.stop(now + idx * 0.14 + 0.26);
        });
    } catch (_) {}
}

function notifyWatchlistChange() {
    wlListeners.forEach((cb) => {
        try { cb(wlState); } catch (_) {}
    });
}

export function onWatchlistChange(cb) {
    if (typeof cb === "function") wlListeners.add(cb);
    return () => wlListeners.delete(cb);
}

export function isInWatchlist(code) {
    const c = String(code || "").trim();
    return wlState.items.some((it) => it.code === c);
}

export function getWatchlistItems() {
    return wlState.items || [];
}

function ensureDrawerDom() {
    if (typeof document === "undefined" || !document.body) return;
    if (!document.getElementById("globalWatchlistMask")) {
        const mask = document.createElement("div");
        mask.id = "globalWatchlistMask";
        mask.className = "wl-drawer-mask";
        mask.style.display = "none";
        mask.addEventListener("click", () => toggleWatchlistDrawer(false));
        document.body.appendChild(mask);
    }
    if (!document.getElementById("globalWatchlistDrawer")) {
        const drawer = document.createElement("aside");
        drawer.id = "globalWatchlistDrawer";
        drawer.className = "wl-drawer";
        drawer.style.display = "none";
        drawer.innerHTML = `
            <div class="wl-drawer-head">
                <div class="wl-dh-left">
                    <h3>⭐ 个人自选盯盘池</h3>
                    <span class="wl-dh-meta" id="wlUpdateMeta">实时同步中</span>
                </div>
                <div class="wl-dh-actions">
                    <label class="wl-sound-toggle" title="触发低吸区/破防守时播放提示音（默认静音）">
                        <input type="checkbox" id="wlSoundToggle">
                        <span>🔔 声音</span>
                    </label>
                    <button type="button" class="wl-icon-btn" id="wlRefreshBtn" title="立即刷新行情">↻</button>
                    <button type="button" class="wl-icon-btn" id="wlCloseBtn" title="关闭">✕</button>
                </div>
            </div>
            <div class="wl-quick-add">
                <input type="text" id="wlQuickCode" placeholder="输入6位代码快速加入 (如 600584)" maxlength="10" autocomplete="off">
                <select id="wlQuickGroup">
                    <option value="图谱低吸">图谱低吸</option>
                    <option value="核心持仓">核心持仓</option>
                    <option value="观察跟踪">观察跟踪</option>
                </select>
                <button type="button" id="wlQuickAddBtn">+ 加入</button>
            </div>
            <div class="wl-group-tabs" id="wlGroupTabs"></div>
            <div class="wl-alert-strip" id="wlAlertStrip"></div>
            <div class="wl-list-body" id="wlListBody">
                <div class="wl-empty">正在加载自选盯盘列表...</div>
            </div>
        `;
        document.body.appendChild(drawer);
    }
    if (!document.getElementById("wlToastContainer")) {
        const tc = document.createElement("div");
        tc.id = "wlToastContainer";
        tc.className = "wl-toast-container";
        document.body.appendChild(tc);
    }
}

export function toggleWatchlistDrawer(forceOpen) {
    ensureDrawerDom();
    wlDrawerOpen = typeof forceOpen === "boolean" ? forceOpen : !wlDrawerOpen;
    const mask = document.getElementById("globalWatchlistMask");
    const drawer = document.getElementById("globalWatchlistDrawer");
    if (mask) mask.style.display = wlDrawerOpen ? "block" : "none";
    if (drawer) drawer.style.display = wlDrawerOpen ? "flex" : "none";
    if (wlDrawerOpen) {
        refreshWatchlist({ withQuotes: true, allowToast: false });
    }
}

function updateHeaderBadge() {
    const badge = document.getElementById("globalWatchlistBadge");
    const btn = document.getElementById("globalWatchlistBtn");
    const summary = wlState.alert_summary || {};
    const alerts = Number(summary.alert_count || 0);
    const total = Number(summary.total || 0);
    if (badge) {
        if (alerts > 0) {
            badge.textContent = String(alerts);
            badge.style.display = "inline-flex";
            badge.className = `wl-hdr-badge ${summary.broken > 0 ? "is-danger" : "is-alert"}`;
        } else if (total > 0) {
            badge.textContent = String(total);
            badge.style.display = "inline-flex";
            badge.className = "wl-hdr-badge";
        } else {
            badge.style.display = "none";
        }
    }
    if (btn) {
        btn.classList.toggle("has-alert", alerts > 0);
    }
}

function showWatchlistToast(item) {
    const tc = document.getElementById("wlToastContainer");
    if (!tc) return;
    const toast = document.createElement("div");
    toast.className = `wl-toast status-${item.alert_status}`;
    const pctStr = item.pct != null ? `${item.pct >= 0 ? "+" : ""}${Number(item.pct).toFixed(2)}%` : "--";
    toast.innerHTML = `
        <div class="wl-toast-top">
            <span class="wl-toast-badge">${escapeHtml(item.alert_label || "预警")}</span>
            <button type="button" class="wl-toast-close">✕</button>
        </div>
        <div class="wl-toast-main">
            <strong>${escapeHtml(item.name || item.code)}</strong>
            <span class="wl-toast-code">${escapeHtml(item.code)}</span>
            <span class="wl-toast-px">${item.price != null ? Number(item.price).toFixed(2) : "--"} (${pctStr})</span>
        </div>
        <div class="wl-toast-foot">
            <span>防守线: ${item.defense_price != null ? Number(item.defense_price).toFixed(2) : "--"}</span>
            <button type="button" class="wl-toast-goto">看图 →</button>
        </div>
    `;
    toast.querySelector(".wl-toast-close")?.addEventListener("click", () => toast.remove());
    toast.querySelector(".wl-toast-goto")?.addEventListener("click", () => {
        toggleWatchlistDrawer(false);
        navigateToStock(item.code, { name: item.name || resolveStockName(item.code) });
        toast.remove();
    });
    tc.appendChild(toast);
    setTimeout(() => {
        try { toast.remove(); } catch (_) {}
    }, 8000);
}

function checkAndTriggerAlerts(items) {
    if (store.selectedDate) return; // 历史回放模式不弹实时预警
    const today = new Date().toISOString().slice(0, 10);
    let played = false;
    (items || []).forEach((it) => {
        if (ALERT_TOAST_CODES.has(it.alert_status)) {
            const key = `${DEDUP_PREFIX}${today}:${it.code}:${it.alert_status}`;
            if (!safeGetStorage(key)) {
                safeSetStorage(key, "1");
                showWatchlistToast(it);
                if (!played && isSoundEnabled()) {
                    played = true;
                    playGentleChime();
                }
            }
        }
        const sm = it.smart_money;
        if (sm && sm.state === "HEAVY_EXIT") {
            const smKey = `${DEDUP_PREFIX}${today}:${it.code}:HEAVY_EXIT`;
            if (!safeGetStorage(smKey)) {
                safeSetStorage(smKey, "1");
                showWatchlistToast({
                    ...it,
                    alert_status: "broken_defense",
                    alert_label: sm.state_label || "🚨 机构大幅出逃",
                });
            }
        }
    });
}

function renderWatchlistDrawer() {
    const metaEl = document.getElementById("wlUpdateMeta");
    const tabsEl = document.getElementById("wlGroupTabs");
    const stripEl = document.getElementById("wlAlertStrip");
    const bodyEl = document.getElementById("wlListBody");
    if (!bodyEl) return;

    const sum = wlState.alert_summary || {};
    if (metaEl) metaEl.textContent = `共 ${sum.total || 0} 只 · 更新 ${wlState.updated_at || "--"}`;

    const groups = ["ALL", ...(wlState.groups || [])];
    if (tabsEl) {
        tabsEl.innerHTML = groups.map((g) => {
            const label = g === "ALL" ? `全部 (${(wlState.items || []).length})` : g;
            return `<button type="button" class="wl-gtab ${wlGroupFilter === g ? "active" : ""}" data-wl-group="${escapeHtml(g)}">${escapeHtml(label)}</button>`;
        }).join("");
    }

    if (stripEl) {
        stripEl.innerHTML = `
            <span class="wl-as-pill danger">🚨 破防守 ${sum.broken || 0}</span>
            <span class="wl-as-pill dip">🎯 进低吸区 ${sum.in_dip || 0}</span>
            <span class="wl-as-pill target">📈 触目标 ${sum.hit_target || 0}</span>
            <span class="wl-as-pill warn">⚠️ 贴防守 ${sum.near_defense || 0}</span>
            <span class="wl-as-pill danger">🏦 机构出逃 ${sum.org_exit_count || 0}</span>
            <span class="wl-as-pill target">🟢 机构建仓 ${sum.org_accum_count || 0}</span>
        `;
    }

    const filtered = (wlState.items || []).filter((it) => wlGroupFilter === "ALL" || it.group === wlGroupFilter);
    if (!filtered.length) {
        bodyEl.innerHTML = `<div class="wl-empty">当前分组暂无自选标的，可在上方输入代码或从「🧭 图谱选股 / 个股看板」点击 ⭐ 加入。</div>`;
        return;
    }

    bodyEl.innerHTML = filtered.map((it) => {
        const pct = it.pct != null ? Number(it.pct) : null;
        const pctCls = pct == null ? "" : (pct >= 0 ? "up" : "down");
        const dipStr = Array.isArray(it.dip_zone) && it.dip_zone.length === 2
            ? `${Number(it.dip_zone[0]).toFixed(2)}~${Number(it.dip_zone[1]).toFixed(2)}`
            : "--";
        const isEditing = wlEditingCode === it.code;
        return `
            <div class="wl-item-card status-${escapeHtml(it.alert_status || "normal")}" data-wl-code="${escapeHtml(it.code)}">
                <div class="wl-ic-top">
                    <div class="wl-ic-title" data-wl-jump="${escapeHtml(it.code)}">
                        <strong>${escapeHtml(it.name || it.code)}</strong>
                        <span class="wl-ic-code">${escapeHtml(it.code)}</span>
                        ${it.pattern ? `<span class="wl-ic-pat">${escapeHtml(it.pattern)}</span>` : ""}
                        <span class="wl-ic-grp">${escapeHtml(it.group || "观察跟踪")}</span>
                    </div>
                    <div class="wl-ic-price">
                        <span class="wl-px">${it.price != null ? Number(it.price).toFixed(2) : "--"}</span>
                        <span class="wl-chg ${pctCls}">${pct != null ? `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%` : "--"}</span>
                    </div>
                </div>
                <div class="wl-ic-mid">
                    <span class="wl-alert-tag status-${escapeHtml(it.alert_status || "normal")}">${escapeHtml(it.alert_label || "正常跟踪")}</span>
                    ${it.smart_money && it.smart_money.state && it.smart_money.state !== "NEUTRAL" ? `<span class="wl-sm-tag level-${escapeHtml(it.smart_money.alert_level || "neutral")}" title="5日主力净占比 ${it.smart_money.main_ratio_5d_pct ?? "--"}%">${escapeHtml(it.smart_money.state_label || "")}</span>` : ""}
                    <span class="wl-lvl-meta">低吸 ${escapeHtml(dipStr)} · 防守 ${it.defense_price != null ? Number(it.defense_price).toFixed(2) : "--"} · 目标 ${it.target_price != null ? Number(it.target_price).toFixed(2) : "--"}</span>
                </div>
                ${it.note ? `<div class="wl-ic-note">${escapeHtml(it.note)}</div>` : ""}
                <div class="wl-ic-actions">
                    <button type="button" class="wl-mini-btn" data-wl-peek="${escapeHtml(it.code)}">👁 速览</button>
                    <button type="button" class="wl-mini-btn" data-wl-jump="${escapeHtml(it.code)}">📈 看图</button>
                    <button type="button" class="wl-mini-btn" data-wl-edit="${escapeHtml(it.code)}">${isEditing ? "收起" : "✏️ 设阈值"}</button>
                    <button type="button" class="wl-mini-btn danger" data-wl-del="${escapeHtml(it.code)}">移除</button>
                </div>
                ${isEditing ? `
                    <div class="wl-edit-form" data-wl-form="${escapeHtml(it.code)}">
                        <div class="wl-ef-row">
                            <label>低吸下沿 <input type="number" step="0.01" name="dip_low" value="${it.dip_low ?? ""}"></label>
                            <label>低吸上沿 <input type="number" step="0.01" name="dip_high" value="${it.dip_high ?? ""}"></label>
                        </div>
                        <div class="wl-ef-row">
                            <label>防守线 <input type="number" step="0.01" name="defense_price" value="${it.defense_price ?? ""}"></label>
                            <label>目标价 <input type="number" step="0.01" name="target_price" value="${it.target_price ?? ""}"></label>
                        </div>
                        <div class="wl-ef-row">
                            <label>分组 <input type="text" name="group" value="${escapeHtml(it.group || "图谱低吸")}"></label>
                            <label>备注 <input type="text" name="note" value="${escapeHtml(it.note || "")}"></label>
                        </div>
                        <div class="wl-ef-btns">
                            <button type="button" class="wl-save-btn" data-wl-save="${escapeHtml(it.code)}">保存设置</button>
                        </div>
                    </div>
                ` : ""}
            </div>
        `;
    }).join("");
}

export async function refreshWatchlist({ withQuotes = true, allowToast = false } = {}) {
    try {
        const res = await fetch(`/api/watchlist?quotes=${withQuotes ? "true" : "false"}`);
        const json = await res.json();
        if (json?.status === "success" && json.data) {
            rememberStockList(json.data.items);
            const nextSig = JSON.stringify({
                u: json.data.updated_at,
                s: json.data.alert_summary,
                i: (json.data.items || []).map((x) => [x.code, x.price, x.pct, x.alert_status, x.group, x.smart_money?.state]),
            });
            wlState = json.data;
            updateHeaderBadge();
            if (wlDrawerOpen && (nextSig !== wlLastRenderSig || wlEditingCode)) {
                wlLastRenderSig = nextSig;
                renderWatchlistDrawer();
            } else if (!wlDrawerOpen) {
                wlLastRenderSig = "";
            }
            notifyWatchlistChange();
            if (allowToast) checkAndTriggerAlerts(wlState.items);
        }
    } catch (err) {
        console.warn("refreshWatchlist failed:", err);
    }
}

export async function upsertWatchlistStock(payload) {
    const res = await fetch("/api/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (json?.status === "success") {
        await refreshWatchlist({ withQuotes: true, allowToast: false });
    }
    return json;
}

export async function removeWatchlistStock(code) {
    const res = await fetch(`/api/watchlist/${encodeURIComponent(code)}`, { method: "DELETE" });
    const json = await res.json();
    if (json?.status === "success") {
        await refreshWatchlist({ withQuotes: true, allowToast: false });
    }
    return json;
}

export async function toggleWatchlistStock(payload) {
    const code = String(payload?.code || "").trim();
    if (!code) return null;
    if (isInWatchlist(code)) {
        return removeWatchlistStock(code);
    }
    return upsertWatchlistStock(payload);
}

function bindDrawerEvents() {
    document.getElementById("globalWatchlistBtn")?.addEventListener("click", () => toggleWatchlistDrawer());
    document.getElementById("wlCloseBtn")?.addEventListener("click", () => toggleWatchlistDrawer(false));
    document.getElementById("wlRefreshBtn")?.addEventListener("click", () => refreshWatchlist({ withQuotes: true, allowToast: false }));

    const soundChk = document.getElementById("wlSoundToggle");
    if (soundChk) {
        soundChk.checked = isSoundEnabled();
        soundChk.addEventListener("change", (e) => setSoundEnabled(!!e.target.checked));
    }

    document.getElementById("wlQuickAddBtn")?.addEventListener("click", async () => {
        const codeEl = document.getElementById("wlQuickCode");
        const grpEl = document.getElementById("wlQuickGroup");
        const code = String(codeEl?.value || "").trim();
        if (!code) return;
        await upsertWatchlistStock({ code, group: grpEl?.value || "观察跟踪" });
        if (codeEl) codeEl.value = "";
    });

    document.getElementById("wlGroupTabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest?.(".wl-gtab");
        if (!btn) return;
        wlGroupFilter = btn.dataset.wlGroup || "ALL";
        renderWatchlistDrawer();
    });

    document.getElementById("wlListBody")?.addEventListener("click", async (e) => {
        const peekEl = e.target.closest?.("[data-wl-peek]");
        if (peekEl?.dataset.wlPeek) {
            const c = peekEl.dataset.wlPeek;
            const ref = (wlState.items || []).find(x => x.code === c);
            toggleWatchlistDrawer(false);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c) });
            return;
        }
        const jumpEl = e.target.closest?.("[data-wl-jump]");
        if (jumpEl) {
            const c = jumpEl.dataset.wlJump;
            const ref = (wlState.items || []).find(x => x.code === c);
            toggleWatchlistDrawer(false);
            navigateToStock(c, { name: ref?.name || resolveStockName(c) });
            return;
        }
        const editEl = e.target.closest?.("[data-wl-edit]");
        if (editEl) {
            const c = editEl.dataset.wlEdit;
            wlEditingCode = wlEditingCode === c ? null : c;
            renderWatchlistDrawer();
            return;
        }
        const delEl = e.target.closest?.("[data-wl-del]");
        if (delEl) {
            await removeWatchlistStock(delEl.dataset.wlDel);
            return;
        }
        const saveEl = e.target.closest?.("[data-wl-save]");
        if (saveEl) {
            const c = saveEl.dataset.wlSave;
            const form = document.querySelector(`[data-wl-form="${c}"]`);
            if (!form) return;
            const val = (name) => form.querySelector(`input[name="${name}"]`)?.value?.trim() || "";
            const dLow = parseFloat(val("dip_low"));
            const dHigh = parseFloat(val("dip_high"));
            const defP = parseFloat(val("defense_price"));
            const tgtP = parseFloat(val("target_price"));
            const patch = {
                group: val("group") || "图谱低吸",
                note: val("note"),
                defense_price: Number.isFinite(defP) && defP > 0 ? defP : null,
                target_price: Number.isFinite(tgtP) && tgtP > 0 ? tgtP : null,
                dip_zone: Number.isFinite(dLow) && Number.isFinite(dHigh) && dLow > 0 && dHigh > 0 ? [dLow, dHigh] : null,
            };
            await fetch(`/api/watchlist/${encodeURIComponent(c)}`, {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(patch),
            });
            wlEditingCode = null;
            await refreshWatchlist({ withQuotes: true, allowToast: false });
        }
    });
}

export function initGlobalWatchlist() {
    if (wlInitialized) return;
    wlInitialized = true;
    ensureDrawerDom();
    bindDrawerEvents();
    // 首屏错峰 260ms 拉取自选，避免与首屏大盘研判争抢浏览器 6 并发连接槽
    setTimeout(() => refreshWatchlist({ withQuotes: true, allowToast: false }), 260);
    subscribeChannel("watchlist", () => {
        refreshWatchlist({ withQuotes: true, allowToast: true });
    }, { debounceMs: 250 });
    registerGlobal("watchlist:poll", () => refreshWatchlist({ withQuotes: true, allowToast: true }), 30000);
}

