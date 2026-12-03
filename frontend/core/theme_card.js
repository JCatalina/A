/**
 * 富媒体主攻题材卡片渲染（供盘中情绪监控 & 六指数共振反抽选股共用）
 */
import { escapeHtml, rptPct, rptNum, rptTone, fmtSigned } from "./format.js";

export function renderRichThemeCard(th, idx, opts = {}) {
    const uid = `${opts.prefix || "th"}_${idx}`;
    const days5 = th.days_5 || [];
    const roleCards = th.role_cards || [];
    const moreCards = th.more_cards || [];
    const tags = th.tags || [];
    const tierLbl = th.tier_label || (th.attack_score != null ? `主攻 ${rptNum(th.attack_score, 0)}` : "");
    const d5Pct = th.pct_5d != null ? th.pct_5d : null;
    const isExpanded = !!opts.expandedSet?.has(String(th.code || th.name || idx));
    const themeKey = String(th.code || th.name || idx);

    const dayPillsHtml = days5.length ? `
        <div class="rc-5d-strip">
            ${days5.map(day => `
                <div class="rc-day-box${day.is_deep_drop ? " is-deep-drop" : ""}">
                    <div class="rc-day-top">${escapeHtml(day.md || "")} <b>${escapeHtml(day.env || "")}</b></div>
                    <div class="rc-day-pct">${rptPct(day.pct)}</div>
                    <div class="rc-day-ex">超${day.excess_pct != null ? `${day.excess_pct > 0 ? "+" : ""}${Number(day.excess_pct).toFixed(1)}%` : "—"}</div>
                </div>`).join("")}
        </div>` : "";

    const amtTxt = th.amount_yi != null ? `${Number(th.amount_yi).toFixed(0)}亿` : "—";
    const ratioParts = [];
    if (th.amt_ratio_prev != null) ratioParts.push(`环 ${Number(th.amt_ratio_prev).toFixed(2)}x`);
    if (th.amt_ratio_ma60 != null) ratioParts.push(`60d ${Number(th.amt_ratio_ma60).toFixed(2)}x`);
    const netD5Txt = th.net_d5_yi != null ? ` · 5日净${fmtSigned(th.net_d5_yi, 1, "亿")}` : "";

    const evidenceHtml = `
        <div class="rc-evidence-box">
            <div>
                <b>带盘凭证：</b>实涨 ${rptPct(th.pct)}（超额 ${th.excess_today_pct != null ? fmtSigned(th.excess_today_pct, 2, "%") : "—"} · 日内 ${th.intraday_pct != null ? fmtSigned(th.intraday_pct, 2, "%") : "—"}）
                · 成交 <b>${amtTxt}</b>${ratioParts.length ? `（${ratioParts.join(" / ")}）` : ""}
                · 主力净 <b class="rpt-pct ${rptTone(th.net_yi)}">${fmtSigned(th.net_yi, 1, "亿")}</b>${netD5Txt}
                · 早盘 <b>${th.early_zt_count ?? 0}</b>/总<b>${th.zt_count ?? 0}</b>板${th.first_seal_time ? `（首封 ${escapeHtml(th.first_seal_time)}）` : ""}
            </div>
            <div>
                <b>抗跌与承接：</b>${th.pre_drop_excess != null ? `跌前超额 ${fmtSigned(th.pre_drop_excess, 2, "%")} (${th.pre_drop_hits}/${th.pre_drop_total})` : ""}${th.deep_drop_day ? ` · 深跌 ${escapeHtml(th.deep_drop_day.md)} 超额 ${fmtSigned(th.deep_drop_day.excess_pct, 2, "%")}` : ""}${th.rounds_6 ? ` · 近${th.rounds_6}轮胜 ${th.outperform_6}轮` : ""}${th.excess_20d_pct != null ? ` · 20日超额 ${fmtSigned(th.excess_20d_pct, 2, "%")}` : ""}${th.market_share_pct != null ? ` · 占全A成交 <b>${th.market_share_pct}%</b>` : ""}${th.zt_share_pct != null ? ` · 占涨停 ${th.zt_share_pct}%` : ""}
            </div>
            ${(th.filtered_noise_count || 0) > 0 ? `<div class="rc-filter-note">🛡️ 已自动屏蔽 <b>${th.filtered_noise_count}</b> 只小微盘(&lt;35亿)或低成交(&lt;3亿)杂毛跟风股</div>` : ""}
        </div>`;

    const renderStockMini = (st) => `
        <div class="rc-stock-mini tone-${escapeHtml(st.tone || "seal")}" data-jump-stock="${escapeHtml(st.code || "")}">
            <div class="rc-st-top">
                <span class="rc-st-badge tone-${escapeHtml(st.tone || "seal")}">${escapeHtml(st.badge || "")}</span>
                <strong class="rc-st-name">${escapeHtml(st.name || "")}</strong>
                <span class="rc-st-pct">${rptPct(st.pct)}</span>
                <button type="button" class="mini-peek-btn" data-peek-stock="${escapeHtml(st.code || "")}" title="右侧滑出K线速览">👁</button>
            </div>
            <div class="rc-st-meta">${escapeHtml(st.meta || "")}</div>
        </div>`;

    let stocksHtml = "";
    if (roleCards.length) {
        stocksHtml = `
            <div class="rc-stocks-grid">${roleCards.map(renderStockMini).join("")}</div>
            ${moreCards.length ? `
                <div class="rc-more-wrap">
                    <button type="button" class="rc-more-toggle" data-toggle-more-theme="${escapeHtml(themeKey)}" aria-expanded="${isExpanded ? "true" : "false"}">
                        ${isExpanded ? "收起更多核心股 ▴" : `展开更多核心股 (+${moreCards.length}只 · 另含 ${th.more_zt_count ?? 0}只封板 / ${th.more_midcap_count ?? 0}只中军) ▾`}
                    </button>
                    <div class="rc-stocks-grid rc-more-grid" style="display:${isExpanded ? "grid" : "none"};">
                        ${moreCards.map(renderStockMini).join("")}
                    </div>
                </div>` : ""}`;
    } else if ((th.candidates || []).length) {
        stocksHtml = `
            <div class="rb-theme-cands">
                ${th.candidates.map(c => `
                    <div class="rb-cand-row">
                        <button type="button" class="pick-stock-btn" data-jump-stock="${escapeHtml(c.code || "")}">
                            <b>${escapeHtml(c.name || "")}</b> <small>${escapeHtml(c.code || "")}</small>
                        </button>
                        <button type="button" class="mini-peek-btn" data-peek-stock="${escapeHtml(c.code || "")}" title="右侧滑出K线速览">👁 速览</button>
                        <span class="pick-role-badge role-${escapeHtml(c.role || "capacity_leader")}">${escapeHtml(c.role_label || "")}</span>
                        ${c.launch_time ? `<span class="rb-cand-launch" title="${escapeHtml(c.sync_label || "")}">⏱ ${escapeHtml(c.launch_time)}</span>` : ""}
                        <span class="rb-cand-pct">${c.pct != null ? rptPct(c.pct) : "—"}</span>
                        <span class="rb-cand-amt">${c.amount_yi != null ? rptNum(c.amount_yi, 1, "亿") : "—"}</span>
                        <span class="pick-status-tag tone-${escapeHtml(c.buy_tone || "buyable")}">${escapeHtml(c.buy_status || "")}</span>
                    </div>`).join("")}
            </div>`;
    } else {
        stocksHtml = `<div class="muted" style="padding:8px 0;font-size:12px;">暂无符合大资金门槛的核心股</div>`;
    }

    return `
        <article class="rich-theme-card" id="${escapeHtml(uid)}">
            <header class="rc-head">
                <div class="rc-title-line">
                    <span class="focus-idx">${idx + 1}</span>
                    <strong class="rc-name">${escapeHtml(th.name || "")}</strong>
                    <span class="intraday-tag kind-${th.kind === "行业" ? "ind" : "con"}">${escapeHtml(th.kind || "概念")}</span>
                    ${d5Pct != null ? `<span class="rc-5d-head">5日 ${rptPct(d5Pct)}</span>` : `<span class="rc-5d-head">今日 ${rptPct(th.pct)}</span>`}
                    <span class="intraday-cont-tag">${escapeHtml(th.continuity_tag || "活跃")}</span>
                </div>
                <div class="rc-badges-row">
                    ${tierLbl ? `<span class="rc-tier-pill">${escapeHtml(tierLbl)}</span>` : ""}
                    ${tags.map(t => `<span class="rc-tag-pill">${escapeHtml(t)}</span>`).join("")}
                </div>
            </header>
            ${dayPillsHtml}
            ${evidenceHtml}
            ${stocksHtml}
        </article>`;
}

