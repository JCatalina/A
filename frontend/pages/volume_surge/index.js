/**
 * 💥 异常放量突击选股与量价阶段判定工作区 (v4.10.0)
 */
import { escapeHtml } from "../../core/format.js";
import { createAbortableGuard, handleUnauthorized, isAbortError } from "../../core/api.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { store, navigateToStock, openStockQuickView } from "../../core/store.js";
import { rememberStockList } from "../../core/stock_meta.js";
import { toggleWatchlistStock, isInWatchlist, onWatchlistChange } from "../../core/watchlist.js";
import { volumeSurgeTemplate } from "./template.js";

const vsGuard = createAbortableGuard();
const btGuard = createAbortableGuard();

let mountedEl = null;
let reloadTimer = null;
let btExpanded = false;
let btDirty = true;
let latestPayload = null;
let latestBtPayload = null;
let lastVsQuerySig = "";
let lastVsRenderSig = "";

const state = {
    multiplier: 2.0,
    recent_days: 1,
    baseline: "ma5",
    mode: "bullish_surge",
    stage: "ALL",
    min_amount_yi: 3.0,
    use_projected: true,
    exclude_limit_up: true,
    sort_by: "surge_ratio",
    localFilter: "",
};

function fmtPct(v) {
    if (v == null || !Number.isFinite(Number(v))) return "--";
    const n = Number(v);
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function pctTone(v) {
    if (v == null || !Number.isFinite(Number(v))) return "flat";
    return Number(v) > 0 ? "up" : (Number(v) < 0 ? "down" : "flat");
}

/**
 * 绘制近 10 日相对基准量比微型内联 SVG 柱状图（含 1.0x 基准虚线，近期 M 日高亮描边）
 */
export function buildMiniVolSvg(bars) {
    const list = Array.isArray(bars) ? bars : [];
    if (!list.length) return '<span class="vs-no-bars">--</span>';
    const w = 104;
    const h = 28;
    const padX = 2;
    const padY = 3;
    const usableW = w - padX * 2;
    const usableH = h - padY * 2;
    const maxR = Math.max(2.2, ...list.map(b => Number(b?.ratio || 0)));
    const barSlot = usableW / list.length;
    const barW = Math.max(4, barSlot - 2);
    const refY = (padY + usableH - (1.0 / maxR) * usableH).toFixed(1);

    const rects = list.map((b, idx) => {
        const r = Math.max(0, Number(b?.ratio || 0));
        const bh = Math.max(2, (r / maxR) * usableH);
        const x = (padX + idx * barSlot + (barSlot - barW) / 2).toFixed(1);
        const y = (padY + usableH - bh).toFixed(1);
        const fill = b?.is_up ? "#e11d48" : "#059669";
        const opacity = b?.in_recent ? "1" : "0.52";
        const stroke = b?.in_recent ? ' stroke="#0f172a" stroke-width="0.9"' : "";
        return `<rect x="${x}" y="${y}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="1" fill="${fill}" fill-opacity="${opacity}"${stroke}><title>${escapeHtml(b?.date || "")}: ${r.toFixed(2)}x</title></rect>`;
    }).join("");

    return `<svg class="vs-mini-vol-svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="近10日量柱对比"><line x1="0" y1="${refY}" x2="${w}" y2="${refY}" stroke="#94a3b8" stroke-width="0.9" stroke-dasharray="2,2" />${rects}</svg>`;
}

function syncChipActive(containerId, attrName, value) {
    const box = document.getElementById(containerId);
    if (!box || typeof box.querySelectorAll !== "function") return;
    box.querySelectorAll("[data-vs-recent], [data-vs-base], [data-vs-mult], [data-vs-stage], [data-vs-mode], [data-vs-amt]").forEach(btn => {
        const v = btn.dataset?.[attrName];
        btn.classList?.toggle?.("active", String(v) === String(value));
    });
}

function buildQueryParams(includeStageAndSort = true, force = false) {
    const qs = new URLSearchParams({
        multiplier: String(state.multiplier),
        recent_days: String(state.recent_days),
        baseline: state.baseline,
        mode: state.mode,
        min_amount_yi: String(state.min_amount_yi),
        exclude_limit_up: state.exclude_limit_up ? "true" : "false",
    });
    if (includeStageAndSort) {
        qs.set("stage", state.stage);
        qs.set("use_projected", state.use_projected ? "true" : "false");
        qs.set("sort_by", state.sort_by);
        qs.set("limit", "100");
        if (store.selectedDate) qs.set("date", store.selectedDate);
        if (force) qs.set("force", "true");
    }
    return qs;
}

function matchLocalFilter(item, query) {
    const q = String(query || "").trim().toLowerCase();
    if (!q) return true;
    return (
        String(item?.code || "").toLowerCase().includes(q)
        || String(item?.name || "").toLowerCase().includes(q)
        || String(item?.industry || "").toLowerCase().includes(q)
        || String(item?.behavior_tag || "").toLowerCase().includes(q)
    );
}

export function renderVolumeSurgeData(payload) {
    latestPayload = payload || null;
    if (payload) {
        store.volumeSurgeData = payload;
        rememberStockList(payload.items);
    }

    const replayBanner = document.getElementById("vsReplayBanner");
    const replayText = document.getElementById("vsReplayText");
    if (replayBanner) {
        if (payload?.is_replay && payload?.asof_date) {
            replayBanner.style.display = "flex";
            if (replayText) {
                replayText.textContent = `当前已锁定历史交易日 ${payload.asof_date}，严格零前视按收盘真实成交量重算放量倍数与量价阶段。`;
            }
        } else {
            replayBanner.style.display = "none";
        }
    }

    const modeBadge = document.getElementById("vsModeBadge");
    if (modeBadge) {
        if (!payload || !payload.available) {
            modeBadge.textContent = "等待数据";
            modeBadge.className = "vs-mode-pill";
        } else if (payload.is_replay) {
            modeBadge.textContent = `⏪ 历史收盘 · ${payload.asof_date || "--"}`;
            modeBadge.className = "vs-mode-pill tone-replay";
        } else if (payload.is_projected) {
            const pct = Math.round(Number(payload.intraday_progress || 1) * 100);
            modeBadge.textContent = `⚡ 盘中去U型折算 (${payload.elapsed_minutes || 0}分 · 进度${pct}%)${payload.early_warning ? " · 开盘波动较大" : ""}`;
            modeBadge.className = "vs-mode-pill tone-live";
        } else {
            modeBadge.textContent = `📊 收盘实量 · ${payload.asof_date || "--"}`;
            modeBadge.className = "vs-mode-pill tone-close";
        }
    }

    const counts = payload?.stage_counts || { ALL: 0, early: 0, mid: 0, late: 0, divergence: 0 };
    const setTxt = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = v;
    };
    setTxt("vsKpiMatched", payload?.available ? `${payload.universe_size || 0} / ${counts.ALL || 0}` : "-- / --");
    setTxt("vsKpiEarly", payload?.available ? String(counts.early || 0) : "--");
    setTxt("vsKpiMid", payload?.available ? String(counts.mid || 0) : "--");
    setTxt("vsKpiLate", payload?.available ? String(counts.late || 0) : "--");
    setTxt("vsKpiDivergence", payload?.available ? String(counts.divergence || 0) : "--");

    const summaryEl = document.getElementById("vsResultSummary");
    const bodyEl = document.getElementById("vsResultBody");
    if (!bodyEl) return;

    if (!payload || !payload.available) {
        if (summaryEl) summaryEl.textContent = payload?.reason || "暂未获取到面板行情数据";
        bodyEl.innerHTML = `<div class="vs-empty-box">${escapeHtml(payload?.reason || "本地历史面板尚未就绪，请稍候或执行因子面板重建。")}</div>`;
        return;
    }

    const p = payload.params || {};
    const allItems = Array.isArray(payload.items) ? payload.items : [];
    const items = allItems.filter(it => matchLocalFilter(it, state.localFilter));
    const recentDesc = (p.recent_days || 1) === 1 ? "今日成交量" : `近${p.recent_days}日均量`;
    if (summaryEl) {
        summaryEl.textContent = `${recentDesc} ≥ ${p.multiplier ?? state.multiplier}× ${p.baseline_label || ""} · 形态【${p.mode_label || ""}】· 共命中 ${items.length} 只`;
    }

    if (!items.length) {
        bodyEl.innerHTML = `<div class="vs-empty-box">当前参数组合下暂无符合条件的放量突击标的，可尝试调低倍数（如 1.5x）、切换「全量异动扫描」或放宽成交额门槛。</div>`;
        return;
    }

    const rowsHtml = items.map(item => {
        const code = escapeHtml(item.code || "");
        const chgCls = pctTone(item.change_pct);
        const posPct = Math.max(0, Math.min(100, Number(item.pos_60_pct ?? 50)));
        const posTone = posPct >= 75 ? "high" : (posPct <= 45 ? "low" : "mid");
        const saved = isInWatchlist(item.code);
        const turnTxt = item.turnover != null ? `${Number(item.turnover).toFixed(2)}%` : "--";

        return `
            <tr class="vs-row stage-${escapeHtml(item.stage_tone || "mid")}">
                <td class="vs-col-stock">
                    <div class="vs-stock-main">
                        <button type="button" class="vs-stock-link" data-vs-open-stock="${code}" title="进入个股量化看板深度分析">${escapeHtml(item.name || code)}</button>
                        <span class="vs-code-tag">${code}</span>
                        <span class="vs-ind-tag">${escapeHtml(item.industry || "主板")}</span>
                    </div>
                    <div class="vs-stock-actions">
                        <button type="button" class="vs-mini-btn" data-vs-quick="${code}" title="右侧速览K线与分时做T">👁 速览</button>
                        <button type="button" class="vs-mini-btn ${saved ? "active" : ""}" data-vs-wl="${code}" title="加入或移出个人自选盯盘">${saved ? "★ 已自选" : "⭐ 自选"}</button>
                    </div>
                </td>
                <td class="vs-col-price">
                    <div class="vs-px-num ${chgCls}">${Number(item.price || 0).toFixed(2)}</div>
                    <div class="vs-chg-num ${chgCls}">${fmtPct(item.change_pct)}</div>
                </td>
                <td class="vs-col-surge">
                    <div class="vs-surge-pill" title="中位基准量比: ${item.median_ratio ?? "--"}x">${Number(item.surge_ratio || 0).toFixed(2)}x</div>
                    <div class="vs-sub-mono">中位 ${Number(item.median_ratio || 0).toFixed(2)}x</div>
                </td>
                <td class="vs-col-bars">
                    ${buildMiniVolSvg(item.vol_bars_10d)}
                    <div class="vs-sub-mono">10日量比轨迹</div>
                </td>
                <td class="vs-col-stage">
                    <div class="vs-stage-head">
                        <span class="vs-stage-badge tone-${escapeHtml(item.stage_tone || "mid")}">${escapeHtml(item.stage_label || "--")}</span>
                        <span class="vs-behavior-tag">${escapeHtml(item.behavior_tag || "")}</span>
                    </div>
                    <div class="vs-stage-reason">${escapeHtml(item.stage_reason || "")}</div>
                </td>
                <td class="vs-col-pos">
                    <div class="vs-pos-bar-wrap" title="近60日价格高低区间分位">
                        <div class="vs-pos-bar-fill tone-${posTone}" style="width: ${posPct.toFixed(0)}%;"></div>
                    </div>
                    <div class="vs-sub-mono">60日分位 ${posPct.toFixed(0)}% · 实体 ${Number(item.close_pos_pct || 0).toFixed(0)}%</div>
                </td>
                <td class="vs-col-liq">
                    <div class="vs-mono-main">${Number(item.amount_yi || 0).toFixed(2)} 亿</div>
                    <div class="vs-sub-mono">换手 ${turnTxt}</div>
                </td>
                <td class="vs-col-def">
                    <div class="vs-mono-main vs-def-px">${item.defense_price != null ? Number(item.defense_price).toFixed(2) : "--"}</div>
                    <div class="vs-sub-mono">倍量底线参考</div>
                </td>
                <td class="vs-col-score">
                    <div class="vs-score-num">${item.score != null ? Number(item.score).toFixed(1) : "--"}</div>
                    <div class="vs-sub-mono">结构分(非概率)</div>
                </td>
            </tr>
        `;
    }).join("");

    bodyEl.innerHTML = `
        <table class="vs-table">
            <thead>
                <tr>
                    <th>标的 / 快捷操作</th>
                    <th>现价 / 涨幅</th>
                    <th>放量倍数</th>
                    <th>近10日量柱</th>
                    <th>量价阶段与持续天数依据</th>
                    <th>60日水位</th>
                    <th>成交额 / 换手</th>
                    <th>结构防守位</th>
                    <th>结构分</th>
                </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
        </table>
    `;
}

function renderBtRow(label, st) {
    if (!st || st.status !== "sufficient_data") {
        const cnt = st?.sample_count ?? 0;
        return `<tr><td>${escapeHtml(label)}</td><td>${cnt} 笔</td><td colspan="5" class="vs-bt-insuff">样本不足 (&lt;10 笔)，暂不输出统计结论</td></tr>`;
    }
    const fmtRet = (v) => {
        const n = Number(v || 0);
        return `<span class="${n >= 0 ? "up" : "down"}">${n >= 0 ? "+" : ""}${n.toFixed(2)}%</span>`;
    };
    return `
        <tr>
            <td><strong>${escapeHtml(label)}</strong></td>
            <td>${st.sample_count} 笔</td>
            <td>${fmtRet(st.t1_median_pct)} <small>(正${st.t1_pos_rate_pct}%)</small></td>
            <td>${fmtRet(st.t3_median_pct)} <small>(正${st.t3_pos_rate_pct}%)</small></td>
            <td>${fmtRet(st.t5_median_pct)} <small>(均值${fmtRet(st.t5_mean_pct)} / 正${st.t5_pos_rate_pct}%)</small></td>
            <td>${fmtRet(st.t10_median_pct)} <small>(正${st.t10_pos_rate_pct}%)</small></td>
            <td><span class="down">${Number(st.t5_max_dd_median_pct || 0).toFixed(2)}%</span></td>
        </tr>
    `;
}

export function renderVolumeSurgeBacktest(bt) {
    latestBtPayload = bt || null;
    const contentEl = document.getElementById("vsBtContent");
    const metaEl = document.getElementById("vsBtMeta");
    if (!contentEl) return;

    if (!bt || bt.status !== "sufficient_data") {
        if (metaEl) metaEl.textContent = bt?.window ? `回测区间 ${bt.window}` : "点时间历史统计体检";
        contentEl.innerHTML = `<div class="vs-empty-box">${escapeHtml(bt?.message || "当前参数组合历史样本不足，请适当放宽条件后重新体检。")}</div>`;
        return;
    }

    if (metaEl) {
        metaEl.textContent = `回测窗口 ${bt.window} · 次日开盘买入（剔除一字涨停，扣 ${bt.cost_pct ?? 0.25}% 双边成本）`;
    }

    const stg = bt.by_stage || {};
    const pos = bt.by_position || {};
    const caveatsHtml = (bt.caveats || []).map(c => `<li>${escapeHtml(c)}</li>`).join("");

    contentEl.innerHTML = `
        <div class="vs-bt-table-wrap">
            <table class="vs-bt-table">
                <thead>
                    <tr>
                        <th>分层维度</th>
                        <th>有效样本</th>
                        <th>T+1 中位净收益</th>
                        <th>T+3 中位净收益</th>
                        <th>T+5 净收益 (中位 / 均值 / 正占比)</th>
                        <th>T+10 中位净收益</th>
                        <th>5日最大回撤中位</th>
                    </tr>
                </thead>
                <tbody>
                    ${renderBtRow("📊 全量命中均值", bt.overall)}
                    ${renderBtRow("🌱 起涨点阶段", stg.early)}
                    ${renderBtRow("🚀 中期接力阶段", stg.mid)}
                    ${renderBtRow("🔥 后期警戒阶段", stg.late)}
                    ${renderBtRow("🟢 低位启动 (60日分位≤50%)", pos.low_pos)}
                    ${renderBtRow("🔴 高位放量 (60日分位>75%)", pos.high_pos)}
                </tbody>
            </table>
        </div>
        ${caveatsHtml ? `<ul class="vs-bt-caveats">${caveatsHtml}</ul>` : ""}
    `;
}

export async function loadVolumeSurge(opts = {}) {
    const silent = !!opts.silent;
    const force = !!opts.force;
    const { token: reqId, signal } = vsGuard.next();
    const qs = buildQueryParams(true, force);
    const qStr = qs.toString();
    try {
        const res = await fetch(`/api/screener/volume-surge?${qStr}`, signal ? { signal } : {});
        if (res.status === 401) {
            handleUnauthorized();
            return;
        }
        if (!res.ok) {
            throw new Error(`HTTP ${res.status}`);
        }
        const json = await res.json();
        if (!vsGuard.isLatest(reqId)) return;
        if (json?.status === "success" && json.data) {
            const topCodes = (json.data.items || []).slice(0, 8).map(x => `${x.code}:${x.price}:${x.surge_ratio}`).join(",");
            const renderSig = `${qStr}|${json.data.asof_date || ""}|${json.data.elapsed_minutes || 0}|${json.data.stage_counts?.ALL ?? 0}|${topCodes}`;
            lastVsQuerySig = qStr;
            if (!silent || renderSig !== lastVsRenderSig) {
                lastVsRenderSig = renderSig;
                renderVolumeSurgeData(json.data);
            }
        } else if (!silent) {
            lastVsRenderSig = "";
            renderVolumeSurgeData({ available: false, reason: json?.message || "加载放量突击数据失败" });
        }
        if (btExpanded && (btDirty || opts.forceBacktest)) {
            loadVolumeSurgeBacktest();
        }
    } catch (err) {
        if (isAbortError(err)) return;
        if (!vsGuard.isLatest(reqId)) return;
        console.warn("loadVolumeSurge error:", err);
        if (!silent) {
            renderVolumeSurgeData({ available: false, reason: "网络请求失败，请确认后端服务正常运行" });
        }
    }
}

export async function loadVolumeSurgeBacktest() {
    const { token: reqId, signal } = btGuard.next();
    const contentEl = document.getElementById("vsBtContent");
    if (contentEl) contentEl.innerHTML = '<div class="vs-loading">正在运行参数化 Point-in-Time 历史统计体检...</div>';
    const qs = buildQueryParams(false);
    try {
        const res = await fetch(`/api/screener/volume-surge/backtest?${qs.toString()}`, signal ? { signal } : {});
        if (res.status === 401) {
            handleUnauthorized();
            return;
        }
        if (!res.ok) {
            throw new Error(`HTTP ${res.status}`);
        }
        const json = await res.json();
        if (!btGuard.isLatest(reqId)) return;
        btDirty = false;
        if (json?.status === "success" && json.data) {
            renderVolumeSurgeBacktest(json.data);
        }
    } catch (err) {
        if (isAbortError(err)) return;
        if (!btGuard.isLatest(reqId)) return;
        console.warn("loadVolumeSurgeBacktest error:", err);
        if (contentEl) contentEl.innerHTML = '<div class="vs-empty-box">历史体检请求失败</div>';
    }
}

function scheduleReload(markBtDirty = true) {
    if (markBtDirty) btDirty = true;
    if (reloadTimer) clearTimeout(reloadTimer);
    reloadTimer = setTimeout(() => {
        loadVolumeSurge();
    }, 180);
}

function bindEvents() {
    document.getElementById("vsRecentFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-recent]");
        if (!btn) return;
        state.recent_days = Number(btn.dataset.vsRecent || 1);
        syncChipActive("vsRecentFilters", "vsRecent", state.recent_days);
        scheduleReload(true);
    });

    document.getElementById("vsBaselineFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-base]");
        if (!btn) return;
        state.baseline = btn.dataset.vsBase || "ma5";
        syncChipActive("vsBaselineFilters", "vsBase", state.baseline);
        scheduleReload(true);
    });

    document.getElementById("vsMultFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-mult]");
        if (!btn) return;
        const val = Number(btn.dataset.vsMult || 2.0);
        state.multiplier = val;
        const inp = document.getElementById("vsMultiplierInput");
        if (inp) inp.value = String(val);
        syncChipActive("vsMultFilters", "vsMult", val.toFixed(1));
        scheduleReload(true);
    });

    document.getElementById("vsMultiplierInput")?.addEventListener("input", (e) => {
        const val = Number(e.target.value);
        if (!Number.isFinite(val) || val < 1.1 || val > 20.0) return;
        state.multiplier = Number(val.toFixed(2));
        syncChipActive("vsMultFilters", "vsMult", val.toFixed(1));
        scheduleReload(true);
    });

    document.getElementById("vsStageFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-stage]");
        if (!btn) return;
        state.stage = btn.dataset.vsStage || "ALL";
        syncChipActive("vsStageFilters", "vsStage", state.stage);
        scheduleReload(false);
    });

    document.getElementById("vsKpiStrip")?.addEventListener("click", (e) => {
        const card = e.target.closest("[data-vs-kpi-stage]");
        if (!card) return;
        const nextStage = card.dataset.vsKpiStage;
        state.stage = state.stage === nextStage ? "ALL" : nextStage;
        syncChipActive("vsStageFilters", "vsStage", state.stage);
        scheduleReload(false);
    });

    document.getElementById("vsModeFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-mode]");
        if (!btn) return;
        state.mode = btn.dataset.vsMode || "bullish_surge";
        syncChipActive("vsModeFilters", "vsMode", state.mode);
        scheduleReload(true);
    });

    document.getElementById("vsAmountFilters")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-vs-amt]");
        if (!btn) return;
        state.min_amount_yi = Number(btn.dataset.vsAmt || 3);
        syncChipActive("vsAmountFilters", "vsAmt", state.min_amount_yi);
        scheduleReload(true);
    });

    document.getElementById("vsProjectedCheck")?.addEventListener("change", (e) => {
        state.use_projected = !!e.target.checked;
        scheduleReload(false);
    });

    document.getElementById("vsExcludeLimitUpCheck")?.addEventListener("change", (e) => {
        state.exclude_limit_up = !!e.target.checked;
        scheduleReload(true);
    });

    document.getElementById("vsSortSelect")?.addEventListener("change", (e) => {
        state.sort_by = e.target.value || "surge_ratio";
        scheduleReload(false);
    });

    document.getElementById("vsLocalFilterInput")?.addEventListener("input", (e) => {
        state.localFilter = String(e.target.value || "");
        if (latestPayload) renderVolumeSurgeData(latestPayload);
    });

    document.getElementById("vsRefreshBtn")?.addEventListener("click", () => {
        loadVolumeSurge({ force: true, forceBacktest: btExpanded });
    });

    document.getElementById("vsBtToggleBtn")?.addEventListener("click", () => {
        btExpanded = !btExpanded;
        const body = document.getElementById("vsBtBody");
        const btn = document.getElementById("vsBtToggleBtn");
        if (body) body.style.display = btExpanded ? "block" : "none";
        if (btn) btn.textContent = btExpanded ? "收起体检详情 ▴" : "展开体检详情 ▾";
        if (btExpanded && (btDirty || !latestBtPayload)) {
            loadVolumeSurgeBacktest();
        }
    });

    document.getElementById("vsResultBody")?.addEventListener("click", async (e) => {
        const openBtn = e.target.closest("[data-vs-open-stock]");
        if (openBtn) {
            const code = openBtn.dataset.vsOpenStock;
            const item = (latestPayload?.items || []).find(it => it.code === code);
            if (code) navigateToStock(code, { name: item?.name || "", industry: item?.industry || "" });
            return;
        }
        const quickBtn = e.target.closest("[data-vs-quick]");
        if (quickBtn) {
            const code = quickBtn.dataset.vsQuick;
            const item = (latestPayload?.items || []).find(it => it.code === code);
            if (code) openStockQuickView(code, { name: item?.name || "", industry: item?.industry || "" });
            return;
        }
        const wlBtn = e.target.closest("[data-vs-wl]");
        if (wlBtn) {
            const code = wlBtn.dataset.vsWl;
            const item = (latestPayload?.items || []).find(it => it.code === code);
            if (!code) return;
            await toggleWatchlistStock({
                code,
                name: item?.name || code,
                group: "观察跟踪",
                defense_price: item?.defense_price ?? null,
                pattern: item?.stage_label || "放量突击",
                trigger_date: item?.date || "",
            });
            if (latestPayload) renderVolumeSurgeData(latestPayload);
        }
    });

    onWatchlistChange(() => {
        if (mountedEl && latestPayload) renderVolumeSurgeData(latestPayload);
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = volumeSurgeTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindEvents();
    subscribeChannel("volume_surge", () => {
        if (store.activeTab !== "volume_surge" || store.selectedDate) return;
        loadVolumeSurge({ silent: true });
    });
    registerWorkspace("volume_surge", () => {
        if (!store.selectedDate) {
            loadVolumeSurge({ silent: true });
        }
    }, 60000, "volume_surge:refresh");

    return mountedEl;
}

export function onEnter() {
    const qStr = buildQueryParams(true).toString();
    const canSilent = Boolean(latestPayload && lastVsQuerySig === qStr);
    loadVolumeSurge({ silent: canSilent });
}

export function onDateChange() {
    lastVsQuerySig = "";
    lastVsRenderSig = "";
    loadVolumeSurge();
}

export function onLeave() {
    vsGuard.abort();
    btGuard.abort();
    if (reloadTimer) {
        clearTimeout(reloadTimer);
        reloadTimer = null;
    }
}

