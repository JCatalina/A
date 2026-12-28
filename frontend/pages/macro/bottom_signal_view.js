/**
 * 周期底部蛛丝马迹（政策底 -> 市场底前夜 T-1 -> 突发标志性点火 T+0）与阶梯建仓雷达视图
 */
import { escapeHtml, rptPct, rptNum } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store, emit, setSelectedDate } from "../../core/store.js";

const bottomGuard = createAbortableGuard();
let lastBottomSig = "";

export function abortBottomSignalRequest() {
    bottomGuard.abort();
}

const STAGE_ORDER = [
    { key: "POLICY_BOTTOM", step: "① 政策底锚定", pos: "10%~20%" },
    { key: "MARKET_BOTTOM_EVE", step: "② 市场底前夜 (T-1)", pos: "25%~40%" },
    { key: "IGNITION_CONFIRM", step: "③ 突发点火 (T+0)", pos: "50%~70%" },
];

export async function loadBottomSignalData(opts = {}) {
    const force = !!opts.force;
    const silent = !!opts.silent;
    const dateStr = opts.date !== undefined ? opts.date : store.selectedDate;
    const { token: reqId, signal } = bottomGuard.next();
    const timeEl = document.getElementById("bottomUpdateTime");
    if (!silent && timeEl) timeEl.textContent = "正在扫描周期底部与点火信号…";

    try {
        const qs = new URLSearchParams();
        if (force) qs.set("force", "true");
        if (dateStr) qs.set("date", dateStr);
        const query = qs.toString();
        const res = await fetch(`/api/index/bottom-signal${query ? `?${query}` : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!bottomGuard.isLatest(reqId)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (js.status !== "success" || !js.data) {
            throw new Error(js.message || "底部信号拉取失败");
        }
        store.bottomSignalData = js.data;
        const sig = `${js.data.asof_date || ""}|${js.data.generated_at || ""}|${js.data.stage || ""}|${js.data.left_hit_count ?? ""}`;
        if (!silent || sig !== lastBottomSig) {
            lastBottomSig = sig;
            renderBottomSignalPanel(js.data);
        }
        emit("bottom-signal:updated", js.data);
        if (timeEl) {
            timeEl.textContent = js.data.is_replay
                ? `历史回放 ${js.data.asof_date}`
                : `更新 ${js.data.generated_at || "—"}`;
        }
    } catch (e) {
        if (isAbortError(e)) return;
        if (!bottomGuard.isLatest(reqId)) return;
        if (timeEl) timeEl.textContent = "拉取失败: " + (e.message || e);
        const hero = document.getElementById("bottomHeroBox");
        if (hero && !store.bottomSignalData) {
            hero.innerHTML = `<div class="report-error">${escapeHtml(e.message || String(e))}</div>`;
        }
    }
}

export function renderMacroBottomLink(d) {
    const badge = document.getElementById("subTabBottomBadge");
    if (badge && d?.available) {
        badge.textContent = d.stage_short || "常态观察";
        badge.className = `subview-phase-pill bottom-tone-${d.stage_tone || "normal"}`;
    }

    const linkEl = document.getElementById("macroBottomSignalLink");
    if (!linkEl) return;
    if (!d || !d.available) {
        linkEl.style.display = "none";
        return;
    }

    const tone = d.stage_tone || "normal";
    const replayTag = d.is_replay ? `[回放 ${d.asof_date}] ` : "";
    const leftTxt = `前夜蛛丝马迹 ${d.left_hit_count ?? 0}/${d.left_avail_count ?? 6}`;
    const ignTxt = `右侧点火 ${d.ignition_hit_count ?? 0}/5`;
    linkEl.className = `resonance-inline-link bottom-inline-link bottom-tone-${escapeHtml(tone)}`;
    linkEl.style.display = "flex";
    linkEl.innerHTML = `
        <span class="res-inline-text">
            🧭 ${escapeHtml(replayTag)}周期底部雷达：<strong>${escapeHtml(d.stage_label || "")}</strong>
            （${escapeHtml(leftTxt)} · ${escapeHtml(ignTxt)} · 建议阶梯仓位 <b>${escapeHtml(d.target_pos || "--")}</b>）
        </span>
        <button type="button" class="res-inline-btn" data-open-bottom="1">进入底部与点火雷达 →</button>
    `;
}

function _renderChecklistItems(items = [], mode = "left") {
    if (!items.length) return `<p class="report-empty">暂无检测项</p>`;
    return items.map((item) => {
        const isNa = item.status === "na";
        const cls = item.hit ? "is-hit" : (isNa ? "is-na" : "is-miss");
        const icon = item.hit ? (mode === "ignition" ? "🔥" : "🕯️") : (isNa ? "⏸️" : "○");
        const statusTxt = item.hit ? "已点亮" : (isNa ? "回放不可用" : "未触发");
        return `
            <div class="bottom-clue-item ${cls}">
                <div class="bci-head">
                    <span class="bci-name">${icon} ${escapeHtml(item.name || "")}</span>
                    <span class="bci-pill ${cls}">${statusTxt}</span>
                </div>
                <div class="bci-val">${escapeHtml(item.value || "--")}</div>
                <div class="bci-rule">${escapeHtml(item.rule || "")}</div>
            </div>
        `;
    }).join("");
}

function _renderBtCard(bt) {
    if (!bt) {
        return `<div class="resonance-bt-card"><p class="report-empty">暂无回测数据</p></div>`;
    }
    const ok = bt.status === "ok";
    const horizons = bt.horizons || [];
    return `
        <article class="resonance-bt-card">
            <header class="resonance-bt-head">
                <div>
                    <h4>${escapeHtml(bt.label || "")}</h4>
                    <small>触发样本 <b>${bt.n ?? 0}</b> 次${bt.mdd20_median_pct != null ? ` · 20日最大回撤中位数 ${rptPct(bt.mdd20_median_pct)}` : ""}</small>
                </div>
                <span class="res-bt-badge ${ok ? "ok" : "warn"}">${ok ? "样本充足" : "样本不足"}</span>
            </header>
            ${!ok ? `<p class="resonance-bt-note">${escapeHtml(bt.reason || "样本不足 (<5次)，不展示统计均值。")}</p>` : `
                <div class="report-table-wrap">
                    <table class="report-table">
                        <thead><tr><th>窗口</th><th>信号中位收益</th><th>正收益占比</th><th>基线中位收益</th><th>基线正占比</th></tr></thead>
                        <tbody>
                            ${horizons.map((h) => `
                                <tr>
                                    <td><b>T+${h.k}</b></td>
                                    <td>${rptPct(h.median_ret_pct)}</td>
                                    <td>${h.pos_rate_pct != null ? `${Number(h.pos_rate_pct).toFixed(1)}%` : "—"}</td>
                                    <td>${h.baseline_median_pct != null ? rptPct(h.baseline_median_pct) : "—"}</td>
                                    <td>${h.baseline_pos_pct != null ? `${Number(h.baseline_pos_pct).toFixed(1)}%` : "—"}</td>
                                </tr>
                            `).join("")}
                        </tbody>
                    </table>
                </div>
            `}
        </article>
    `;
}

export function renderBottomSignalPanel(d) {
    if (!d) return;
    renderMacroBottomLink(d);

    const heroEl = document.getElementById("bottomHeroBox");
    if (!heroEl) return;
    if (!d.available) {
        heroEl.innerHTML = `<div class="report-error">${escapeHtml(d.message || "底部信号暂不可用")}</div>`;
        return;
    }

    const ctx = d.context || {};
    const anchor = d.policy_anchor;
    const tone = d.stage_tone || "normal";
    const stageIdx = STAGE_ORDER.findIndex((s) => s.key === d.stage);

    const trackHtml = STAGE_ORDER.map((s, idx) => {
        const isCurrent = s.key === d.stage;
        const isPassed = stageIdx >= 0 && idx < stageIdx;
        return `
            <div class="bottom-step-node ${isCurrent ? "is-current" : (isPassed ? "is-passed" : "")}">
                <span class="bsn-title">${escapeHtml(s.step)}</span>
                <strong class="bsn-pos">仓位 ${escapeHtml(s.pos)}</strong>
            </div>
        `;
    }).join(`<span class="bsn-arrow">→</span>`);

    heroEl.innerHTML = `
        <article class="bottom-hero-card bottom-tone-${escapeHtml(tone)}">
            <div class="bottom-hero-top">
                <div>
                    <span class="res-hero-kicker">周期寻底三段式雷达 · ${escapeHtml(d.asof_date || "--")} (上证 ${rptNum(d.close, 2)} / ${rptPct(d.change_pct)})</span>
                    <h3 class="bottom-stage-title">${escapeHtml(d.stage_label || "")}</h3>
                </div>
                <div class="bottom-pos-box">
                    <span class="bpb-lbl">建议阶梯目标仓位</span>
                    <strong class="bpb-val">${escapeHtml(d.target_pos || "--")}</strong>
                </div>
            </div>
            <div class="bottom-step-track">${trackHtml}</div>
            <p class="bottom-action-line"><strong>⚡ 行动口令：</strong>${escapeHtml(d.action || "")}</p>
            <p class="bottom-reason-line">${escapeHtml(d.stage_reason || "")}</p>
            <div class="bottom-ctx-pills">
                <span class="bcp-chip">60日回撤 <b>${rptPct(ctx.dd60_pct)}</b></span>
                <span class="bcp-chip">120日回撤 <b>${rptPct(ctx.dd120_pct)}</b></span>
                <span class="bcp-chip">250日分位 <b>${ctx.pos_250_pct ?? "--"}%</b></span>
                <span class="bcp-chip">波浪坐标 <b>${escapeHtml(ctx.wave_desc || "--")}</b></span>
                <span class="bcp-chip ${anchor ? "has-anchor" : ""}">政策底锚 <b>${anchor ? `${escapeHtml(anchor.date)} · ${escapeHtml(anchor.title)}` : "近45日暂未识别重磅政策锚"}</b></span>
            </div>
        </article>
    `;

    const leftEl = document.getElementById("bottomLeftCluesGrid");
    if (leftEl) {
        const leftCntEl = document.getElementById("bottomLeftCountBadge");
        if (leftCntEl) leftCntEl.textContent = `${d.left_hit_count ?? 0} / ${d.left_avail_count ?? 6} 命中`;
        leftEl.innerHTML = _renderChecklistItems(d.left_clues || [], "left");
    }

    const ignEl = document.getElementById("bottomIgnitionGrid");
    if (ignEl) {
        const ignCntEl = document.getElementById("bottomIgnitionCountBadge");
        if (ignCntEl) ignCntEl.textContent = `${d.ignition_hit_count ?? 0} / 5 命中`;
        ignEl.innerHTML = _renderChecklistItems(d.ignition_signals || [], "ignition");
    }

    const ladderEl = document.getElementById("bottomLadderTable");
    if (ladderEl) {
        const rows = d.ladder_plan || [];
        ladderEl.innerHTML = `
            <table class="report-table bottom-ladder-table">
                <thead>
                    <tr>
                        <th>周期阶段</th>
                        <th>核心触发标志</th>
                        <th>阶梯总仓位</th>
                        <th>首选配置载体</th>
                        <th>防守纪律</th>
                    </tr>
                </thead>
                <tbody>
                    ${rows.map((r) => `
                        <tr class="${r.active ? "is-active-ladder" : ""}">
                            <td><strong>${escapeHtml(r.step || "")}</strong>${r.active ? ' <span class="ladder-now-pill">当前</span>' : ""}</td>
                            <td>${escapeHtml(r.trigger || "")}</td>
                            <td><b>${escapeHtml(r.pos || "")}</b></td>
                            <td>${escapeHtml(r.targets || "")}</td>
                            <td>${escapeHtml(r.discipline || "")}</td>
                        </tr>
                    `).join("")}
                </tbody>
            </table>
        `;
    }

    const btEl = document.getElementById("bottomBacktestBox");
    if (btEl) {
        const bt = d.backtest || {};
        const events = bt.recent_events || [];
        btEl.innerHTML = `
            <div class="resonance-backtest-grid">
                ${_renderBtCard(bt.eve)}
                ${_renderBtCard(bt.ignition)}
            </div>
            ${events.length ? `
                <div class="bottom-events-bar">
                    <span class="bt-ev-lbl">🕰️ 历史触发日期（点击可全站穿越回放验证当日盘面）：</span>
                    <div class="bottom-events-chips">
                        ${events.map((ev) => `
                            <button type="button" class="bottom-ev-replay-btn type-${escapeHtml(ev.type || "eve")}" data-replay-date="${escapeHtml(ev.date || "")}">
                                <span>${escapeHtml(ev.type_label || "")}</span>
                                <b>${escapeHtml(ev.date || "")}</b>
                                <small>(${rptNum(ev.close, 0)}点 · T+5 ${rptPct(ev.r5)} / T+20 ${rptPct(ev.r20)})</small>
                            </button>
                        `).join("")}
                    </div>
                </div>
            ` : ""}
        `;
    }

    const discEl = document.getElementById("bottomDisclaimer");
    if (discEl && d.disclaimer) discEl.textContent = d.disclaimer;
}

export function bindBottomSignalEvents() {
    document.getElementById("bottomRefreshBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try {
            await loadBottomSignalData({ force: true });
        } finally {
            btn.classList.remove("is-loading");
        }
    });

    document.getElementById("bottomBacktestBox")?.addEventListener("click", (e) => {
        const btn = e.target.closest?.("[data-replay-date]");
        if (!btn) return;
        const targetDate = btn.dataset.replayDate;
        if (targetDate) {
            setSelectedDate(targetDate);
            if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
        }
    });
}

