/**
 * 六指数小周期共振低点博弈雷达与全局环境联动
 */
import { escapeHtml, rptPct, rptNum } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store, emit } from "../../core/store.js";

const resonanceGuard = createAbortableGuard();
let lastResonanceSig = "";

export function abortResonanceRequest() {
    resonanceGuard.abort();
}

export async function loadResonanceData(opts = {}) {
    const force = !!opts.force;
    const silent = !!opts.silent;
    const { token: reqId, signal } = resonanceGuard.next();
    const timeEl = document.getElementById("resonanceUpdateTime");
    if (!silent && timeEl) timeEl.textContent = "扫描六指数小周期…";
    try {
        const res = await fetch(`/api/index/resonance${force ? "?force=true" : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!resonanceGuard.isLatest(reqId)) return;
        if (js.status !== "success" || !js.data) throw new Error(js.message || "共振数据拉取失败");
        store.resonanceData = js.data;
        const sig = `${js.data.generated_at || ""}|${js.data.summary?.phase || ""}|${js.data.summary?.confirm_count ?? ""}`;
        if (!silent || sig !== lastResonanceSig) {
            lastResonanceSig = sig;
            renderResonancePanel(store.resonanceData);
        }
        emit("resonance:updated", store.resonanceData);
        if (timeEl) timeEl.textContent = `更新 ${store.resonanceData.generated_at || "—"} · 耗时 ${store.resonanceData.elapsed_sec ?? "—"}s`;
    } catch (e) {
        if (isAbortError(e)) return;
        if (!resonanceGuard.isLatest(reqId)) return;
        if (timeEl) timeEl.textContent = "拉取失败: " + (e.message || e);
        if (!store.resonanceData) {
            const hero = document.getElementById("resonanceHero");
            if (hero) hero.innerHTML = `<div class="report-error">${escapeHtml(e.message || String(e))}</div>`;
        }
    }
}

function _renderResonanceCell(cell) {
    if (!cell || cell.state === "nodata") {
        return `<td class="res-cell state-nodata"><span class="res-state-badge">数据不足</span></td>`;
    }
    const st = cell.state || "neutral";
    const meta = [];
    if (cell.oversold_score != null) meta.push(`超跌${Number(cell.oversold_score).toFixed(0)}`);
    if (cell.rsi14 != null) meta.push(`RSI ${Number(cell.rsi14).toFixed(0)}`);
    if (cell.blunt) meta.push(`<b>背离钝化</b>`);
    return `
        <td class="res-cell state-${escapeHtml(st)}" title="${escapeHtml(cell.desc || "")}">
            <div class="res-cell-top">
                <span class="res-state-badge">${escapeHtml(cell.label || "中性")}</span>
            </div>
            <div class="res-cell-meta">${meta.join(" · ") || "—"}</div>
        </td>`;
}

function _renderResonanceBacktestCard(title, bt) {
    if (!bt) {
        return `<div class="resonance-bt-card"><h4>${escapeHtml(title)}</h4><p class="report-empty">暂无回测数据</p></div>`;
    }
    const ok = bt.status === "ok";
    const horizons = bt.horizons || [];
    const spanTxt = bt.sample_from && bt.sample_to
        ? `${bt.sample_from.slice(0, 10)} ~ ${bt.sample_to.slice(0, 10)}` : "—";
    const events = bt.events || [];
    return `
        <article class="resonance-bt-card">
            <header class="resonance-bt-head">
                <div>
                    <h4>${escapeHtml(title)}</h4>
                    <small>区间 ${escapeHtml(spanTxt)} · 共触发 <b>${bt.n ?? 0}</b> 次</small>
                </div>
                <span class="res-bt-badge ${ok ? "ok" : "warn"}">${ok ? "样本充足" : "样本不足"}</span>
            </header>
            ${!ok ? `<p class="resonance-bt-note">${escapeHtml(bt.reason || "样本不足 (<5 次)，仅作规则参考，不展示统计均值。")}</p>` : `
                <div class="resonance-bt-path">
                    <span>3日内平均最大反弹：${rptPct(bt.max_rebound_avg_pct)}</span>
                    <span>3日内平均最大回撤：${rptPct(bt.max_drawdown_avg_pct)}</span>
                </div>
            `}
            <div class="report-table-wrap">
                <table class="report-table">
                    <thead><tr><th>窗口</th><th>样本数</th><th>信号均益</th><th>正收益占比</th><th>无条件基线均值</th><th>基线正占比</th></tr></thead>
                    <tbody>${horizons.map(h => `
                        <tr>
                            <td><b>T+${h.k}</b></td>
                            <td>${h.n ?? 0}</td>
                            <td>${h.avg_ret_pct != null ? rptPct(h.avg_ret_pct) : "<span class='muted'>样本不足</span>"}</td>
                            <td>${h.win_rate_pct != null ? `${Number(h.win_rate_pct).toFixed(1)}%` : "—"}</td>
                            <td>${h.baseline_avg_pct != null ? rptPct(h.baseline_avg_pct) : "—"}</td>
                            <td>${h.baseline_win_pct != null ? `${Number(h.baseline_win_pct).toFixed(1)}%` : "—"}</td>
                        </tr>`).join("") || "<tr><td colspan=6>暂无统计</td></tr>"}
                    </tbody>
                </table>
            </div>
            ${events.length ? `
                <div class="resonance-bt-events">
                    <span class="bt-ev-lbl">最近信号：</span>
                    ${events.map(ev => `<span class="res-ev-chip">${escapeHtml((ev.time || "").slice(5, 16))} (${ev.confirm_count ?? 0}指 · T+1 ${ev.t1_pct != null ? rptPct(ev.t1_pct) : "未到期"})</span>`).join("")}
                </div>` : ""}
            <p class="resonance-bt-rule">${escapeHtml(bt.rule || "")}</p>
        </article>`;
}

export function renderResonancePanel(d) {
    if (!d) return;
    const sum = d.summary || {};
    const cyc = d.cycle || {};
    const gate = d.sentiment_gate || {};
    const plan = d.plan || {};
    const phase = sum.phase || "none";
    const fake = sum.fake_bottom || {};

    const pill = document.getElementById("subTabResonanceBadge");
    if (pill) {
        const shortLabels = {
            confirm: `共振确认 ${sum.confirm_count ?? 0}/6`,
            extended: "已达目标·勿追",
            warning: `左侧预警 ${sum.warn_count ?? 0}/6`,
            veto: "情绪否决",
            none: "无共振",
        };
        pill.textContent = shortLabels[phase] || "无共振";
        pill.className = `subview-phase-pill phase-${phase}`;
    }

    const discEl = document.getElementById("resonanceDisclaimer");
    if (discEl && d.disclaimer) discEl.textContent = d.disclaimer;

    const alertEl = document.getElementById("resonanceAlertBar");
    if (alertEl) {
        const msgs = [];
        if (fake.flag && fake.message) msgs.push(`🚨 权重护盘伪低点预警：${fake.message}`);
        if (phase === "veto" && gate.reason) msgs.push(`🛑 情绪否决生效：${gate.reason}`);
        if (phase === "extended") msgs.push("⚠️ 当前反抽已越过 60 分钟 MA20 或短线超买，不再作为低吸买点，切勿追高！");
        if (Array.isArray(sum.reasons)) {
            sum.reasons.forEach(r => { if (r) msgs.push(`ℹ️ ${r}`); });
        }
        if (msgs.length) {
            alertEl.style.display = "flex";
            alertEl.className = `resonance-alert-bar ${fake.flag || phase === "veto" || phase === "extended" ? "is-danger" : "is-info"}`;
            alertEl.innerHTML = msgs.map(m => `<div>${escapeHtml(m)}</div>`).join("");
        } else {
            alertEl.style.display = "none";
            alertEl.innerHTML = "";
        }
    }

    const heroEl = document.getElementById("resonanceHero");
    if (heroEl) {
        const warnNames = (sum.warn_symbols || []).join("、") || "暂无";
        const confNames = (sum.confirm_symbols || []).join("、") || "暂无";
        heroEl.innerHTML = `
            <article class="resonance-hero-card phase-${escapeHtml(phase)}">
                <div class="res-hero-top">
                    <span class="res-hero-kicker">两阶段递进 · 多指数小周期共振判定</span>
                    <span class="res-phase-badge phase-${escapeHtml(phase)}">${escapeHtml(sum.phase_label || "无共振信号")}</span>
                </div>
                <p class="res-hero-desc">${escapeHtml(sum.phase_desc || "正在汇总六指数 15m/30m/60m 微观结构…")}</p>
                <div class="res-filters-row">
                    <div class="res-filter-chip ${(sum.warn_count ?? 0) >= 4 ? "ok" : ""}">
                        <small>1. 左侧超跌/背离</small>
                        <b>${sum.warn_count ?? 0} / 6 指数</b>
                    </div>
                    <div class="res-filter-chip ${(sum.confirm_count ?? 0) >= 3 ? "ok" : ""}">
                        <small>2. 右侧拐头确认</small>
                        <b>${sum.confirm_count ?? 0} / 6 指数</b>
                    </div>
                    <div class="res-filter-chip ${sum.small_cap_in ? "ok" : ""}">
                        <small>3. 中小盘参与</small>
                        <b>${sum.small_cap_in ? "✓ 已参与" : "未满足"}</b>
                    </div>
                    <div class="res-filter-chip ${gate.status === "veto" ? "bad" : (gate.status === "pass" ? "ok" : "")}">
                        <small>4. 跌停扩散闸门</small>
                        <b>${escapeHtml(gate.label || "待核对")}</b>
                    </div>
                </div>
                <div class="res-list-line">
                    <span><b>超跌区指数：</b>${escapeHtml(warnNames)}</span>
                    <span><b>已拐头指数：</b>${escapeHtml(confNames)}</span>
                </div>
                <div class="res-rule-tip"><b>📐 判定口径：</b>${escapeHtml(sum.rule || "")}</div>
            </article>

            <article class="resonance-plan-card mode-${escapeHtml(cyc.mode || "unknown")}">
                <div class="res-hero-top">
                    <span class="res-hero-kicker">大周期仓位隔离与反抽纪律</span>
                    <span class="res-cycle-pill">${escapeHtml(cyc.label || "大周期未知")}</span>
                </div>
                <div class="res-plan-headline">${escapeHtml(plan.headline || "按大周期许可执行")}</div>
                <ul class="res-plan-list">
                    <li><span>大周期背景：</span><b>${escapeHtml(cyc.detail || "—")}</b>${cyc.op_license ? `（${escapeHtml(cyc.op_license)}）` : ""}</li>
                    <li><span>建议仓位上限：</span><b class="highlight-pos">${escapeHtml(plan.position || "—")}</b></li>
                    <li><span>持仓时间上限：</span><b>${escapeHtml(plan.hold || "—")}</b></li>
                    <li><span>止盈与止损铁律：</span><b>${escapeHtml(plan.exit || "—")}</b></li>
                </ul>
                <div class="res-gate-note"><b>情绪门详情：</b>${escapeHtml(gate.reason || "—")}</div>
            </article>`;
    }

    const matrixEl = document.getElementById("resonanceMatrix");
    if (matrixEl) {
        const rows = d.indices || [];
        matrixEl.innerHTML = `
            <table class="report-table resonance-table">
                <thead>
                    <tr>
                        <th>指数（市场分层）</th>
                        <th>今日涨跌</th>
                        <th>15分钟（预警触发）</th>
                        <th>30分钟（结构确认）</th>
                        <th>60分钟（反抽背景）</th>
                        <th>共振止损参考</th>
                        <th>60m MA20 目标</th>
                        <th>参考赔率</th>
                    </tr>
                </thead>
                <tbody>
                    ${rows.map(item => {
                        const p = item.periods || {};
                        const lv = item.levels || {};
                        return `
                        <tr class="${item.is_small_cap ? "is-smallcap-row" : ""}">
                            <td>
                                <div class="res-idx-name">
                                    <strong>${escapeHtml(item.name || item.symbol || "")}</strong>
                                    <span class="res-layer-tag ${item.is_small_cap ? "small" : ""}">${escapeHtml(item.layer || "")}</span>
                                </div>
                            </td>
                            <td>${item.day_pct != null ? rptPct(item.day_pct) : "—"}</td>
                            ${_renderResonanceCell(p["15"])}
                            ${_renderResonanceCell(p["30"])}
                            ${_renderResonanceCell(p["60"])}
                            <td>${lv.stop != null ? rptNum(lv.stop, 2) : "—"}</td>
                            <td>${lv.target != null ? `${rptNum(lv.target, 2)}${lv.target_reached ? ' <small class="res-reached-tag">(已达)</small>' : ""}` : "—"}</td>
                            <td>${lv.rr != null ? `${Number(lv.rr).toFixed(2)}:1` : (lv.target_reached ? "<span class='muted'>已超目标</span>" : "—")}</td>
                        </tr>`;
                    }).join("") || "<tr><td colspan=8>暂无六指数数据</td></tr>"}
                </tbody>
            </table>`;
    }

    const btEl = document.getElementById("resonanceBacktest");
    if (btEl) {
        const bt = d.backtest || {};
        btEl.innerHTML = [
            _renderResonanceBacktestCard("60分钟级别共振回测（约 800 根历史）", bt["60"]),
            _renderResonanceBacktestCard("30分钟级别共振回测（约 800 根历史）", bt["30"]),
        ].join("");
    }

    renderMacroResonanceLink(d);
}

export function renderMacroResonanceLink(d) {
    const el = document.getElementById("macroResonanceLink");
    if (!el || !d) return;
    const sum = d.summary || {};
    const phase = sum.phase || "none";
    const plan = d.plan || {};
    const fake = sum.fake_bottom || {};

    if (!sum.phase_label && !plan.headline) {
        el.style.display = "none";
        el.innerHTML = "";
        return;
    }

    el.style.display = "flex";
    el.className = `resonance-inline-link phase-${escapeHtml(phase)}${fake.flag ? " has-fake" : ""}`;
    let text = `⚡ 小周期共振雷达：${sum.phase_label || "无共振信号"}`;
    if (phase === "confirm") {
        text = `⚡ 小周期共振触发：${sum.phase_label} · ${plan.title || ""}（${plan.position || ""}），独立于大周期防踏空`;
    } else if (phase === "extended") {
        text = `⚠️ 小周期反抽已达目标/超买：切勿高位追高，点击查看主攻方向低吸观察池 →`;
    } else if (phase === "warning") {
        text = `⚡ 小周期左侧预警（${sum.warn_count ?? 0}/6 指数超跌）：暂不接飞刀，切入共振矩阵盯盘拐头 →`;
    } else if (phase === "veto") {
        text = `🛑 小周期拐头已被跌停扩散情绪否决：跌停未收敛前暂缓反抽 →`;
    }
    if (fake.flag) text += "｜⚠️ 当前存在权重护盘伪低点";
    el.innerHTML = `
        <span class="res-inline-text">${escapeHtml(text)}</span>
        <button type="button" class="guide-jump-btn" data-open-resonance="1">查看六指数共振矩阵 →</button>
    `;
}

