/**
 * 全局顶部栏控制器：三大指数行情条、个股检索下拉、盘后全市场扫描与跨页 Tab 触发
 */
import { escapeHtml } from "../core/format.js";
import { handleUnauthorized } from "../core/api.js";
import { store, emit, on, navigateToStock, navigateToMacroIndex, setSelectedDate } from "../core/store.js";
import { rememberStockList, resolveStockName } from "../core/stock_meta.js";
import { registerGlobal } from "../core/poller.js";
import { subscribeChannel } from "../core/realtime.js";
import { initGlobalWatchlist } from "../core/watchlist.js";

let marketIndicesLoading = false;
let globalStyleLoading = false;
let tradingDatesLoading = false;
let headerMounted = false;
let dateDocClickBound = false;
let lastGlobalStyleData = null;
let lastIndicesSig = "";
let lastGlobalStyleSig = "";

export function syncDateBarUI() {
    const btn = document.getElementById("globalDateBtn");
    const textEl = document.getElementById("globalDateText");
    const prevBtn = document.getElementById("globalPrevDayBtn");
    const clearBtn = document.getElementById("globalDateClearBtn");
    const d = store.selectedDate;
    const dates = Array.isArray(store.tradingDates) ? store.tradingDates : [];
    const yestItem = dates.find((x) => x.is_yesterday) || dates[1];
    const yestDate = yestItem?.date || "";

    if (btn) btn.classList.toggle("is-replay", Boolean(d));
    if (textEl) {
        if (d) {
            textEl.textContent = `📅 回放 ${d}`;
        } else if (store.latestTradingDate) {
            textEl.textContent = `📅 ${store.latestTradingDate} (实时)`;
        } else {
            textEl.textContent = "📅 交易日切换 (实时)";
        }
    }
    if (prevBtn) {
        prevBtn.style.display = (!d && yestDate) ? "inline-flex" : "none";
        if (yestDate) prevBtn.title = `一键切到上一交易日 (${yestDate}) 复盘`;
    }
    if (clearBtn) {
        clearBtn.style.display = d ? "inline-flex" : "none";
    }
}

export function renderDateDropdown() {
    const dropdown = document.getElementById("globalDateDropdown");
    if (!dropdown) return;
    const dates = Array.isArray(store.tradingDates) ? store.tradingDates : [];
    const cur = store.selectedDate;
    const yestItem = dates.find((x) => x.is_yesterday) || dates[1] || dates[0];
    const yestDate = yestItem?.date || "";

    const quickHtml = `
        <div class="gdb-quick-row">
            <button type="button" class="gdb-quick-btn ${cur ? "" : "active"}" data-date="">🟢 实时 / 最新</button>
            <button type="button" class="gdb-quick-btn ${cur && cur === yestDate ? "active" : ""}" data-date="${escapeHtml(yestDate)}" ${yestDate ? "" : "disabled"}>⏮️ 上一交易日</button>
        </div>
    `;

    let listHtml = "";
    if (!dates.length) {
        listHtml = `<div style="padding:14px;text-align:center;font-size:12px;color:#64748b;">${tradingDatesLoading ? "正在加载交易日历..." : "暂无可用交易日"}</div>`;
    } else {
        listHtml = `<div class="gdb-list">${dates.map((item) => {
            const d = item.date;
            const cov = item.coverage || {};
            const badges = [];
            if (cov.intraday_full) badges.push('<span class="gdb-cov-badge cov-full" title="盘中情绪收盘全量存档">全</span>');
            if (cov.review_archived) badges.push('<span class="gdb-cov-badge cov-report" title="复盘日报存档">报</span>');
            if (cov.breadth_snapshot) badges.push('<span class="gdb-cov-badge" title="全A宽度快照">广</span>');
            if (cov.pulse_archived) badges.push('<span class="gdb-cov-badge cov-pulse" title="五指数量价脉搏存档">脉</span>');
            const tag = item.is_latest ? "最新" : (item.is_yesterday ? "昨日" : item.weekday || "");
            return `
                <div class="gdb-item ${cur === d ? "active" : ""}" data-date="${escapeHtml(d)}">
                    <div class="gdb-item-left">
                        <span>${escapeHtml(d)}</span>
                        <span class="gdb-weekday">${escapeHtml(tag)}</span>
                    </div>
                    <div class="gdb-cov-badges">${badges.join("") || '<span class="gdb-weekday">K线重算</span>'}</div>
                </div>
            `;
        }).join("")}</div>`;
    }

    const legendHtml = `<div class="gdb-legend">存档标识：全=盘中全量 · 报=复盘日报 · 广=宽度快照 · 脉=五指数脉搏</div>`;
    dropdown.innerHTML = quickHtml + listHtml + legendHtml;
}

export async function loadTradingDates(force = false) {
    if (tradingDatesLoading) return;
    if (!force && Array.isArray(store.tradingDates) && store.tradingDates.length > 0) return;
    tradingDatesLoading = true;
    renderDateDropdown();
    try {
        const res = await fetch("/api/market/trading-dates?limit=30");
        if (res.status === 401) {
            handleUnauthorized();
            return;
        }
        if (!res.ok) return;
        const json = await res.json();
        const data = json?.data;
        if (json?.status === "success" && data && Array.isArray(data.dates)) {
            store.tradingDates = data.dates;
            store.latestTradingDate = data.latest || data.dates[0]?.date || null;
        }
    } catch (e) {
        console.warn("Failed to load trading dates", e);
    } finally {
        tradingDatesLoading = false;
        syncDateBarUI();
        renderDateDropdown();
    }
}

export async function loadMarketIndices() {
    if (marketIndicesLoading) return;
    marketIndicesLoading = true;
    try {
        const res = await fetch("/api/market/indices");
        if (res.status === 401) {
            handleUnauthorized();
            return;
        }
        if (!res.ok) return;
        const json = await res.json();
        if (json.data) {
            const sig = JSON.stringify(json.data.map(x => [x.name, x.price, x.change_pct]));
            if (sig === lastIndicesSig) return;
            lastIndicesSig = sig;
            const container = document.getElementById("marketTicker");
            if (!container) return;
            container.innerHTML = json.data.map(idx => {
                const isUp = idx.change_pct >= 0;
                return `
                    <div class="ticker-item">
                        <span class="ticker-name">${escapeHtml(idx.name)}</span>
                        <span class="ticker-price" style="color: ${isUp ? "#e11d48" : "#059669"}">${Number(idx.price).toFixed(2)}</span>
                        <span class="ticker-chg ${isUp ? "up" : "down"}">${isUp ? "+" : ""}${Number(idx.change_pct).toFixed(2)}%</span>
                    </div>
                `;
            }).join("");
        }
    } catch (e) {
        console.error("Failed to load market indices", e);
    } finally {
        marketIndicesLoading = false;
    }
}

function _renderStyleChip(item) {
    const chg = Number(item.change_pct ?? 0);
    const isUp = chg >= 0;
    const dec = Number.isFinite(Number(item.decimals)) ? Number(item.decimals) : 2;
    const clickable = item.nav_market && item.nav_symbol;
    const navAttrs = clickable
        ? `data-nav-market="${escapeHtml(item.nav_market)}" data-nav-symbol="${escapeHtml(item.nav_symbol)}" title="点击进入美股大盘多周期研判"`
        : (item.role ? `title="${escapeHtml(item.role)}"` : "");
    return `
        <div class="gsb-chip ${clickable ? "is-clickable" : ""}" ${navAttrs}>
            <span class="gsb-chip-name">${escapeHtml(item.name || item.symbol)}</span>
            ${item.tag ? `<span class="gsb-chip-tag">${escapeHtml(item.tag)}</span>` : ""}
            <span class="gsb-chip-price">${Number(item.price).toFixed(dec)}</span>
            <span class="gsb-chip-pct ${isUp ? "up" : "down"}">${isUp ? "+" : ""}${chg.toFixed(2)}%</span>
        </div>
    `;
}

export function renderGlobalStyleBar(data) {
    if (!data) return;
    lastGlobalStyleData = data;
    const outerEl = document.getElementById("globalOuterTicker");
    const defEl = document.getElementById("globalDefenseTicker");
    const spreadEl = document.getElementById("globalStyleSpread");

    if (outerEl) {
        const list = Array.isArray(data.global_indices) ? data.global_indices : [];
        outerEl.innerHTML = list.length
            ? list.map(_renderStyleChip).join("")
            : `<span class="gsb-loading">外围数据同步中…</span>`;
    }
    if (defEl) {
        const dlist = Array.isArray(data.defense_indices) ? data.defense_indices : [];
        defEl.innerHTML = dlist.length
            ? dlist.map(_renderStyleChip).join("")
            : `<span class="gsb-loading">红利指数同步中…</span>`;
    }
    if (spreadEl) {
        const sc = data.style_compare || {};
        const rawTone = String(sc.tone || "neutral");
        const tone = ["neutral", "growth", "defense", "attack", "balanced"].includes(rawTone) ? rawTone : "neutral";
        spreadEl.className = `gsb-spread-pill tone-${tone}`;
        const replaySuffix = store.selectedDate ? " · 实时参考" : "";
        if (sc.available && sc.spread_pct != null) {
            const sign = sc.spread_pct >= 0 ? "+" : "";
            spreadEl.textContent = `${sc.label} ${sign}${Number(sc.spread_pct).toFixed(2)}%${replaySuffix}`;
            spreadEl.title = `${sc.detail || ""}${store.selectedDate ? "（历史回放模式下顶部外围与红利条维持当前实时参考）" : ""}`;
        } else {
            spreadEl.textContent = `${sc.label || "风格同步中"}${replaySuffix}`;
            spreadEl.title = sc.detail || "";
        }
    }
}

export async function loadGlobalStyleBar() {
    if (globalStyleLoading) return;
    globalStyleLoading = true;
    try {
        const res = await fetch("/api/market/global-style");
        if (res.status === 401) {
            handleUnauthorized();
            return;
        }
        if (!res.ok) return;
        const json = await res.json();
        if (json?.status === "success" && json.data) {
            const sig = JSON.stringify([
                json.data.style_compare?.spread_pct,
                (json.data.global_indices || []).map(x => [x.symbol, x.price, x.change_pct]),
                (json.data.defense_indices || []).map(x => [x.symbol, x.price, x.change_pct]),
            ]);
            if (sig !== lastGlobalStyleSig) {
                lastGlobalStyleSig = sig;
                renderGlobalStyleBar(json.data);
            }
        }
    } catch (e) {
        console.warn("Failed to load global style bar", e);
    } finally {
        globalStyleLoading = false;
    }
}

export async function triggerMarketScan() {
    const wrap = document.getElementById("scanProgressWrap");
    const fill = document.getElementById("scanProgressFill");
    const txt = document.getElementById("scanPercentText");

    if (!wrap || !fill || !txt) return;
    if (store.scanActive) return;

    store.scanActive = true;
    wrap.style.display = "block";
    fill.style.width = "0%";
    txt.innerText = "0%";
    emit("scan:state", { scanning: true });

    let timer = null;
    let sawRunning = false;
    let polls = 0;

    const finish = (ok) => {
        store.scanActive = false;
        clearInterval(timer);
        if (ok) {
            setTimeout(() => {
                wrap.style.display = "none";
                emit("scan:state", { scanning: false });
            }, 1000);
        } else {
            wrap.style.display = "none";
            emit("scan:state", { scanning: false });
        }
    };

    try {
        const startRes = await fetch("/api/screener/run?strategy=ALL&limit=120", { method: "POST" });
        if (startRes.status === 401) {
            handleUnauthorized();
            finish(false);
            return;
        }
        if (!startRes.ok) {
            console.warn("Scan start rejected:", startRes.status);
            finish(false);
            return;
        }
        const startJson = await startRes.json().catch(() => ({}));
        if (startJson.status === "running") {
            sawRunning = true;
        }

        timer = setInterval(async () => {
            polls += 1;
            try {
                const res = await fetch("/api/screener/status");
                if (res.status === 401) {
                    handleUnauthorized();
                    finish(false);
                    return;
                }
                if (!res.ok) {
                    finish(false);
                    return;
                }
                const st = await res.json();
                if (st.is_scanning || st.progress > 0) sawRunning = true;

                fill.style.width = `${st.progress}%`;
                txt.innerText = `${st.progress}%`;

                if (sawRunning && !st.is_scanning) {
                    finish(true);
                } else if (!sawRunning && polls >= 30) {
                    console.warn("Scan never observed running, giving up");
                    finish(false);
                }
            } catch (pollErr) {
                console.error("Scan poll error", pollErr);
                finish(false);
            }
        }, 1200);
    } catch (e) {
        console.error("Scan trigger error", e);
        finish(false);
    }
}

export function mountHeader() {
    if (headerMounted) return;
    headerMounted = true;

    const searchInput = document.getElementById("stockSearchInput");
    const searchBtn = document.getElementById("searchBtn");
    const searchDropdown = document.getElementById("searchDropdown");

    let debounceTimer = null;
    searchInput?.addEventListener("input", (e) => {
        clearTimeout(debounceTimer);
        const val = e.target.value.trim();
        if (!val) {
            if (searchDropdown) searchDropdown.style.display = "none";
            return;
        }
        debounceTimer = setTimeout(async () => {
            try {
                const res = await fetch(`/api/stock/list?query=${encodeURIComponent(val)}`);
                const json = await res.json();
                if (json.data && json.data.length > 0 && searchDropdown) {
                    rememberStockList(json.data);
                    searchDropdown.innerHTML = json.data.slice(0, 8).map(s => `
                        <div class="search-item" data-code="${escapeHtml(s.code)}" data-name="${escapeHtml(s.name || "")}">
                            <span><strong>${escapeHtml(s.code)}</strong> ${escapeHtml(s.name)}</span>
                            <span style="color: ${s.change_pct >= 0 ? "#e11d48" : "#059669"}">${Number(s.price).toFixed(2)} (${s.change_pct > 0 ? "+" : ""}${Number(s.change_pct)}%)</span>
                        </div>
                    `).join("");
                    searchDropdown.style.display = "block";
                } else if (searchDropdown) {
                    searchDropdown.style.display = "none";
                }
            } catch (err) {
                console.error("Search error", err);
            }
        }, 250);
    });

    searchDropdown?.addEventListener("click", (e) => {
        const item = e.target.closest(".search-item");
        if (item) {
            const code = item.dataset.code;
            const nm = item.dataset.name || resolveStockName(code);
            if (searchInput) searchInput.value = "";
            searchDropdown.style.display = "none";
            if (code) navigateToStock(code, { name: nm });
        }
    });

    searchBtn?.addEventListener("click", () => {
        const val = searchInput?.value.trim();
        if (val) {
            if (searchDropdown) searchDropdown.style.display = "none";
            navigateToStock(val);
        }
    });

    searchInput?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            const val = searchInput.value.trim();
            if (val) {
                if (searchDropdown) searchDropdown.style.display = "none";
                navigateToStock(val);
            }
        }
    });

    document.getElementById("runScanBtn")?.addEventListener("click", triggerMarketScan);

    document.getElementById("globalLogoutBtn")?.addEventListener("click", async () => {
        try {
            await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
        } catch (_) {}
        if (typeof window !== "undefined" && window.location) {
            window.location.replace("/login");
        }
    });

    const dateBar = document.getElementById("globalDateBar");
    const dateBtn = document.getElementById("globalDateBtn");
    const prevDayBtn = document.getElementById("globalPrevDayBtn");
    const dateClearBtn = document.getElementById("globalDateClearBtn");
    const dateDropdown = document.getElementById("globalDateDropdown");
    const replayBackBtn = document.getElementById("globalReplayBackBtn");

    prevDayBtn?.addEventListener("click", (e) => {
        e.stopPropagation();
        const dates = Array.isArray(store.tradingDates) ? store.tradingDates : [];
        const yestItem = dates.find((x) => x.is_yesterday) || dates[1];
        if (yestItem?.date) {
            if (dateDropdown) dateDropdown.style.display = "none";
            setSelectedDate(yestItem.date);
        }
    });

    dateBtn?.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!dateDropdown) return;
        const willOpen = dateDropdown.style.display === "none" || !dateDropdown.style.display;
        dateDropdown.style.display = willOpen ? "block" : "none";
        if (willOpen) {
            if (!store.tradingDates?.length) {
                loadTradingDates(true);
            } else {
                renderDateDropdown();
            }
        }
    });

    dateDropdown?.addEventListener("click", (e) => {
        const target = e.target.closest("[data-date]");
        if (!target || target.disabled) return;
        const raw = target.dataset.date || "";
        dateDropdown.style.display = "none";
        setSelectedDate(raw || null);
    });

    const resetToRealtime = () => {
        if (dateDropdown) dateDropdown.style.display = "none";
        setSelectedDate(null);
    };
    dateClearBtn?.addEventListener("click", resetToRealtime);
    replayBackBtn?.addEventListener("click", resetToRealtime);

    if (!dateDocClickBound && typeof document !== "undefined" && typeof document.addEventListener === "function") {
        dateDocClickBound = true;
        document.addEventListener("click", (e) => {
            if (!dateDropdown || dateDropdown.style.display === "none") return;
            if (dateBar && typeof dateBar.contains === "function" && !dateBar.contains(e.target)) {
                dateDropdown.style.display = "none";
            }
        });
    }

    on("date:changed", () => {
        syncDateBarUI();
        renderDateDropdown();
        if (lastGlobalStyleData) renderGlobalStyleBar(lastGlobalStyleData);
    });

    const styleBar = document.getElementById("globalStyleBar");
    const styleToggleBtn = document.getElementById("globalStyleToggleBtn");
    const syncStyleBarCollapse = (collapsed) => {
        if (styleBar) styleBar.classList.toggle("is-collapsed", collapsed);
        if (styleToggleBtn) {
            styleToggleBtn.textContent = collapsed ? "展开外围与红利对比 ▾" : "收起 ▴";
        }
    };
    let styleCollapsed = false;
    try {
        styleCollapsed = localStorage.getItem("aqm_style_bar_collapsed") === "1";
    } catch (_) {}
    syncStyleBarCollapse(styleCollapsed);

    styleToggleBtn?.addEventListener("click", () => {
        styleCollapsed = !styleCollapsed;
        syncStyleBarCollapse(styleCollapsed);
        try {
            localStorage.setItem("aqm_style_bar_collapsed", styleCollapsed ? "1" : "0");
        } catch (_) {}
    });

    styleBar?.addEventListener("click", (e) => {
        const chip = e.target.closest("[data-nav-market]");
        if (chip) {
            navigateToMacroIndex(chip.dataset.navSymbol || "usixic", chip.dataset.navMarket || "us");
        }
    });

    syncDateBarUI();
    loadMarketIndices();
    // 首屏非关键请求错峰拉取，保证大盘主屏首包 0 排队
    setTimeout(() => loadTradingDates(), 120);
    setTimeout(() => loadGlobalStyleBar(), 180);
    initGlobalWatchlist();
    subscribeChannel("indices", () => loadMarketIndices(), { debounceMs: 200 });
    subscribeChannel("global_style", () => loadGlobalStyleBar(), { debounceMs: 250 });
    registerGlobal("marketIndices", loadMarketIndices, 30000);
    registerGlobal("globalStyleBar", loadGlobalStyleBar, 30000);
}

