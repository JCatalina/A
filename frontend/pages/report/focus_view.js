/**
 * 明日重点关注晨报工作区
 */
import { escapeHtml, rptPct } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store, navigateTo, navigateToStock, openStockQuickView } from "../../core/store.js";
import { rememberStockList, resolveStockName } from "../../core/stock_meta.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { toggleWatchlistStock, isInWatchlist, onWatchlistChange } from "../../core/watchlist.js";
import { focusTemplate } from "./focus_template.js";
import { loadPredictionJournal, bindJournalEvents } from "./journal_view.js";

const focusGuard = createAbortableGuard();
let focusReportData = null;
const focusCacheByKey = new Map();
let lastFocusSig = "";
let mountedEl = null;

export async function loadFocusReport(force = false, opts = {}) {
    const silent = !!(opts && opts.silent);
    const dateStr = opts && opts.date !== undefined ? opts.date : store.selectedDate;
    if (silent && dateStr) return;
    const cacheKey = dateStr || "latest";
    if (!force && focusCacheByKey.has(cacheKey)) {
        focusReportData = focusCacheByKey.get(cacheKey);
        const sig = `${cacheKey}|${focusReportData?.generated_at || ""}|${focusReportData?.base_date || ""}`;
        if (sig !== lastFocusSig) {
            lastFocusSig = sig;
            renderFocusReport(focusReportData);
        }
        const t = document.getElementById("focusUpdateTime");
        if (t && focusReportData) {
            t.textContent = focusReportData.is_replay
                ? `历史回放 · 基准 ${focusReportData.base_date || dateStr}`
                : `生成于 ${focusReportData.generated_at || "—"} · 耗时 ${focusReportData.elapsed_sec || "—"}s`;
        }
        return;
    }
    const { token, signal } = focusGuard.next();
    const t = document.getElementById("focusUpdateTime");
    if (t && !silent) t.textContent = dateStr ? `重构 ${dateStr} 盘后重点…` : "拉取晨报…";
    try {
        const qs = dateStr ? `?date=${encodeURIComponent(dateStr)}` : "";
        const res = await fetch(`/api/report/focus${qs}`, signal ? { signal } : {});
        const js = await res.json();
        if (!focusGuard.isLatest(token)) return;
        if (js.status !== "success") throw new Error(js.message || "加载失败");
        focusCacheByKey.set(cacheKey, js.data);
        const activeKey = store.selectedDate || "latest";
        if (activeKey !== cacheKey) return;
        focusReportData = js.data;
        const sig = `${cacheKey}|${focusReportData?.generated_at || ""}|${focusReportData?.base_date || ""}`;
        if (!silent || sig !== lastFocusSig) {
            lastFocusSig = sig;
            renderFocusReport(focusReportData);
        }
        if (t) {
            t.textContent = focusReportData.is_replay
                ? `历史回放 · 基准 ${focusReportData.base_date || dateStr}`
                : `生成于 ${focusReportData.generated_at || "—"} · 耗时 ${focusReportData.elapsed_sec || "—"}s`;
        }
    } catch (e) {
        if (isAbortError(e)) return;
        if (!focusGuard.isLatest(token)) return;
        if (!silent) {
            if (t) t.textContent = "加载失败: " + (e.message || e);
            const sec = document.getElementById("focusSections");
            if (sec) sec.innerHTML = `<div class="focus-empty report-error">${escapeHtml(e.message || String(e))}</div>`;
        }
    }
}

export function renderFocusReport(d) {
    if (!d) return;
    const title = document.getElementById("focusTitle");
    if (title) {
        const md = (d.focus_date || "").slice(5);
        title.textContent = d.is_replay
            ? `A股 ${d.base_date || ""} 盘后重点推演（回放）`
            : `A股${d.focus_word || "明日"}(${md} ${d.focus_weekday})重点关注`;
    }
    const meta = document.getElementById("focusMeta");
    if (meta) {
        meta.textContent = d.is_replay
            ? `历史回放模式 · 严格截至 ${d.base_date} 收盘重算（不回溯外围隔夜报价与后期新闻，杜绝前视泄露）`
            : `数据截至${d.base_date}收盘 · 自动化晨报（今日${d.today_weekday}，按${d.focus_word}前瞻）`;
    }

    const g = d.global || {};
    const a = d.a_share || {};
    const sectors = d.sectors || [];
    const root = document.getElementById("focusSections");
    if (!root) return;

    const roleClass = { "主线": "role-main", "防御": "role-def", "弹性": "role-elastic", "观察": "role-watch" };
    const globalFallback = d.is_replay
        ? "<li>历史回放模式下不回溯隔夜外围行情与次日盘前资讯（严格防前视泄露），聚焦下方当日 A 股盘面与板块龙头结构。</li>"
        : "<li>暂无外围报价</li>";

    root.innerHTML = `
      <section class="focus-block">
        <h2>一、全球定调 <span class="focus-tone tone-${g.tone?.label === "偏暖" ? "up" : g.tone?.label === "偏冷" ? "down" : "flat"}">${escapeHtml(d.is_replay ? "历史隔离" : (g.tone?.label || "—"))}</span></h2>
        <ul class="focus-lines">${(g.tone?.lines || []).map(l => `<li>${escapeHtml(l)}</li>`).join("") || globalFallback}</ul>
        ${(g.news || []).length ? `<div class="focus-news">${(g.news || []).map(n =>
        `<div class="focus-news-item"><span class="stance-${escapeHtml(n.stance || "neutral")}">${escapeHtml(n.stance_label || n.stance || "")}</span>
             <strong>${escapeHtml(n.take || n.title)}</strong>
             <small>${escapeHtml(n.source || "")} · ${escapeHtml(n.time || "")}</small></div>`).join("")}</div>` : ""}
      </section>

      <section class="focus-block">
        <h2>二、A股盘面（${escapeHtml(d.base_date || "")}）</h2>
        <div class="report-state-bar tone-${a.state?.tone || "flat"}" style="margin-bottom:12px">
          <span class="report-state-label">盘面</span><strong>${escapeHtml(a.state?.label || "—")}</strong>
        </div>
        <ul class="focus-lines">${(a.summary || []).map(l => `<li>${escapeHtml(l)}</li>`).join("")}</ul>
        ${(a.policy || []).length ? `<h3 class="focus-sub">政策暖风</h3><ul class="focus-lines">${(a.policy || []).map(p =>
            `<li>${escapeHtml(p.take || p.title)}</li>`).join("")}</ul>` : ""}
      </section>

      <section class="focus-block">
        <h2>三、核心板块与龙头</h2>
        <div class="focus-sectors">${sectors.map((s, i) => `
          <article class="focus-sector ${roleClass[s.role] || ""}">
            <header><span class="focus-idx">${i + 1}</span>
              <strong>${escapeHtml(s.name)}</strong>
              <span class="focus-role">${escapeHtml(s.role)}</span>
              <span class="focus-pcts">${rptPct(s.pct)} · 5日 ${rptPct(s.pct5)}</span>
            </header>
            <p class="focus-why">${escapeHtml(s.why || "")}</p>
            <div class="focus-leaders">${(s.leaders || []).map(l => `
              <div class="focus-leader">
                <span class="leader-name">${escapeHtml(l.name || l.code)}</span>
                ${rptPct(l.pct)}
                <span class="leader-macd">${escapeHtml(l.macd || "")}</span>
                <small>5日 ${rptPct(l.pct5)}</small>
              </div>`).join("") || "<div class='report-empty'>龙头暂缺</div>"}</div>
          </article>`).join("")}</div>
        ${(d.hot_themes || []).length ? `<h3 class="focus-sub">涨停题材脉冲</h3>
          <div class="focus-themes">${(d.hot_themes || []).map(t =>
                `<span class="theme-chip">${escapeHtml(t.name)} <b>${t.count}</b></span>`).join("")}</div>` : ""}
      </section>

      <section class="focus-block">
        <h2>四、明日盯盘要点</h2>
        <ul class="focus-watch">${(d.watch || []).map(w => `<li>${escapeHtml(w)}</li>`).join("")}</ul>
        <h3 class="focus-sub">风险提示</h3>
        <ul class="focus-risk">${(d.risk || []).map(w => `<li>${escapeHtml(w)}</li>`).join("")}</ul>
      </section>

      ${renderFocusAtlasSection(d.atlas_summary)}`;
}

function renderFocusAtlasSection(summary) {
    if (!summary || !summary.available) {
        return `
      <section class="focus-block focus-atlas-block" id="focusAtlasSection">
        <div class="focus-atlas-head">
          <h2>五、🧭 图谱主攻方向与分歧低吸监控摘要</h2>
          <button type="button" class="focus-atlas-goto" id="focusGotoAtlasBtn">打开完整图谱选股 →</button>
        </div>
        <p class="focus-atlas-empty">图谱引擎后台预热中，可点击右侧按钮进入「🧭 图谱选股」查看实时与历史监控池。</p>
      </section>`;
    }
    const sectors = summary.sectors || [];
    const wl = summary.watchlist_top || [];
    rememberStockList(wl);
    return `
      <section class="focus-block focus-atlas-block" id="focusAtlasSection">
        <div class="focus-atlas-head">
          <div>
            <h2>五、🧭 图谱主攻方向与分歧低吸监控摘要</h2>
            <span class="focus-atlas-sub">${escapeHtml(summary.stage_label || "")} · 监控池 ${summary.watchlist_total || 0} 只（已剔除破防守 ${summary.broken_count || 0} 只）</span>
          </div>
          <button type="button" class="focus-atlas-goto" id="focusGotoAtlasBtn">打开完整图谱选股 →</button>
        </div>
        ${sectors.length ? `<div class="focus-atlas-sectors">
          ${sectors.map(s => `<span class="theme-chip">🔥 ${escapeHtml(s.name)} <b>${s.pct != null ? `${s.pct >= 0 ? "+" : ""}${Number(s.pct).toFixed(2)}%` : "--"}</b></span>`).join("")}
        </div>` : ""}
        ${wl.length ? `<div class="focus-atlas-list">
          ${wl.map(w => {
              const saved = isInWatchlist(w.code);
              const dipStr = Array.isArray(w.dip_zone) && w.dip_zone.length === 2
                  ? `${Number(w.dip_zone[0]).toFixed(2)}~${Number(w.dip_zone[1]).toFixed(2)}`
                  : "--";
              return `
                <div class="focus-atlas-row">
                  <div class="far-left" data-fa-jump="${escapeHtml(w.code)}">
                    <strong>${escapeHtml(w.name || w.code)}</strong>
                    <span class="far-code">${escapeHtml(w.code)}</span>
                    <span class="far-pat">${escapeHtml(w.primary_label || w.primary_pattern || "")}</span>
                    <span class="far-zone">${escapeHtml(w.zone_label || "")}</span>
                  </div>
                  <div class="far-right">
                    <span class="far-px">${w.price != null ? Number(w.price).toFixed(2) : "--"} (${rptPct(w.pct)})</span>
                    <span class="far-lvl">低吸 ${escapeHtml(dipStr)} · 防守 ${w.defense_price != null ? Number(w.defense_price).toFixed(2) : "--"}</span>
                    <button type="button" class="mini-peek-btn" data-fa-peek="${escapeHtml(w.code)}" title="右侧滑出K线速览">👁 速览</button>
                    <button type="button" class="wl-star-btn ${saved ? "active" : ""}" data-fa-star="${escapeHtml(w.code)}">${saved ? "★ 已自选" : "⭐ 收藏"}</button>
                  </div>
                </div>`;
          }).join("")}
        </div>` : `<p class="focus-atlas-empty">当前暂无处于监控窗口的起爆标的。</p>`}
      </section>`;
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = focusTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    document.getElementById("focusRefreshBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try { await loadFocusReport(true); } finally { btn.classList.remove("is-loading"); }
    });
    document.getElementById("focusSections")?.addEventListener("click", async (e) => {
        if (e.target.closest?.("#focusGotoAtlasBtn")) {
            navigateTo("atlas");
            return;
        }
        const peekEl = e.target.closest?.("[data-fa-peek]");
        if (peekEl?.dataset.faPeek) {
            const c = peekEl.dataset.faPeek;
            const ref = (focusReportData?.atlas_summary?.watchlist_top || []).find(x => x.code === c);
            openStockQuickView(c, { name: ref?.name || resolveStockName(c) });
            return;
        }
        const jumpEl = e.target.closest?.("[data-fa-jump]");
        if (jumpEl) {
            const c = jumpEl.dataset.faJump;
            const ref = (focusReportData?.atlas_summary?.watchlist_top || []).find(x => x.code === c);
            navigateToStock(c, { name: ref?.name || resolveStockName(c) });
            return;
        }
        const starEl = e.target.closest?.("[data-fa-star]");
        if (starEl) {
            const code = starEl.dataset.faStar;
            const list = focusReportData?.atlas_summary?.watchlist_top || [];
            const item = list.find(x => x.code === code) || { code };
            await toggleWatchlistStock({
                code: item.code,
                name: item.name || item.code,
                group: "图谱低吸",
                dip_zone: item.dip_zone || null,
                defense_price: item.defense_price ?? null,
                pattern: item.primary_pattern || "",
                trigger_date: item.trigger_date || "",
            });
            if (focusReportData) renderFocusReport(focusReportData);
        }
    });
    onWatchlistChange(() => {
        if (focusReportData && store.activeTab === "focus") renderFocusReport(focusReportData);
    });
    bindJournalEvents();

    subscribeChannel(["focus", "journal"], (ev) => {
        if (store.activeTab !== "focus" || store.selectedDate) return;
        if (ev?.channel === "journal") loadPredictionJournal();
        else loadFocusReport(true, { silent: true });
    });

    registerWorkspace("focus", () => {
        loadFocusReport(true, { silent: true });
        loadPredictionJournal();
    }, 300000, "focus:poll");

    return mountedEl;
}

export function onEnter(opts = {}) {
    loadFocusReport(false, { date: opts?.date });
    loadPredictionJournal();
}

export function onDateChange(date) {
    loadFocusReport(false, { date });
}

export function onLeave() {
    focusGuard.abort();
}

