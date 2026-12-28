/**
 * 共振攻击图谱选股工作区 (v4.3.0)
 * 指数转折共振 × 主攻板块 × 中大盘 1-1/2-2 攻击图谱 × BBI/SKDJ/DMI/OBV/MFI 联合过滤
 */
import { escapeHtml } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { getOrInitChart, disposeChart } from "../../core/charts.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { store, navigateToStock, openStockQuickView } from "../../core/store.js";
import { rememberStockList, resolveStockName } from "../../core/stock_meta.js";
import { toggleWatchlistStock, isInWatchlist, onWatchlistChange } from "../../core/watchlist.js";
import { atlasTemplate } from "./template.js";

const atlasGuard = createAbortableGuard();
let currentPattern = "ALL";
let currentMinFloat = 50;
let currentMinAmount = 5;
let currentSectorFilter = "";
let currentWatchZone = "ALL";
let currentBtRegime = "all";
let currentSearchQuery = "";
let btExpanded = false;
let onlyBuyable = false;
let latestPayload = null;
let latestFetchedAt = 0;
let latestFetchedDate = "__init__";
let lastAtlasSig = "";
let staleRefreshTimer = null;
let mountedEl = null;

function fmtPct(v) {
    if (v == null || !Number.isFinite(Number(v))) return "--";
    const n = Number(v);
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function pctToneClass(v) {
    if (v == null || !Number.isFinite(Number(v))) return "flat";
    return Number(v) > 0 ? "up" : (Number(v) < 0 ? "down" : "flat");
}

function patternBadgeClass(pat) {
    if (pat === "2-2") return "pat-22";
    if (pat === "1-1") return "pat-11";
    if (pat === "REVERSAL") return "pat-rev";
    if (pat === "BREAKOUT") return "pat-brk";
    if (pat === "ACCUM") return "pat-acc";
    return "pat-plain";
}

function normalizeSearchCode(raw) {
    const m = String(raw || "").trim().match(/^(?:sh|sz|bj)?(\d{6})$/i);
    return m ? m[1] : "";
}

function matchAtlasItem(item, rawQuery) {
    const q = String(rawQuery || "").trim().toLowerCase();
    if (!q) return true;
    const stripped = q.replace(/^(sh|sz|bj)/, "");
    const code = String(item?.code || "").toLowerCase();
    const name = String(item?.name || "").toLowerCase();
    const board = String(item?.board_name || "").toLowerCase();
    if (code.includes(q) || name.includes(q) || board.includes(q)) return true;
    if (stripped && code.includes(stripped)) return true;
    return false;
}

function renderAtlasSearchResult(data) {
    const box = document.getElementById("atlasSearchResult");
    if (!box) return;
    const raw = currentSearchQuery.trim();
    if (!raw) {
        box.style.display = "none";
        box.innerHTML = "";
        return;
    }

    const candList = Array.isArray(data?.candidates) ? data.candidates : [];
    const watchList = Array.isArray(data?.watchlist?.items) ? data.watchlist.items : [];
    const candHits = candList.filter(c => matchAtlasItem(c, raw));
    const watchHits = watchList.filter(w => matchAtlasItem(w, raw));

    const mergedMap = new Map();
    for (const c of candHits) {
        mergedMap.set(c.code, { code: c.code, name: c.name, inCandidates: true, inWatchlist: false, cand: c, watch: null });
    }
    for (const w of watchHits) {
        const existing = mergedMap.get(w.code);
        if (existing) {
            existing.inWatchlist = true;
            existing.watch = w;
        } else {
            mergedMap.set(w.code, { code: w.code, name: w.name, inCandidates: false, inWatchlist: true, cand: null, watch: w });
        }
    }
    const merged = Array.from(mergedMap.values());

    box.style.display = "block";
    box.classList.remove("is-hit", "is-miss");

    if (merged.length > 0) {
        box.classList.add("is-hit");
        const shown = merged.slice(0, 10);
        const rowsHtml = shown.map(entry => {
            const ref = entry.cand || entry.watch || {};
            const pools = [];
            if (entry.inCandidates) pools.push(`<span class="asr-pool-badge pool-cand">🧭 当日攻击图谱</span>`);
            if (entry.inWatchlist) pools.push(`<span class="asr-pool-badge pool-watch">🎯 近3日低吸池</span>`);
            const pat = ref.primary_pattern || "";
            const patLbl = ref.primary_label || pat || "--";
            const dipTxt = Array.isArray(ref.dip_zone) && ref.dip_zone.length === 2
                ? `${Number(ref.dip_zone[0]).toFixed(2)}~${Number(ref.dip_zone[1]).toFixed(2)}`
                : "--";
            const defTxt = ref.defense_price != null ? Number(ref.defense_price).toFixed(2) : "--";
            return `
            <div class="asr-item">
                <div class="asr-item-main">
                    <button type="button" class="asc-stock-link" data-jump-code="${escapeHtml(entry.code)}" title="打开个股量化看板">
                        ${escapeHtml(entry.name || entry.code)} <small>${escapeHtml(entry.code)}</small>
                    </button>
                    ${pools.join("")}
                    <span class="asc-pat-badge ${patternBadgeClass(pat)}">${escapeHtml(patLbl)}</span>
                    <span class="asr-chg ${pctToneClass(ref.pct)}">${fmtPct(ref.pct)}</span>
                    <span class="asr-meta">低吸 ${dipTxt} · 防守 ${defTxt}</span>
                </div>
                <div class="asr-item-ops">
                    <button type="button" class="asr-action-btn" data-locate-code="${escapeHtml(entry.code)}">📍 定位</button>
                    <button type="button" class="asr-action-btn" data-peek-code="${escapeHtml(entry.code)}">👁 速览</button>
                </div>
            </div>`;
        }).join("");
        const moreHint = merged.length > 10
            ? `<div class="asr-more-hint">还有 ${merged.length - 10} 只匹配标的，已在下方列表中过滤展示。</div>`
            : "";
        box.innerHTML = `
            <div class="asr-head">✅ 已在池子中：找到 <strong>${merged.length}</strong> 只匹配标的（当日攻击图谱池 ${candHits.length} 只 · 近3日分歧低吸池 ${watchHits.length} 只）</div>
            <div class="asr-list">${rowsHtml}</div>
            ${moreHint}`;
        return;
    }

    box.classList.add("is-miss");
    const patLabel = currentPattern === "ALL" ? "全部形态" : currentPattern;
    const extraFilters = [];
    if (currentSectorFilter) extraFilters.push(`板块：${currentSectorFilter}`);
    if (onlyBuyable) extraFilters.push("仅看未涨停");
    const extraTxt = extraFilters.length ? ` · ${extraFilters.join(" · ")}` : "";
    const canRelax = currentMinFloat > 50 || currentMinAmount > 5 || currentPattern !== "ALL" || Boolean(currentSectorFilter) || onlyBuyable;
    const code6 = normalizeSearchCode(raw);

    const actions = [];
    if (canRelax) {
        actions.push(`<button type="button" class="asr-action-btn primary" data-atlas-relax-search="1">放宽至最低门槛重查（≥50亿 / ≥5亿 / 全部形态）</button>`);
    }
    if (code6) {
        actions.push(`<button type="button" class="asr-action-btn" data-peek-code="${escapeHtml(code6)}">👁 速览 ${escapeHtml(code6)}</button>`);
        actions.push(`<button type="button" class="asr-action-btn" data-jump-code="${escapeHtml(code6)}">📊 打开个股看板</button>`);
    }

    box.innerHTML = `
        <div class="asr-head">❌ 「${escapeHtml(raw)}」当前不在「当日攻击图谱池」和「近3日分歧低吸监控池」中</div>
        <div class="asr-miss-meta">当前门槛：流通市值 ≥ ${currentMinFloat}亿 · 成交额 ≥ ${currentMinAmount}亿 · 形态：${escapeHtml(patLabel)}${escapeHtml(extraTxt)}</div>
        ${actions.length ? `<div class="asr-actions">${actions.join("")}</div>` : ""}`;
}

/**
 * 渲染最近 12 根 K 线 + BBI 曲线 + 底部量柱 SVG，用光框高亮标出 1-1 / 2-2 进攻阳线
 */
export function renderMiniKlineSvg(bars = []) {
    if (!Array.isArray(bars) || !bars.length) {
        return `<div class="atlas-mini-empty">暂无 K 线序列</div>`;
    }
    const W = 280;
    const H = 98;
    const padX = 8;
    const kTop = 10;
    const kBottom = 68;
    const vTop = 74;
    const vBottom = 93;

    let minP = Infinity;
    let maxP = -Infinity;
    let maxV = 0;
    for (const b of bars) {
        const vals = [b.low, b.high, b.bbi].filter(x => x != null && Number.isFinite(Number(x)));
        for (const v of vals) {
            minP = Math.min(minP, Number(v));
            maxP = Math.max(maxP, Number(v));
        }
        maxV = Math.max(maxV, Number(b.volume) || 0);
    }
    if (!Number.isFinite(minP) || !Number.isFinite(maxP) || maxP <= minP) {
        minP = 0;
        maxP = 1;
    }
    const padP = (maxP - minP) * 0.08 || 0.1;
    minP -= padP;
    maxP += padP;
    const yPrice = (p) => kBottom - ((Number(p) - minP) / (maxP - minP)) * (kBottom - kTop);

    const n = bars.length;
    const step = (W - padX * 2) / Math.max(1, n);
    const bodyW = Math.max(5, Math.min(11, step * 0.56));

    const hlIndices = [];
    const candles = [];
    const vols = [];
    const bbiPts = [];

    bars.forEach((b, idx) => {
        const cx = padX + (idx + 0.5) * step;
        const o = Number(b.open ?? b.close ?? 0);
        const c = Number(b.close ?? o);
        const h = Number(b.high ?? Math.max(o, c));
        const l = Number(b.low ?? Math.min(o, c));
        const isUp = c >= o;
        const color = isUp ? "#dc2626" : "#059669";

        const yh = yPrice(h);
        const yl = yPrice(l);
        const yo = yPrice(o);
        const yc = yPrice(c);
        const topY = Math.min(yo, yc);
        const rectH = Math.max(2, Math.abs(yo - yc));

        if (b.highlight) hlIndices.push(idx);
        candles.push(
            `<line x1="${cx.toFixed(1)}" y1="${yh.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yl.toFixed(1)}" stroke="${color}" stroke-width="1.2"/>`
            + `<rect x="${(cx - bodyW / 2).toFixed(1)}" y="${topY.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${rectH.toFixed(1)}" rx="1" fill="${color}"/>`
        );

        const volVal = Number(b.volume) || 0;
        const vh = maxV > 0 ? Math.max(2, (volVal / maxV) * (vBottom - vTop)) : 2;
        vols.push(
            `<rect x="${(cx - bodyW / 2).toFixed(1)}" y="${(vBottom - vh).toFixed(1)}" width="${bodyW.toFixed(1)}" height="${vh.toFixed(1)}" rx="1" fill="${color}" opacity="0.55"/>`
        );

        if (b.bbi != null && Number.isFinite(Number(b.bbi))) {
            bbiPts.push(`${cx.toFixed(1)},${yPrice(b.bbi).toFixed(1)}`);
        }
    });

    let hlBox = "";
    if (hlIndices.length) {
        const firstIdx = hlIndices[0];
        const lastIdx = hlIndices[hlIndices.length - 1];
        const bx = padX + firstIdx * step + 1;
        const bw = (lastIdx - firstIdx + 1) * step - 2;
        hlBox = `<rect x="${bx.toFixed(1)}" y="4" width="${Math.max(12, bw).toFixed(1)}" height="${(vBottom - 1).toFixed(1)}" rx="4" fill="rgba(217, 119, 6, 0.10)" stroke="#d97706" stroke-width="1.3" stroke-dasharray="3 2"/>`;
    }

    const bbiLine = bbiPts.length >= 2
        ? `<polyline points="${bbiPts.join(" ")}" fill="none" stroke="#0284c7" stroke-width="1.4" stroke-linejoin="round"/>`
        : "";

    return `
        <svg class="atlas-mini-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-label="12日K线图谱">
            ${hlBox}
            <line x1="${padX}" y1="${kBottom + 3}" x2="${W - padX}" y2="${kBottom + 3}" stroke="#e2e8f0" stroke-width="0.8"/>
            ${vols.join("")}
            ${candles.join("")}
            ${bbiLine}
        </svg>`;
}

function renderTopologyChart(graph) {
    const el = document.getElementById("atlasTopologyChart");
    if (!el) return;
    const hasStockNode = Boolean(graph && Array.isArray(graph.nodes) && graph.nodes.some(n => n.node_type === "stock"));
    if (!hasStockNode) {
        disposeChart(el);
        el.innerHTML = `<div class="atlas-graph-empty">当前筛选条件下暂无命中的中大盘个股，可尝试切换「全部形态」或调低市值/成交额门槛。</div>`;
        return;
    }
    if (el.querySelector(".atlas-graph-empty")) el.innerHTML = "";
    const chart = getOrInitChart(el);
    if (!chart) return;

    const palette = ["#0284c7", "#0ea5e9", "#dc2626", "#d97706", "#7c3aed", "#0d9488", "#64748b"];
    const option = {
        tooltip: {
            trigger: "item",
            backgroundColor: "rgba(15, 23, 42, 0.94)",
            borderColor: "#334155",
            textStyle: { color: "#f8fafc", fontSize: 12 },
            formatter: (params) => {
                if (params.dataType !== "node") return "";
                const d = params.data || {};
                const m = d.meta || {};
                if (d.node_type === "index") {
                    return `<strong>${escapeHtml(d.name)}</strong><br/>${escapeHtml(m.desc || "")}<br/>参考仓位：${escapeHtml(m.position_hint || "--")}`;
                }
                if (d.node_type === "sector") {
                    return `<strong>板块：${escapeHtml(d.name)}</strong><br/>涨幅：${fmtPct(m.pct)} ｜ 净流：${m.net_yi != null ? `${m.net_yi}亿` : "--"}<br/>入选核心股：${m.matched_count || 0} 只（点击筛选）`;
                }
                return `<strong>${escapeHtml(d.stock_name || d.name)} (${escapeHtml(d.code || "")})</strong><br/>图谱：${escapeHtml(m.pattern || "--")} ｜ 评分：${m.score ?? "--"} 分<br/>涨幅：${fmtPct(m.pct)} ｜ 成交额：${m.amount_yi ?? "--"}亿 ｜ 流通：${m.float_yi != null ? `${m.float_yi}亿` : "历史面板"}<br/>状态：${escapeHtml(m.buy_status || "--")}（点击查看个股看板）`;
            },
        },
        series: [{
            type: "graph",
            layout: "none",
            roam: false,
            left: "4%",
            right: "14%",
            top: 20,
            bottom: 20,
            categories: (graph.categories || []).map((c, idx) => ({
                name: c.name,
                itemStyle: { color: palette[idx % palette.length] },
            })),
            data: (graph.nodes || []).map(n => ({
                ...n,
                label: {
                    show: true,
                    position: n.node_type === "stock" ? "right" : (n.node_type === "index" ? "bottom" : "top"),
                    color: "#0f172a",
                    fontSize: n.node_type === "stock" ? 11 : 12,
                    fontWeight: n.node_type === "stock" ? 600 : 700,
                },
            })),
            links: (graph.links || []).map(l => ({
                ...l,
                lineStyle: { color: "#94a3b8", width: 1.4, curveness: 0.14, opacity: 0.72 },
            })),
            emphasis: { focus: "adjacency", lineStyle: { width: 2.5, color: "#0284c7" } },
        }],
    };
    chart.setOption(option, true);

    chart.off("click");
    chart.on("click", (params) => {
        if (params.dataType !== "node") return;
        const d = params.data || {};
        if (d.node_type === "sector" && d.board_name) {
            currentSectorFilter = currentSectorFilter === d.board_name ? "" : d.board_name;
            if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
        } else if (d.node_type === "stock" && d.code) {
            openStockQuickView(d.code, { name: d.stock_name || d.name || resolveStockName(d.code) });
        }
    });
}

function renderBacktest(bt) {
    const wrap = document.getElementById("atlasBtTableWrap");
    const metaEl = document.getElementById("atlasBtMeta");
    const cavEl = document.getElementById("atlasBtCaveats");
    if (!wrap) return;

    if (!bt || !bt.available) {
        wrap.innerHTML = `<div class="atlas-empty-mini">${escapeHtml(bt?.message || "暂无足够点时间历史回测样本。")}</div>`;
        if (cavEl) cavEl.innerHTML = "";
        return;
    }
    if (metaEl) {
        const sigRange = (bt.signal_from && bt.signal_to)
            ? `信号区间 ${bt.signal_from} ~ ${bt.signal_to}（面板 ${bt.sample_from} ~ ${bt.sample_to}）`
            : `区间 ${bt.sample_from} ~ ${bt.sample_to}`;
        const srcTag = bt.panel_source === "seed_120d" ? "120日种子包" : (bt.panel_source === "full" ? "完整面板" : "");
        const srcTxt = srcTag ? ` · 数据源 ${srcTag}` : "";
        metaEl.textContent = `${sigRange}${srcTxt} · 触发反弹窗口 ${bt.trigger_days || 0} 天 · 已扣双边 ${bt.cost_pct}% 交易成本（点击右侧展开双口径对照）`;
    }
    const dual = bt.dual_comparison && bt.dual_comparison[currentBtRegime];
    if (dual) {
        const pats = ["2-2", "1-1", "REVERSAL", "BREAKOUT", "ACCUM"];
        const fmtArm = (arm, isDip) => {
            if (!arm || arm.status !== "ok") {
                return `<td colspan="${isDip ? 7 : 6}" class="bt-insufficient">样本不足（${arm?.n ?? 0} 条）</td>`;
            }
            const fillCol = isDip ? `<td>${arm.fill_rate_pct != null ? `${arm.fill_rate_pct}%` : "--"}</td>` : "";
            const stopRetTxt = arm.stopped_ret_5d_median != null ? `｜止损后 ${fmtPct(arm.stopped_ret_5d_median)}` : "";
            return `
                <td>${arm.n}</td>
                ${fillCol}
                <td class="${pctToneClass(arm.ret_3d_median)}">${fmtPct(arm.ret_3d_median)}</td>
                <td class="${pctToneClass(arm.ret_5d_median)}">${fmtPct(arm.ret_5d_median)}</td>
                <td class="${pctToneClass(arm.ret_10d_median)}">${fmtPct(arm.ret_10d_median)}</td>
                <td>${arm.pos_rate_5d_pct != null ? `${arm.pos_rate_5d_pct}%` : "--"}</td>
                <td class="${pctToneClass(arm.max_dd_5d_median)}">${fmtPct(arm.max_dd_5d_median)} <small class="bt-stop-sub">止损 ${arm.stop_trigger_rate_pct ?? "--"}%${stopRetTxt}</small></td>
            `;
        };
        const dualRows = pats.map(p => {
            const row = dual[p];
            if (!row) return "";
            return `<tr>
                <td><strong>${escapeHtml(row.label || p)}</strong></td>
                ${fmtArm(row.chase_next_open, false)}
                ${fmtArm(row.dip_3d_entry, true)}
            </tr>`;
        }).join("");
        wrap.innerHTML = `
            <table class="atlas-bt-table atlas-bt-dual">
                <thead>
                    <tr>
                        <th rowspan="2">起爆图谱（高容量中大盘）</th>
                        <th colspan="6">口径 A：起爆次日开盘直追</th>
                        <th colspan="7">口径 B：3日内回踩分歧低吸区介入</th>
                    </tr>
                    <tr>
                        <th>样本</th><th>3日中位</th><th>5日中位(未止损)</th><th>10日中位</th><th>5日正占比</th><th>5日回撤/止损后5日</th>
                        <th>成交</th><th>成交率</th><th>3日中位</th><th>5日中位(未止损)</th><th>10日中位</th><th>5日正占比</th><th>5日回撤/止损后5日</th>
                    </tr>
                </thead>
                <tbody>${dualRows}</tbody>
            </table>`;
    } else {
        const rowsHtml = (bt.strategies || []).map(s => {
            if (s.status !== "ok") {
                return `<tr><td>${escapeHtml(s.label)}</td><td>${s.n || 0}</td><td colspan="6" class="bt-insufficient">样本不足（&lt; 5 条），暂不输出统计均值</td></tr>`;
            }
            return `<tr>
                <td><strong>${escapeHtml(s.label)}</strong></td>
                <td>${s.n}</td>
                <td class="${pctToneClass(s.t1_avg_pct)}">${fmtPct(s.t1_avg_pct)}</td>
                <td>${s.t1_win_pct != null ? `${s.t1_win_pct}%` : "--"}</td>
                <td class="${pctToneClass(s.t3_avg_pct)}">${fmtPct(s.t3_avg_pct)}</td>
                <td>${s.t3_win_pct != null ? `${s.t3_win_pct}%` : "--"}</td>
                <td class="${pctToneClass(s.t5_avg_pct)}">${fmtPct(s.t5_avg_pct)}</td>
                <td class="${pctToneClass(s.t3_alpha_pct)}">${s.t3_alpha_pct != null ? fmtPct(s.t3_alpha_pct) : "基准"}</td>
            </tr>`;
        }).join("");

        wrap.innerHTML = `
            <table class="atlas-bt-table">
                <thead>
                    <tr>
                        <th>图谱形态（高容量中大盘）</th>
                        <th>触发样本数</th>
                        <th>T+1 均值</th>
                        <th>T+1 正收益占比</th>
                        <th>T+3 均值</th>
                        <th>T+3 正收益占比</th>
                        <th>T+5 均值</th>
                        <th>T+3 超额对照</th>
                    </tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
            </table>`;
    }
    if (cavEl) {
        cavEl.innerHTML = (bt.caveats || []).map(c => `<p>• ${escapeHtml(c)}</p>`).join("");
    }
}

export function renderAtlasPage(data, opts = {}) {
    if (!data) return;
    latestPayload = data;
    rememberStockList(data.candidates);
    rememberStockList(data.watchlist?.items);
    const mkt = data.market_context || {};

    const timeEl = document.getElementById("atlasUpdateTime");
    if (timeEl) {
        const srcBadge = data.panel_source === "seed_120d" ? "120日种子包" : (data.panel_source === "full" ? "完整面板" : "");
        const lagHint = data.panel_stale ? "（已自动切实时日K）" : "";
        const panelBadge = srcBadge ? ` · ${srcBadge}至 ${data.panel_asof_date || "--"}${lagHint}` : "";
        const staleBadge = data.is_stale_refreshing ? " · 后台刷新中..." : "";
        timeEl.textContent = (data.mode === "history"
            ? `历史截面 ${data.target_date || "--"}`
            : `更新于 ${data.updated_at || "--"}`) + panelBadge + staleBadge;
    }

    const replayBanner = document.getElementById("atlasReplayBanner");
    const replayText = document.getElementById("atlasReplayText");
    if (replayBanner) {
        const isHist = data.mode === "history";
        replayBanner.style.display = isHist ? "flex" : "none";
        if (isHist && replayText && data.history_note) replayText.textContent = data.history_note;
    }

    const winLabel = document.getElementById("atlasWindowLabel");
    if (winLabel) winLabel.textContent = mkt.window_label || "大盘共振窗口待评估";
    const winDesc = document.getElementById("atlasWindowDesc");
    if (winDesc) winDesc.textContent = mkt.window_desc || "";
    const posHint = document.getElementById("atlasPosHint");
    if (posHint) posHint.textContent = mkt.position_hint || "--";
    const resLbl = document.getElementById("atlasResonanceLabel");
    if (resLbl) resLbl.textContent = mkt.resonance_label || "--";
    const turnEl = document.getElementById("atlasTurnTime");
    if (turnEl) turnEl.textContent = data.index_turn_time || (data.mode === "history" ? "历史模式不涉及" : "暂未触发日内统一拐点");

    const idxGrid = document.getElementById("atlasIndicesGrid");
    if (idxGrid) {
        idxGrid.innerHTML = (mkt.indices || []).map(idx => `
            <div class="atlas-idx-mini">
                <div class="aim-top">
                    <span class="aim-name">${escapeHtml(idx.name || idx.symbol)}</span>
                    <span class="aim-chg ${pctToneClass(idx.today_pct)}">${fmtPct(idx.today_pct)}</span>
                </div>
                <div class="aim-sub">
                    <span>昨 ${fmtPct(idx.prev_pct)}</span>
                    <span>15日回撤 ${idx.drawdown_15d_pct != null ? `${idx.drawdown_15d_pct}%` : "--"}</span>
                </div>
            </div>`).join("");
    }

    if (!opts.skipGraph) renderTopologyChart(data.graph);
    renderAtlasSearchResult(data);

    let list = Array.isArray(data.candidates) ? data.candidates : [];
    if (currentSectorFilter) list = list.filter(c => c.board_name === currentSectorFilter);
    if (onlyBuyable) list = list.filter(c => !c.is_limit_up);
    if (currentSearchQuery.trim()) list = list.filter(c => matchAtlasItem(c, currentSearchQuery));

    const clearBtn = document.getElementById("atlasSectorClearBtn");
    if (clearBtn) {
        clearBtn.style.display = currentSectorFilter ? "inline-flex" : "none";
        if (currentSectorFilter) clearBtn.textContent = `板块：${currentSectorFilter} ✕`;
    }

    const sumEl = document.getElementById("atlasCountSummary");
    const patCounts = data.summary?.pattern_counts || {};
    if (sumEl) {
        const searchHint = currentSearchQuery.trim() ? ` · 搜索「${currentSearchQuery.trim()}」过滤中` : "";
        sumEl.textContent = `当前筛选共 ${list.length} 只中大盘核心标的 · 2-2 双阳 ${patCounts["2-2"] || 0} 只 · 1-1 首阳 ${patCounts["1-1"] || 0} 只 · 反包 ${patCounts.REVERSAL || 0} 只 · 突破 ${patCounts.BREAKOUT || 0} 只 · 潜伏 ${patCounts.ACCUM || 0} 只${searchHint}`;
    }

    const cardsEl = document.getElementById("atlasCardsGrid");
    if (cardsEl) {
        if (!list.length) {
            cardsEl.innerHTML = currentSearchQuery.trim()
                ? `<div class="atlas-empty-box">当日攻击图谱池中暂无匹配「${escapeHtml(currentSearchQuery.trim())}」的标的；可查看上方诊断提示或清空搜索查看全部标的。</div>`
                : `<div class="atlas-empty-box">当前门槛（流通市值 ≥ ${currentMinFloat}亿 / 成交额 ≥ ${currentMinAmount}亿）下暂无命中该图谱的标的；可点击上方「全部形态」或调低至「≥ 50亿」查看扩展观察池。</div>`;
        } else {
            cardsEl.innerHTML = list.map(c => {
                const patCls = patternBadgeClass(c.primary_pattern);
                const floatText = c.float_yi != null ? (data.mode === "history" ? `约${c.float_yi}亿` : `${c.float_yi}亿`) : "历史面板";
                const dipTxt = Array.isArray(c.dip_zone) && c.dip_zone.length === 2
                    ? `${c.dip_zone[0].toFixed(2)} ~ ${c.dip_zone[1].toFixed(2)}`
                    : "--";
                const indHtml = (c.indicators || []).map(it =>
                    `<span class="atlas-ind-pill st-${escapeHtml(it.status)}" title="${escapeHtml(it.detail || "")}">${escapeHtml(it.key)}·${escapeHtml(it.status === "bull" ? "强" : (it.status === "warn" ? "高" : "平"))}</span>`
                ).join("");
                return `
                <article class="atlas-stock-card" data-code="${escapeHtml(c.code)}">
                    <div class="asc-head">
                        <div class="asc-title-group">
                            <button type="button" class="asc-stock-link" data-jump-code="${escapeHtml(c.code)}" title="打开个股量化看板">
                                ${escapeHtml(c.name)} <small>${escapeHtml(c.code)}</small>
                            </button>
                            <span class="asc-pat-badge ${patCls}">${escapeHtml(c.primary_label)}</span>
                            <span class="asc-board-tag">${escapeHtml(c.board_name || "主线")}</span>
                        </div>
                        <div class="asc-score-wrap">
                            <button type="button" class="mini-peek-btn" data-peek-code="${escapeHtml(c.code)}" title="右侧滑出K线速览">👁 速览</button>
                            <button type="button" class="wl-star-btn ${isInWatchlist(c.code) ? "active" : ""}" data-atlas-star="${escapeHtml(c.code)}" title="加入或移出个人自选盯盘">${isInWatchlist(c.code) ? "★" : "⭐"}</button>
                            <span class="asc-score-num">${c.score ?? "--"}</span><small>分</small>
                        </div>
                    </div>
                    <div class="asc-metrics-row">
                        <span class="asc-chg ${pctToneClass(c.pct)}">${fmtPct(c.pct)}</span>
                        <span>2日 ${fmtPct(c.ret2_pct)}</span>
                        <span>量比 <strong>${c.vol_ratio != null ? `${c.vol_ratio}x` : "--"}</strong></span>
                        <span>成交 <strong>${c.amount_yi != null ? `${c.amount_yi}亿` : "--"}</strong></span>
                        <span>流通 <strong>${floatText}</strong></span>
                        <span class="asc-buy-tag tone-${escapeHtml(c.buy_tone || "buyable")}">${escapeHtml(c.buy_status || "可跟踪")}</span>
                    </div>
                    ${c.sync_label && c.sync_label !== "—" ? `<div class="asc-sync-row">分时先手：<strong>${escapeHtml(c.sync_label)}</strong></div>` : ""}
                    <div class="asc-svg-wrap">${renderMiniKlineSvg(c.mini_kline)}</div>
                    <p class="asc-pat-reason">${escapeHtml(c.pattern_reason || "")}</p>
                    <div class="asc-dip-box">
                        <span>🎯 分歧低吸区：<strong>${dipTxt}</strong></span>
                        <span>🛡️ 结构防守：<strong>${c.defense_price != null ? Number(c.defense_price).toFixed(2) : "--"}</strong></span>
                    </div>
                    <div class="asc-ind-row">${indHtml}</div>
                </article>`;
            }).join("");
        }
    }

    renderBacktest(data.backtest);
    renderWatchlist(data.watchlist, data.mode);
    const disc = document.getElementById("atlasDisclaimer");
    if (disc && data.disclaimer) disc.textContent = data.disclaimer;
}

export function renderWatchlist(wl, mode = "live") {
    const body = document.getElementById("atlasWatchlistBody");
    const brokenEl = document.getElementById("atlasWatchlistBrokenHint");
    const tabsEl = document.getElementById("atlasWatchZoneTabs");
    if (!body) return;

    const broken = Number(wl?.broken_count || 0);
    if (brokenEl) {
        brokenEl.textContent = broken > 0
            ? `已严格剔除跌破结构防守线 ${broken} 只`
            : "当前起爆样本均守住结构防守";
    }

    const zc = wl?.zone_counts || {};
    const total = Number(wl?.total || 0);
    if (tabsEl) {
        const labels = {
            ALL: `全部有效 (${total})`,
            in_dip_zone: `🎯 正处低吸区 (${zc.in_dip_zone || 0})`,
            near_dip_zone: `👀 临近分歧区 (${zc.near_dip_zone || 0})`,
            strong_run: `🚀 强势延续 (${zc.strong_run || 0})`,
            near_defense: `⚠️ 逼近防守线 (${zc.near_defense || 0})`,
        };
        tabsEl.querySelectorAll("[data-watch-zone]").forEach(btn => {
            const k = btn.dataset.watchZone || "ALL";
            if (labels[k]) btn.textContent = labels[k];
            btn.classList.toggle("active", k === currentWatchZone);
        });
    }

    let items = Array.isArray(wl?.items) ? wl.items : [];
    if (currentWatchZone !== "ALL") {
        items = items.filter(w => w.zone_code === currentWatchZone);
    }
    if (currentSearchQuery.trim()) {
        items = items.filter(w => matchAtlasItem(w, currentSearchQuery));
    }
    if (!items.length) {
        body.innerHTML = currentSearchQuery.trim()
            ? `<div class="atlas-empty-mini">近 3 日分歧低吸监控池中暂无匹配「${escapeHtml(currentSearchQuery.trim())}」的标的。</div>`
            : `<div class="atlas-empty-mini">当前门槛或分歧状态下暂无未破位的近 3 日起爆标的，可切换「全部有效」或调整上方市值/形态条件。</div>`;
        return;
    }

    const rowsHtml = items.map(w => {
        const dipTxt = Array.isArray(w.dip_zone) && w.dip_zone.length === 2
            ? `${Number(w.dip_zone[0]).toFixed(2)} ~ ${Number(w.dip_zone[1]).toFixed(2)}`
            : "--";
        const floatTxt = w.float_yi != null ? (mode === "history" ? `约${w.float_yi}亿` : `${w.float_yi}亿`) : "--";
        const excessHtml = w.excess_vs_sh_pct != null
            ? `<span class="awl-excess ${Number(w.excess_vs_sh_pct) >= 0 ? "up" : "down"}">较上证 ${fmtPct(w.excess_vs_sh_pct)}</span>`
            : "";
        return `
        <tr data-watch-code="${escapeHtml(w.code)}">
            <td>
                <button type="button" class="asc-stock-link" data-jump-code="${escapeHtml(w.code)}">${escapeHtml(w.name)} <small>${escapeHtml(w.code)}</small></button>
                <div class="awl-sub-meta">流通 ${floatTxt} · 成交 ${w.amount_yi ?? "--"}亿</div>
            </td>
            <td>
                <span class="asc-pat-badge ${patternBadgeClass(w.primary_pattern)}">${escapeHtml(w.primary_label)}</span>
                <div class="awl-sub-meta">${w.days_ago}日前 (${escapeHtml(w.trigger_date || "--")}) ${fmtPct(w.trigger_pct)}</div>
            </td>
            <td>
                <span class="awl-zone-badge z-${escapeHtml(w.zone_code || "near_dip_zone")}" title="${escapeHtml(w.zone_hint || "")}">${escapeHtml(w.zone_label || "--")}</span>
            </td>
            <td>
                <strong>${w.price != null ? Number(w.price).toFixed(2) : "--"}</strong>
                <span class="${pctToneClass(w.pct)}">${fmtPct(w.pct)}</span>
                <div class="awl-sub-meta">自起爆 ${fmtPct(w.since_trigger_pct)} ${excessHtml}</div>
            </td>
            <td>
                <div class="awl-dip-val">${dipTxt}</div>
                <div class="awl-sub-meta">防守 ${w.defense_price != null ? Number(w.defense_price).toFixed(2) : "--"} (垫 +${w.dist_to_defense_pct ?? "--"}%)</div>
            </td>
            <td>
                <div style="display:flex;align-items:center;gap:4px;">
                    <button type="button" class="mini-peek-btn" data-peek-code="${escapeHtml(w.code)}" title="右侧滑出K线速览">👁</button>
                    <button type="button" class="wl-star-btn ${isInWatchlist(w.code) ? "active" : ""}" data-awl-star="${escapeHtml(w.code)}" title="加入或移出个人自选盯盘">${isInWatchlist(w.code) ? "★ 已自选" : "⭐ 盯盘"}</button>
                </div>
            </td>
        </tr>`;
    }).join("");

    body.innerHTML = `
        <div class="awl-table-wrap">
            <table class="awl-table">
                <thead>
                    <tr>
                        <th>核心标的</th>
                        <th>起爆信号</th>
                        <th>分歧位置状态</th>
                        <th>现价 / 抗跌表现</th>
                        <th>分歧低吸区 / 防守线</th>
                        <th>自选</th>
                    </tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
            </table>
        </div>`;
}

export async function loadAtlasPicks(force = false, opts = {}) {
    const silent = !!opts.silent;
    const { token: reqId, signal } = atlasGuard.next();
    const params = new URLSearchParams({
        min_float_yi: String(currentMinFloat),
        min_amount_yi: String(currentMinAmount),
        pattern: currentPattern,
    });
    if (store.selectedDate) {
        params.set("date", store.selectedDate);
        const metaEl = document.getElementById("atlasUpdateMeta");
        if (metaEl && !silent) metaEl.textContent = `正在切换至 ${store.selectedDate} 历史截面...`;
    }
    if (force) params.set("force", "true");

    try {
        const res = await fetch(`/api/atlas/picks?${params.toString()}`, signal ? { signal } : {});
        const json = await res.json();
        if (!atlasGuard.isLatest(reqId)) return;
        if (!res.ok || json.status !== "success" || !json.data) {
            const cardsEl = document.getElementById("atlasCardsGrid");
            if (cardsEl && !silent) cardsEl.innerHTML = `<div class="atlas-empty-box">暂未能获取共振图谱数据，请稍后重试。</div>`;
            return;
        }
        latestFetchedAt = Date.now();
        latestFetchedDate = store.selectedDate || null;
        store.atlasData = json.data;
        const sig = `${params.toString()}|${json.data.target_date || ""}|${json.data.updated_at || ""}|${json.data.summary?.total ?? 0}|${json.data.watchlist?.total ?? 0}`;
        if (!silent || sig !== lastAtlasSig) {
            lastAtlasSig = sig;
            renderAtlasPage(json.data);
        }
        if (staleRefreshTimer) {
            clearTimeout(staleRefreshTimer);
            staleRefreshTimer = null;
        }
        if (json.data.is_stale_refreshing && !store.selectedDate) {
            staleRefreshTimer = setTimeout(() => {
                staleRefreshTimer = null;
                if (store.activeTab === "atlas" && !store.selectedDate) {
                    loadAtlasPicks(false, { silent: true });
                }
            }, 6000);
        }
    } catch (err) {
        if (isAbortError(err)) return;
        if (!atlasGuard.isLatest(reqId)) return;
        console.warn("loadAtlasPicks failed:", err);
    }
}

function bindAtlasEvents() {
    const searchInput = document.getElementById("atlasSearchInput");
    const searchClearBtn = document.getElementById("atlasSearchClearBtn");
    const clearAtlasSearch = (focusInput = false) => {
        currentSearchQuery = "";
        if (searchInput) searchInput.value = "";
        if (searchClearBtn) searchClearBtn.style.display = "none";
        if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
        if (focusInput) searchInput?.focus();
    };
    searchInput?.addEventListener("input", (e) => {
        currentSearchQuery = String(e.target.value || "");
        if (searchClearBtn) searchClearBtn.style.display = currentSearchQuery.trim() ? "inline-flex" : "none";
        if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
    });
    searchInput?.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && currentSearchQuery) {
            e.preventDefault();
            clearAtlasSearch(false);
        }
    });
    searchClearBtn?.addEventListener("click", () => clearAtlasSearch(true));

    document.getElementById("atlasSearchResult")?.addEventListener("click", (e) => {
        const relaxBtn = e.target.closest("[data-atlas-relax-search]");
        if (relaxBtn) {
            currentMinFloat = 50;
            currentMinAmount = 5;
            currentPattern = "ALL";
            currentSectorFilter = "";
            onlyBuyable = false;
            document.querySelectorAll("#atlasPatternFilters .atlas-chip").forEach(b => {
                b.classList.toggle("active", (b.dataset.atlasPattern || "ALL") === "ALL");
            });
            document.querySelectorAll("#atlasFloatFilters .atlas-chip").forEach(b => {
                b.classList.toggle("active", Number(b.dataset.atlasFloat) === 50);
            });
            document.querySelectorAll("#atlasAmountFilters .atlas-chip").forEach(b => {
                b.classList.toggle("active", Number(b.dataset.atlasAmt) === 5);
            });
            const buyableCb = document.getElementById("atlasOnlyBuyable");
            if (buyableCb) buyableCb.checked = false;
            loadAtlasPicks(false);
            return;
        }
        const locateBtn = e.target.closest("[data-locate-code]");
        if (locateBtn?.dataset.locateCode) {
            const code = locateBtn.dataset.locateCode;
            const targetEl = document.querySelector(`.atlas-stock-card[data-code="${code}"]`)
                || document.querySelector(`tr[data-watch-code="${code}"]`);
            if (targetEl) {
                targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
                targetEl.classList.remove("atlas-locate-flash");
                void targetEl.offsetWidth;
                targetEl.classList.add("atlas-locate-flash");
                setTimeout(() => targetEl.classList.remove("atlas-locate-flash"), 1800);
            }
            return;
        }
        const peekBtn = e.target.closest("[data-peek-code]");
        if (peekBtn?.dataset.peekCode) {
            const c = peekBtn.dataset.peekCode;
            const ref = (latestPayload?.candidates || []).find(x => x.code === c)
                || (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
            return;
        }
        const jumpBtn = e.target.closest("[data-jump-code]");
        if (jumpBtn?.dataset.jumpCode) {
            const c = jumpBtn.dataset.jumpCode;
            const ref = (latestPayload?.candidates || []).find(x => x.code === c)
                || (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            navigateToStock(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
        }
    });

    document.querySelectorAll("#atlasPatternFilters .atlas-chip").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll("#atlasPatternFilters .atlas-chip").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentPattern = btn.dataset.atlasPattern || "ALL";
            loadAtlasPicks(false);
        });
    });
    document.querySelectorAll("#atlasFloatFilters .atlas-chip").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll("#atlasFloatFilters .atlas-chip").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentMinFloat = Number(btn.dataset.atlasFloat) || 0;
            loadAtlasPicks(false);
        });
    });
    document.querySelectorAll("#atlasAmountFilters .atlas-chip").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll("#atlasAmountFilters .atlas-chip").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentMinAmount = Number(btn.dataset.atlasAmt) || 0;
            loadAtlasPicks(false);
        });
    });
    document.getElementById("atlasOnlyBuyable")?.addEventListener("change", (e) => {
        onlyBuyable = Boolean(e.target.checked);
        if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
    });
    document.getElementById("atlasSectorClearBtn")?.addEventListener("click", () => {
        currentSectorFilter = "";
        if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
    });
    document.getElementById("atlasRefreshBtn")?.addEventListener("click", async () => {
        const btn = document.getElementById("atlasRefreshBtn");
        btn?.classList.add("is-loading");
        try {
            await loadAtlasPicks(true);
        } finally {
            btn?.classList.remove("is-loading");
        }
    });
    document.getElementById("atlasCardsGrid")?.addEventListener("click", async (e) => {
        const star = e.target.closest("[data-atlas-star]");
        if (star?.dataset.atlasStar) {
            const code = star.dataset.atlasStar;
            const item = (latestPayload?.candidates || []).find(x => x.code === code) || { code };
            await toggleWatchlistStock({
                code: item.code,
                name: item.name || item.code,
                group: "图谱低吸",
                dip_zone: item.dip_zone || null,
                defense_price: item.defense_price ?? null,
                pattern: item.primary_pattern || "",
                trigger_date: latestPayload?.target_date || "",
            });
            if (latestPayload) renderAtlasPage(latestPayload, { skipGraph: true });
            return;
        }
        const peek = e.target.closest("[data-peek-code]");
        if (peek?.dataset.peekCode) {
            const c = peek.dataset.peekCode;
            const ref = (latestPayload?.candidates || []).find(x => x.code === c)
                || (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
            return;
        }
        const jump = e.target.closest("[data-jump-code]");
        if (jump?.dataset.jumpCode) {
            const c = jump.dataset.jumpCode;
            const ref = (latestPayload?.candidates || []).find(x => x.code === c)
                || (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            navigateToStock(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
        }
    });
    document.getElementById("atlasWatchZoneTabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-watch-zone]");
        if (!btn) return;
        currentWatchZone = btn.dataset.watchZone || "ALL";
        if (latestPayload) renderWatchlist(latestPayload.watchlist, latestPayload.mode);
    });
    document.getElementById("atlasWatchlistBody")?.addEventListener("click", async (e) => {
        const star = e.target.closest("[data-awl-star]");
        if (star?.dataset.awlStar) {
            const code = star.dataset.awlStar;
            const item = (latestPayload?.watchlist?.items || []).find(x => x.code === code) || { code };
            await toggleWatchlistStock({
                code: item.code,
                name: item.name || item.code,
                group: "图谱低吸",
                dip_zone: item.dip_zone || null,
                defense_price: item.defense_price ?? null,
                pattern: item.primary_pattern || "",
                trigger_date: item.trigger_date || "",
            });
            if (latestPayload) renderWatchlist(latestPayload.watchlist, latestPayload.mode);
            return;
        }
        const peek = e.target.closest("[data-peek-code]");
        if (peek?.dataset.peekCode) {
            const c = peek.dataset.peekCode;
            const ref = (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
            return;
        }
        const jump = e.target.closest("[data-jump-code]");
        if (jump?.dataset.jumpCode) {
            const c = jump.dataset.jumpCode;
            const ref = (latestPayload?.watchlist?.items || []).find(x => x.code === c);
            navigateToStock(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
        }
    });
    document.getElementById("atlasBtToggleBtn")?.addEventListener("click", () => {
        btExpanded = !btExpanded;
        const body = document.getElementById("atlasBtDetailBody");
        const btn = document.getElementById("atlasBtToggleBtn");
        if (body) body.style.display = btExpanded ? "block" : "none";
        if (btn) btn.textContent = btExpanded ? "收起体检详情 ▴" : "展开体检详情 ▾";
    });
    document.getElementById("atlasBtRegimeTabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-bt-regime]");
        if (!btn) return;
        document.querySelectorAll("#atlasBtRegimeTabs .atlas-chip").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        currentBtRegime = btn.dataset.btRegime || "all";
        if (latestPayload?.backtest) renderBacktest(latestPayload.backtest);
    });
    onWatchlistChange(() => {
        if (latestPayload && store.activeTab === "atlas") {
            renderAtlasPage(latestPayload, { skipGraph: true });
        }
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = atlasTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindAtlasEvents();
    subscribeChannel("atlas", () => {
        if (store.activeTab !== "atlas" || store.selectedDate) return;
        if (staleRefreshTimer) {
            clearTimeout(staleRefreshTimer);
            staleRefreshTimer = null;
        }
        loadAtlasPicks(false, { silent: true });
    });
    registerWorkspace("atlas", () => loadAtlasPicks(false, { silent: true }), 90000, "atlas:poll");
    return mountedEl;
}

export function onEnter(opts = {}) {
    const curDate = store.selectedDate || null;
    if (latestPayload && latestFetchedDate === curDate && (opts.returningFromStock || (Date.now() - latestFetchedAt) < 30000)) {
        // 从个股页返回时优先保持原 DOM 与滚动位置，若数据已偏旧则仅在后台静默校验
        if (opts.returningFromStock && (Date.now() - latestFetchedAt) >= 45000) {
            setTimeout(() => {
                if (store.activeTab === "atlas" && (store.selectedDate || null) === curDate) {
                    loadAtlasPicks(false, { silent: true });
                }
            }, 350);
        }
        return;
    }
    loadAtlasPicks(false, { silent: Boolean(latestPayload && latestFetchedDate === curDate) });
}

export function onDateChange() {
    currentSectorFilter = "";
    latestFetchedAt = 0;
    lastAtlasSig = "";
    loadAtlasPicks(false);
}

export function onLeave() {
    atlasGuard.abort();
    if (staleRefreshTimer) {
        clearTimeout(staleRefreshTimer);
        staleRefreshTimer = null;
    }
}

