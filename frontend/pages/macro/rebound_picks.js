/**
 * 反抽主攻题材、三大角色精选标的池 & 10年点时间回测
 */
import { escapeHtml, rptPct, rptNum } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store, navigateToStock, openStockQuickView } from "../../core/store.js";
import { rememberStockList, resolveStockName } from "../../core/stock_meta.js";
import { renderRichThemeCard } from "../../core/theme_card.js";

const reboundGuard = createAbortableGuard();
let currentReboundPickRole = "all";
let lastReboundSig = "";
const expandedRichThemeKeys = new Set();

export function abortReboundPicksRequest() {
    reboundGuard.abort();
}

export async function loadReboundPicks(opts = {}) {
    const force = !!opts.force;
    const silent = !!opts.silent;
    const { token: reqId, signal } = reboundGuard.next();
    try {
        const res = await fetch(`/api/index/rebound-picks${force ? "?force=true" : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!reboundGuard.isLatest(reqId)) return;
        if (js.status !== "success" || !js.data) throw new Error(js.message || "主攻标的加载失败");
        store.reboundPicksData = js.data;
        const sig = `${js.data.generated_at || ""}|${js.data.phase_label || ""}|${js.data.role_counts?.all ?? ""}`;
        if (!silent || sig !== lastReboundSig) {
            lastReboundSig = sig;
            renderReboundPicks(store.reboundPicksData);
        }
    } catch (e) {
        if (isAbortError(e)) return;
        if (!reboundGuard.isLatest(reqId)) return;
        if (!store.reboundPicksData) {
            const el = document.getElementById("reboundThemesGrid");
            if (el) el.innerHTML = `<div class="report-error">${escapeHtml(e.message || String(e))}</div>`;
        }
    }
}

function _renderReboundBtScenario(sc) {
    if (!sc) return "";
    const rows = sc.strategies || [];
    const fmtStat = (v, win) => {
        if (v == null) return "<span class='muted'>样本不足</span>";
        const w = win != null ? ` <small>(正${Number(win).toFixed(0)}%)</small>` : "";
        return `${rptPct(v)}${w}`;
    };
    return `
        <article class="resonance-bt-card">
            <header class="resonance-bt-head">
                <div>
                    <h4>${escapeHtml(sc.title || "")}</h4>
                    <small>${escapeHtml(sc.desc || "")} · 触发 <b>${sc.trigger_days ?? 0}</b> 次</small>
                </div>
            </header>
            <div class="report-table-wrap">
                <table class="report-table">
                    <thead>
                        <tr><th>打法角色</th><th>样本</th><th>T+1 扣费均益</th><th>T+3 扣费均益</th><th>3日均冲高</th><th>T+3 超额Alpha</th><th>T+5 扣费均益</th></tr>
                    </thead>
                    <tbody>
                        ${rows.map(r => `
                            <tr class="${r.key === "trend_pullback" ? "is-best-strat" : ""}">
                                <td><strong>${escapeHtml(r.label || r.key || "")}</strong></td>
                                <td>${r.n ?? 0}</td>
                                <td>${r.status === "ok" ? fmtStat(r.t1_avg_pct, r.t1_win_pct) : "<span class='muted'>样本不足</span>"}</td>
                                <td>${r.status === "ok" ? fmtStat(r.t3_avg_pct, r.t3_win_pct) : "<span class='muted'>样本不足</span>"}</td>
                                <td>${r.status === "ok" && r.mfe3_avg_pct != null ? rptPct(r.mfe3_avg_pct) : "—"}</td>
                                <td>${r.key === "benchmark" ? "<span class='muted'>基准</span>" : (r.status === "ok" && r.t3_alpha_pct != null ? rptPct(r.t3_alpha_pct) : "—")}</td>
                                <td>${r.status === "ok" ? fmtStat(r.t5_avg_pct, r.t5_win_pct) : "<span class='muted'>样本不足</span>"}</td>
                            </tr>`).join("") || "<tr><td colspan=7>暂无回测结果</td></tr>"}
                    </tbody>
                </table>
            </div>
        </article>`;
}

export function renderReboundPicks(d) {
    if (!d) return;
    rememberStockList(d.top_picks?.all);
    (d.themes || []).forEach(th => {
        rememberStockList(th.role_cards);
        rememberStockList(th.more_cards);
        rememberStockList(th.candidates);
    });
    const styleEl = document.getElementById("reboundStyleBanner");
    const sg = d.style_guidance || {};
    const it = d.index_timing || {};
    if (styleEl) {
        if (sg.message || it.detail) {
            styleEl.style.display = "flex";
            styleEl.className = `rebound-style-banner tone-${escapeHtml(sg.tone || "neutral")}`;
            const timingHtml = it.detail ? `
                <div class="rb-timing-bar">
                    <span>📍 <b>指数盘中低点：</b>${escapeHtml(it.low_time || "—")}${it.low_pct != null ? ` (${rptPct(it.low_pct)})` : ""}</span>
                    <span>⚡ <b>共振拐头基准：</b>${escapeHtml(it.turn_time || "尚无连续拐头")}</span>
                    <span class="rb-timing-note">${escapeHtml(it.detail)}</span>
                </div>` : "";
            styleEl.innerHTML = `
                <div class="rb-style-tags">
                    <span class="rb-style-pill">大小盘：${escapeHtml(sg.small_vs_large || "—")}</span>
                    <span class="rb-style-pill">风格偏好：${escapeHtml(sg.growth_vs_def || "—")}</span>
                    <span class="rb-style-pill">阶段：${escapeHtml(d.phase_label || "—")}</span>
                </div>
                ${timingHtml}
                ${sg.message ? `<p class="rb-style-msg">${escapeHtml(sg.message)}</p>` : ""}`;
        } else {
            styleEl.style.display = "none";
            styleEl.innerHTML = "";
        }
    }

    const counts = d.role_counts || {};
    const roleMeta = d.role_meta || {};
    const roleBtnLabels = {
        all: "全部精选",
        first_mover: "🚀 先手共振首攻",
        trend_pullback: "🏛️ 强趋势低吸",
        capacity_leader: "🔥 容量趋势中军",
        oversold_bounce: "⚡ 超跌弹性反弹",
    };
    if (typeof document.querySelectorAll === "function") {
        document.querySelectorAll("#reboundRoleTabs [data-pick-role]").forEach(btn => {
            const rk = btn.dataset?.pickRole || "all";
            const cnt = counts[rk] != null ? counts[rk] : (((d.top_picks || {})[rk]) || []).length;
            const base = roleBtnLabels[rk] || rk;
            btn.textContent = cnt != null ? `${base} (${cnt})` : base;
            btn.classList?.toggle?.("active", rk === currentReboundPickRole);
        });
    }

    const themesEl = document.getElementById("reboundThemesGrid");
    const themes = d.themes || [];
    if (themesEl) {
        themesEl.innerHTML = themes.length
            ? themes.map((th, idx) => renderRichThemeCard(th, idx, { prefix: "rebound_th", expandedSet: expandedRichThemeKeys })).join("")
            : `<div class="focus-empty">暂无主攻题材数据</div>`;
    }

    const list = ((d.top_picks || {})[currentReboundPickRole]) || [];
    const titleEl = document.getElementById("reboundTopPicksTitle");
    if (titleEl) {
        const meta = roleMeta[currentReboundPickRole];
        const rName = roleBtnLabels[currentReboundPickRole] || currentReboundPickRole;
        titleEl.textContent = meta
            ? `📌 ${rName} · 共 ${list.length} 只（${meta.desc}）`
            : `📌 ${rName} · 共 ${list.length} 只（点击任意标的直查支撑压力与交易计划）`;
    }

    const topEl = document.getElementById("reboundTopPicks");
    if (topEl) {
        topEl.innerHTML = `
            <table class="report-table rebound-picks-table">
                <thead>
                    <tr>
                        <th>#</th>
                        <th>标的（点看计划）</th>
                        <th>主攻题材</th>
                        <th>归属角色</th>
                        <th>拉升 / 高点</th>
                        <th>vs 指数共振点</th>
                        <th>现价 / 涨跌</th>
                        <th>成交额</th>
                        <th>60日 / 5日趋势</th>
                        <th>偏离MA20 / 量比</th>
                        <th>买入姿态</th>
                        <th>入选逻辑</th>
                    </tr>
                </thead>
                <tbody>
                    ${list.map((c, idx) => `
                        <tr>
                            <td class="muted">${idx + 1}</td>
                            <td>
                                <div style="display:flex;align-items:center;gap:6px;">
                                    <button type="button" class="pick-stock-btn" data-jump-stock="${escapeHtml(c.code || "")}">
                                        <strong>${escapeHtml(c.name || "")}</strong>
                                        <small>${escapeHtml(c.code || "")} →</small>
                                    </button>
                                    <button type="button" class="mini-peek-btn" data-peek-stock="${escapeHtml(c.code || "")}" title="右侧滑出K线速览">👁</button>
                                </div>
                            </td>
                            <td>${escapeHtml(c.board_name || "—")}</td>
                            <td><span class="pick-role-badge role-${escapeHtml(c.role || "capacity_leader")}">${escapeHtml(c.role_label || "")}</span></td>
                            <td>${c.launch_time ? `<b>${escapeHtml(c.launch_time)}</b>${c.peak_time ? `<div class="cell-sub">峰 ${escapeHtml(c.peak_time)}</div>` : ""}` : "—"}</td>
                            <td><span class="sync-badge sync-${escapeHtml(c.sync_code || "none")}">${escapeHtml(c.sync_label || "—")}</span></td>
                            <td>${c.price != null ? `<b>${rptNum(c.price, 2)}</b>` : "—"}<div class="cell-sub">${c.pct != null ? rptPct(c.pct) : "—"}</div></td>
                            <td>${c.amount_yi != null ? rptNum(c.amount_yi, 1, "亿") : "—"}</td>
                            <td><div>60日 ${c.ret60_pct != null ? rptPct(c.ret60_pct, 1) : "—"}</div><div class="cell-sub">5日 ${c.ret5_pct != null ? rptPct(c.ret5_pct, 1) : "—"}</div></td>
                            <td><div>${c.dist_ma20_pct != null ? rptPct(c.dist_ma20_pct, 1) : "—"}</div><div class="cell-sub">量比 ${c.amt_ratio != null ? rptNum(c.amt_ratio, 2, "x") : "—"}</div></td>
                            <td><span class="pick-status-tag tone-${escapeHtml(c.buy_tone || "buyable")}">${escapeHtml(c.buy_status || "")}</span></td>
                            <td class="muted">${escapeHtml(c.reason || "")}</td>
                        </tr>`).join("") || "<tr><td colspan=12>当前角色暂无匹配标的，请切换上方角色标签查看</td></tr>"}
                </tbody>
            </table>`;
    }

    const btEl = document.getElementById("reboundPicksBacktest");
    if (btEl) {
        const bt = d.backtest || {};
        if (!bt.available) {
            btEl.innerHTML = `<div class="resonance-bt-note">${escapeHtml(bt.reason || "10 年历史面板暂不可用")}</div>`;
        } else {
            const sc = bt.scenarios || {};
            const cavs = (bt.caveats || []).map(x => `<li>${escapeHtml(x)}</li>`).join("");
            btEl.innerHTML = `
                <div class="rebound-bt-cards">
                    ${_renderReboundBtScenario(sc.left_ice)}
                    ${_renderReboundBtScenario(sc.right_turn)}
                </div>
                ${cavs ? `<ul class="rebound-bt-caveats">${cavs}</ul>` : ""}`;
        }
    }
}

export function bindReboundPicksEvents() {
    document.getElementById("reboundRoleTabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-pick-role]");
        if (!btn) return;
        currentReboundPickRole = btn.dataset.pickRole || "all";
        document.querySelectorAll("#reboundRoleTabs [data-pick-role]").forEach(b => b.classList.toggle("active", b === btn));
        if (store.reboundPicksData) renderReboundPicks(store.reboundPicksData);
        const topEl = document.getElementById("reboundTopPicks");
        if (topEl) topEl.scrollTop = 0;
    });

    document.getElementById("reboundPicksSection")?.addEventListener("click", (e) => {
        const moreBtn = e.target.closest("[data-toggle-more-theme]");
        if (moreBtn) {
            const k = moreBtn.dataset.toggleMoreTheme || "";
            if (k) {
                if (expandedRichThemeKeys.has(k)) expandedRichThemeKeys.delete(k);
                else expandedRichThemeKeys.add(k);
                if (store.reboundPicksData) renderReboundPicks(store.reboundPicksData);
            }
            return;
        }
        const findPick = (code) => {
            const list = store.reboundPicksData?.top_picks?.all || [];
            const hit = list.find(x => x.code === code);
            if (hit) return hit;
            for (const th of (store.reboundPicksData?.themes || [])) {
                const sub = [...(th.role_cards || []), ...(th.more_cards || []), ...(th.candidates || [])].find(x => x.code === code);
                if (sub) return { ...sub, board_name: th.name || "" };
            }
            return null;
        };
        const peekBtn = e.target.closest("[data-peek-stock]");
        if (peekBtn?.dataset.peekStock) {
            const c = peekBtn.dataset.peekStock;
            const ref = findPick(c);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c), industry: ref?.board_name || "" });
            return;
        }
        const stBtn = e.target.closest("[data-jump-stock]");
        if (!stBtn) return;
        const code = stBtn.dataset.jumpStock;
        if (code) {
            const ref = findPick(code);
            navigateToStock(code, { name: ref?.name || resolveStockName(code), industry: ref?.board_name || "" });
        }
    });
}

