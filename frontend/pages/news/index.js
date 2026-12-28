/**
 * 金融消息面聚合与规则/大模型通俗解读工作区
 */
import { escapeHtml } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store, navigateToMacroIndex } from "../../core/store.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { newsTemplate } from "./template.js";

const NEWS_PAGE_SIZE = 80;
const newsFeedGuard = createAbortableGuard();
const newsDigestGuard = createAbortableGuard();
let currentNewsRegion = "all";
let currentNewsSource = "";
let currentNewsQuery = "";
let currentNewsMinImp = 30;
let currentNewsSort = "time";
let currentNewsSector = "";
export const newsExpandedIds = new Set();
let newsLoadedOnce = false;
let currentNewsItems = [];
let currentNewsTotal = 0;
let lastNewsSig = "";
let newsLoadingMore = false;
let mountedEl = null;

const NEWS_DIR_META = {
    up: { arrow: "▲", label: "偏多" },
    down: { arrow: "▼", label: "偏空" },
    mixed: { arrow: "◆", label: "分化" },
    neutral: { arrow: "●", label: "中性" },
};

function newsImpClass(score) {
    const s = Number(score) || 0;
    return s >= 75 ? "major" : s >= 55 ? "high" : s >= 30 ? "mid" : "low";
}

function newsRelTime(ts, fallback) {
    const t = Number(ts);
    if (!t) return fallback || "";
    const diff = Math.max(0, Date.now() / 1000 - t);
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return fallback || `${Math.floor(diff / 86400)} 天前`;
}

export async function loadNewsFeed(append = false, opts = {}) {
    const silent = !!opts.silent;
    const listEl = document.getElementById("newsFeedList");
    const timeEl = document.getElementById("newsUpdateTime");
    const countEl = document.getElementById("newsCountText");
    const aiBadge = document.getElementById("newsAiModeBadge");
    const moreWrap = document.getElementById("newsLoadMoreWrap");
    const moreBtn = document.getElementById("newsLoadMoreBtn");
    if (!listEl) return;
    if (append && newsLoadingMore) return;

    const { token: reqId, signal } = newsFeedGuard.next();
    const offset = append ? currentNewsItems.length : 0;
    if (append) {
        newsLoadingMore = true;
        if (moreBtn) {
            moreBtn.disabled = true;
            moreBtn.textContent = "加载中…";
        }
    } else if (!newsLoadedOnce && !silent) {
        listEl.innerHTML = `<div class="news-empty">正在拉取权威财经快讯并生成通俗解读…</div>`;
        if (moreWrap) moreWrap.hidden = true;
    }

    const params = new URLSearchParams({
        region: currentNewsRegion || "all",
        limit: String(NEWS_PAGE_SIZE),
        offset: String(offset),
        min_importance: String(currentNewsMinImp || 0),
        sort: currentNewsSort || "time",
    });
    if (currentNewsSource) params.set("source", currentNewsSource);
    if (currentNewsQuery) params.set("q", currentNewsQuery);
    if (currentNewsSector) params.set("sector", currentNewsSector);

    if (!append) loadNewsDigest();
    try {
        const res = await fetch(`/api/news/feed?${params.toString()}`, signal ? { signal } : {});
        const json = await res.json();
        if (!newsFeedGuard.isLatest(reqId)) return;
        if (!res.ok || json.status === "error") {
            if (!append && !silent) listEl.innerHTML = `<div class="news-empty">消息面暂时不可用，请稍后刷新。</div>`;
            return;
        }
        newsLoadedOnce = true;
        const pageItems = json.data || [];
        const sig = `${params.toString()}|${json.updated_at || ""}|${json.total || 0}|${pageItems[0]?.id || ""}`;
        if (!append && silent && sig === lastNewsSig) {
            if (timeEl) timeEl.textContent = json.updated_at ? `更新于 ${json.updated_at}` : "首次同步中…";
            return;
        }
        if (!append) lastNewsSig = sig;
        if (append) {
            const seen = new Set(currentNewsItems.map(x => x.id));
            for (const it of pageItems) {
                if (!seen.has(it.id)) {
                    seen.add(it.id);
                    currentNewsItems.push(it);
                }
            }
        } else {
            currentNewsItems = pageItems;
        }
        currentNewsTotal = Number(json.total) || currentNewsItems.length;
        const remaining = Math.max(0, currentNewsTotal - currentNewsItems.length);
        const hasMore = Boolean(json.has_more) && remaining > 0;
        if (moreWrap) moreWrap.hidden = !hasMore;
        if (moreBtn) {
            moreBtn.disabled = false;
            if (hasMore) moreBtn.textContent = `加载更多（剩余 ${remaining} 条）`;
        }

        if (timeEl) timeEl.textContent = json.updated_at ? `更新于 ${json.updated_at}` : "首次同步中…";
        if (countEl) {
            const failed = Object.values(json.sources || {}).filter(s => s && s.ok === false).map(s => s.label);
            countEl.innerHTML = (currentNewsSector
                ? `<button type="button" class="news-sector-clear" title="清除板块筛选">板块：${escapeHtml(currentNewsSector)} ✕</button>` : "")
                + `符合筛选 ${currentNewsTotal} 条 · 已展示 ${currentNewsItems.length} 条`
                + (failed.length ? ` · 暂不可用: ${escapeHtml(failed.join("、"))}` : "");
        }
        if (aiBadge) {
            aiBadge.textContent = json.ai_mode === "llm+rule"
                ? `解读引擎: 规则引擎 + 大模型精读${json.ai_model ? ` (${json.ai_model})` : ""}`
                : "解读引擎: 宏观传导规则引擎";
            aiBadge.title = `规则版本 ${json.rules_version || "-"}；重要度≥50 的消息在配置大模型后会追加精读`;
        }
        renderNewsFeed(currentNewsItems);
    } catch (err) {
        if (isAbortError(err)) return;
        if (!newsFeedGuard.isLatest(reqId)) return;
        console.warn("loadNewsFeed failed", err);
        if (!append && !silent) listEl.innerHTML = `<div class="news-empty">网络异常，无法加载消息面。</div>`;
    } finally {
        if (append) {
            newsLoadingMore = false;
            if (moreBtn) moreBtn.disabled = false;
        }
    }
}

export async function loadNewsDigest() {
    const el = document.getElementById("newsDigest");
    if (!el) return;
    const { token, signal } = newsDigestGuard.next();
    try {
        const res = await fetch(`/api/news/digest?hours=12&region=${encodeURIComponent(currentNewsRegion || "all")}`, signal ? { signal } : {});
        const json = await res.json();
        if (!newsDigestGuard.isLatest(token)) return;
        if (!res.ok || json.status !== "success") return;
        el.innerHTML = renderNewsDigest(json);
    } catch (err) {
        if (isAbortError(err)) return;
        console.warn("loadNewsDigest failed", err);
    }
}

export function renderNewsDigest(dg) {
    if (!dg || !dg.count) {
        return `<div class="news-digest-empty">近 ${dg?.hours || 12} 小时暂无一般以上重要度的消息。</div>`;
    }
    const moodCls = { "偏暖": "warm", "偏冷": "cold", "分化": "mixed" }[dg.mood_label] || "calm";
    const sc = dg.stance_count || {};
    const heatChips = (list, side) => (list || []).map(h => `
        <button type="button" class="news-heat-chip ${side}${currentNewsSector === h.name ? " active" : ""}" data-news-sector="${escapeHtml(h.name)}"
            title="点击只看涉及「${escapeHtml(h.name)}」的消息&#10;${escapeHtml((h.news || []).map(n => n.title).join("\n"))}">
            ${escapeHtml(h.name)}<b>${side === "bull" ? h.bull : h.bear}</b>
        </button>`).join("") || `<span class="news-heat-none">暂无集中方向</span>`;
    const tops = (dg.top_events || []).map(t => `
        <li data-news-jump="${escapeHtml(t.id)}">
            <span class="news-imp-dot ${newsImpClass(t.importance)}">${Number(t.importance) || 0}</span>
            <span class="news-top-text"><strong>${escapeHtml(t.headline_take || t.title || "")}</strong>
            <small>${escapeHtml(t.source || "")} · ${escapeHtml(newsRelTime(t.published_ts, t.published_at))}</small></span>
        </li>`).join("");
    return `
    <div class="news-digest-mood ${moodCls}">
        <span class="news-digest-eyebrow">近 ${dg.hours} 小时消息面</span>
        <strong>${escapeHtml(dg.mood_label || "平静")}</strong>
        <span class="news-digest-count">偏利好 ${sc.positive || 0} · 偏利空 ${sc.negative || 0} · 中性 ${sc.neutral || 0}</span>
    </div>
    <div class="news-digest-heat">
        <div><span class="news-digest-label bull">利好集中</span><div class="news-heat-list">${heatChips(dg.bullish_heat, "bull")}</div></div>
        <div><span class="news-digest-label bear">利空集中</span><div class="news-heat-list">${heatChips(dg.bearish_heat, "bear")}</div></div>
    </div>
    <div class="news-digest-top">
        <span class="news-digest-label">重点事件</span>
        <ol>${tops}</ol>
    </div>
    <p class="news-digest-note">${escapeHtml(dg.note || "按重要度加权统计，反映消息面冷暖，不是涨跌预测。")}</p>`;
}

export function renderNewsFeed(items) {
    const listEl = document.getElementById("newsFeedList");
    if (!listEl) return;
    if (!items.length) {
        listEl.innerHTML = `<div class="news-empty">当前筛选下暂无新闻，试试放宽重要度、切换「中国/外国」或清空关键词。</div>`;
        return;
    }
    listEl.innerHTML = items.map(renderNewsCard).join("");
}

export function renderNewsCard(item) {
    const ai = item.interpretation || {};
    const stance = ai.stance || "neutral";
    const stanceLabel = ai.stance_label || "中性观察";
    const impKnown = item.importance != null || ai.importance != null;
    const imp = Number(item.importance ?? ai.importance) || 0;
    const impLabel = ai.importance_label || (imp >= 75 ? "重大" : imp >= 55 ? "重要" : imp >= 30 ? "一般" : "参考");
    const regions = (item.regions && item.regions.length ? item.regions : [item.region || "cn"])
        .map(r => `<span class="news-region-tag">${r === "foreign" ? "外国" : "中国"}</span>`).join("");
    const shownTitle = item.title_zh || item.title || "";
    const safeUrl = item.url && /^https?:\/\//i.test(String(item.url)) ? String(item.url) : null;
    const titleHtml = safeUrl
        ? `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(shownTitle)}</a>`
        : escapeHtml(shownTitle);
    const also = (item.also_reported_by || []).filter(Boolean);
    const timeText = newsRelTime(item.published_ts, item.published_at);
    const top = `
            <div class="news-card-top">
                ${impKnown ? `<span class="news-imp-badge ${newsImpClass(imp)}" title="重要度 ${imp}/100">${escapeHtml(impLabel)} ${imp}</span>` : ""}
                ${ai.category_label ? `<span class="news-cat-tag">${escapeHtml(ai.category_label)}</span>` : ""}
                ${regions}
                <span class="news-source-tag">${escapeHtml(item.source || "")}</span>
                ${also.length ? `<span class="news-also" title="${escapeHtml(also.join("、"))} 也报道了">+${also.length} 家同报</span>` : ""}
                <span class="news-time" title="${escapeHtml(item.published_at || "")}">${escapeHtml(timeText)}</span>
            </div>`;

    if ((impKnown && imp < 30) || ai.relevant === false) {
        return `
    <article class="news-card compact" data-news-id="${escapeHtml(item.id || "")}">
        <div class="news-card-main">
            ${top}
            <h3 class="news-title">${titleHtml}</h3>
            ${ai.headline_take ? `<p class="news-compact-take"><span class="news-stance ${escapeHtml(stance)}">${escapeHtml(stanceLabel)}</span>${escapeHtml(ai.headline_take)}</p>` : ""}
        </div>
    </article>`;
    }

    const sectorItems = (list, side) => (list || []).map(s => `
        <li><strong>${side === "bull" ? "利好" : "利空"} · ${escapeHtml(s.name || "")}</strong>${escapeHtml(s.reason || "")}</li>
    `).join("") || `<li class="none"><strong>${side === "bull" ? "利好" : "利空"} · 暂无明确板块</strong>消息尚未指向具体${side === "bull" ? "受益" : "受损"}方向</li>`;
    const chain = (ai.transmission_chain || []).map(step => `<li>${escapeHtml(step)}</li>`).join("")
        || `<li>新闻出现 → 市场先交易情绪 → 再等待数据验证</li>`;
    const markets = (ai.markets || []).map(m => {
        const meta = NEWS_DIR_META[m.direction] || NEWS_DIR_META.neutral;
        return `<span class="news-mkt ${escapeHtml(m.direction || "neutral")}" title="${escapeHtml(m.text || "")}">
            <em>${escapeHtml(m.market || "")}</em>${meta.arrow} ${meta.label}<small>${escapeHtml(m.text || "")}</small></span>`;
    }).join("");
    const watch = (ai.watch || []).map(w => `<li>${escapeHtml(w)}</li>`).join("");
    const gloss = (ai.glossary || []).filter(g => g && g.term).map(g =>
        `<dt>${escapeHtml(g.term)}</dt><dd>${escapeHtml(g.explain || "")}</dd>`).join("");
    const related = (ai.related_indices || []).map(r =>
        `<button type="button" class="news-index-link" data-index-symbol="${escapeHtml(r.symbol)}" data-index-market="${escapeHtml(r.market)}">
            <i class="fa-solid fa-chart-line"></i> 看${escapeHtml(r.name || r.symbol)}研判</button>`).join("");
    const conf = Math.round((Number(ai.confidence) || 0) * 100);
    const evidence = (ai.evidence || []).slice(0, 3).map(e => escapeHtml(e)).join(" ｜ ");
    const showOriginal = item.title_zh && item.title && item.title_zh !== item.title;
    const summary = item.summary && item.summary !== item.title ? item.summary : "";

    const expanded = newsExpandedIds.has(item.id);
    return `
    <article class="news-card${impKnown ? ` imp-${newsImpClass(imp)}` : ""}${expanded ? " expanded" : " collapsed"}" data-news-id="${escapeHtml(item.id || "")}">
        <div class="news-card-main">
            ${top}
            <h3 class="news-title">${titleHtml}</h3>
            ${showOriginal ? `<p class="news-original">原文：${escapeHtml(item.title)}</p>` : ""}
            ${summary ? `<p class="news-summary">${escapeHtml(summary)}</p>` : ""}
            <div class="news-collapsed-bar">
                <span class="news-stance ${escapeHtml(stance)}">${escapeHtml(stanceLabel)}</span>
                ${ai.headline_take ? `<span class="news-collapsed-take">${escapeHtml(ai.headline_take)}</span>` : ""}
                <button type="button" class="news-expand-btn" aria-expanded="false">展开解读 <i class="fa-solid fa-chevron-down"></i></button>
            </div>
            ${ai.why_it_matters ? `<div class="news-why">${escapeHtml(ai.why_it_matters)}</div>` : ""}
            ${related ? `<div class="news-index-links">${related}</div>` : ""}
        </div>
        <div class="news-card-ai">
            <div class="news-ai-head">
                <span class="news-ai-label"><i class="fa-solid fa-lightbulb"></i> ${ai.engine === "llm+rule" ? "AI 精读" : "AI 通俗解读"}</span>
                <span class="news-ai-head-right">
                    <span class="news-stance ${escapeHtml(stance)}">${escapeHtml(stanceLabel)}</span>
                    <button type="button" class="news-expand-btn" aria-expanded="true">收起 <i class="fa-solid fa-chevron-up"></i></button>
                </span>
            </div>
            ${ai.headline_take ? `<p class="news-take">${escapeHtml(ai.headline_take)}</p>` : ""}
            ${markets ? `<div class="news-markets">${markets}</div>` : ""}
            <div class="news-ai-block">
                <h4>大白话</h4>
                <p>${escapeHtml(ai.plain_summary || "暂无解读")}</p>
            </div>
            ${ai.market_impact ? `<div class="news-ai-block"><h4>对金融市场的影响</h4><p>${escapeHtml(ai.market_impact)}</p></div>` : ""}
            <div class="news-sector-row">
                <div>
                    <h4 class="news-sector-title bullish">利好板块</h4>
                    <ul class="news-sector-list bullish">${sectorItems(ai.bullish_sectors, "bull")}</ul>
                </div>
                <div>
                    <h4 class="news-sector-title bearish">利空板块</h4>
                    <ul class="news-sector-list bearish">${sectorItems(ai.bearish_sectors, "bear")}</ul>
                </div>
            </div>
            <div class="news-ai-block">
                <h4>传导链 · 为什么会这样</h4>
                <ol class="news-chain">${chain}</ol>
            </div>
            ${watch ? `<div class="news-ai-block"><h4>接下来盯什么</h4><ul class="news-watch">${watch}</ul></div>` : ""}
            ${gloss ? `<details class="news-gloss"><summary>名词小课堂</summary><dl>${gloss}</dl></details>` : ""}
            <div class="news-ai-foot">
                ${evidence ? `<span title="规则命中的依据">识别依据：${evidence}</span>` : ""}
                ${conf ? `<span>置信度 ${conf}%</span>` : ""}
                ${ai.caveat ? `<span class="news-caveat">${escapeHtml(ai.caveat)}</span>` : ""}
            </div>
        </div>
    </article>`;
}

function setNewsCardExpanded(card, expanded) {
    const id = card.dataset.newsId;
    if (!id || card.classList.contains("compact")) return;
    if (expanded) newsExpandedIds.add(id); else newsExpandedIds.delete(id);
    card.classList.toggle("expanded", expanded);
    card.classList.toggle("collapsed", !expanded);
}

export async function focusNewsCard(id, retried = false) {
    const card = id && document.querySelector(`.news-card[data-news-id="${CSS.escape(id)}"]`);
    if (card) {
        setNewsCardExpanded(card, true);
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        card.classList.add("flash");
        setTimeout(() => card.classList.remove("flash"), 1600);
        return;
    }
    if (retried) return;
    currentNewsSource = "";
    currentNewsQuery = "";
    currentNewsSector = "";
    const input = document.getElementById("newsSearchInput");
    if (input) input.value = "";
    document.querySelectorAll(".news-source-chip").forEach(b => b.classList.toggle("active", !b.dataset.newsSource));
    await loadNewsFeed();
    focusNewsCard(id, true);
}

export function jumpToIndexAnalysis(symbol, market) {
    if (!symbol) return;
    navigateToMacroIndex(symbol, market === "us" ? "us" : "cn");
    if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
}

function bindNewsEvents() {
    document.querySelectorAll(".news-region-tab").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".news-region-tab").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentNewsRegion = btn.dataset.newsRegion || "all";
            loadNewsFeed();
        });
    });

    document.querySelectorAll(".news-source-chip").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".news-source-chip").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentNewsSource = btn.dataset.newsSource || "";
            loadNewsFeed();
        });
    });

    document.querySelectorAll(".news-imp-chip").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".news-imp-chip").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentNewsMinImp = Number(btn.dataset.newsImp) || 0;
            loadNewsFeed();
        });
    });

    document.querySelectorAll(".news-sort-btn").forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".news-sort-btn").forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            currentNewsSort = btn.dataset.newsSort || "time";
            loadNewsFeed();
        });
    });

    document.getElementById("newsWorkspace")?.addEventListener("click", (e) => {
        const expandBtn = e.target.closest(".news-expand-btn, .news-collapsed-bar");
        if (expandBtn) {
            const card = expandBtn.closest(".news-card");
            if (card) {
                const willExpand = !card.classList.contains("expanded");
                setNewsCardExpanded(card, willExpand);
                if (!willExpand && card.getBoundingClientRect().top < 0) card.scrollIntoView({ block: "start" });
            }
            return;
        }
        const idxBtn = e.target.closest(".news-index-link");
        if (idxBtn) {
            jumpToIndexAnalysis(idxBtn.dataset.indexSymbol, idxBtn.dataset.indexMarket);
            return;
        }
        const heat = e.target.closest(".news-heat-chip");
        if (heat) {
            const name = heat.dataset.newsSector || "";
            currentNewsSector = currentNewsSector === name ? "" : name;
            loadNewsFeed();
            return;
        }
        if (e.target.closest(".news-sector-clear")) {
            currentNewsSector = "";
            loadNewsFeed();
            return;
        }
        const jump = e.target.closest("[data-news-jump]");
        if (jump) focusNewsCard(jump.dataset.newsJump);
    });

    const searchInput = document.getElementById("newsSearchInput");
    let searchTimer = null;
    searchInput?.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            currentNewsQuery = (searchInput.value || "").trim();
            loadNewsFeed();
        }, 320);
    });

    const refreshBtn = document.getElementById("newsRefreshBtn");
    refreshBtn?.addEventListener("click", async () => {
        refreshBtn.classList.add("is-loading");
        try {
            await fetch("/api/news/refresh?force=true", { method: "POST" });
            await new Promise(r => setTimeout(r, 1200));
            await loadNewsFeed();
        } finally {
            refreshBtn.classList.remove("is-loading");
        }
    });

    document.getElementById("newsLoadMoreBtn")?.addEventListener("click", () => {
        loadNewsFeed(true);
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = newsTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindNewsEvents();
    subscribeChannel("news", () => {
        if (store.activeTab !== "news") return;
        loadNewsFeed(false, { silent: true });
    });
    registerWorkspace("news", () => loadNewsFeed(false, { silent: true }), 180000, "news:poll");
    return mountedEl;
}

export function onEnter() {
    loadNewsFeed(false, { silent: newsLoadedOnce });
}

export function onLeave() {
    newsFeedGuard.abort();
    newsDigestGuard.abort();
}

