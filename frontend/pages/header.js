/**
 * 全局顶部栏控制器：三大指数行情条、个股检索下拉、盘后全市场扫描与跨页 Tab 触发
 */
import { escapeHtml } from "../core/format.js";
import { store, emit, navigateToStock } from "../core/store.js";
import { registerGlobal } from "../core/poller.js";

let marketIndicesLoading = false;
let headerMounted = false;

export async function loadMarketIndices() {
    if (marketIndicesLoading) return;
    marketIndicesLoading = true;
    try {
        const res = await fetch("/api/market/indices");
        const json = await res.json();
        if (json.data) {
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
        const startJson = await startRes.json().catch(() => ({}));
        if (startJson.status === "running") {
            sawRunning = true;
        }

        timer = setInterval(async () => {
            polls += 1;
            try {
                const res = await fetch("/api/screener/status");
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
                    searchDropdown.innerHTML = json.data.slice(0, 8).map(s => `
                        <div class="search-item" data-code="${escapeHtml(s.code)}">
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
            if (searchInput) searchInput.value = "";
            searchDropdown.style.display = "none";
            if (code) navigateToStock(code);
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

    loadMarketIndices();
    registerGlobal("marketIndices", loadMarketIndices, 30000);
}

