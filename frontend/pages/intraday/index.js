/**
 * A股盘中数据分析与情绪监控工作区
 */
import { escapeHtml, rptPct, rptNum, rptTone, rptCard, fmtSigned, chartTheme } from "../../core/format.js";
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { getOrInitChart, resizeCharts } from "../../core/charts.js";
import { renderRichThemeCard } from "../../core/theme_card.js";
import { store, navigateToStock, navigateToMacroSubView, openStockQuickView } from "../../core/store.js";
import { rememberStockList, resolveStockName } from "../../core/stock_meta.js";
import { registerWorkspace } from "../../core/poller.js";
import { subscribeChannel } from "../../core/realtime.js";
import { intradayTemplate } from "./template.js";

const INTRADAY_CHART_IDS = [
    "intradayTurnoverChart",
    "intradayFlowMoodChart",
    "intradayEcologyChart",
    "intradayDistChart",
];

const intradayGuard = createAbortableGuard();
const coreFlowGuard = createAbortableGuard();
const orgLbGuard = createAbortableGuard();
const intradayCacheByDate = new Map();
let lastIntradaySig = "";
let lastCoreFlowSig = "";
let lastOrgLbSig = "";
let intradayThemeTab = "concept_inflow";
let intradayLadderViewMode = "today";
const expandedRichThemeKeys = new Set();
let mountedEl = null;

function resizeIntradayCharts() {
    resizeCharts(INTRADAY_CHART_IDS);
}

export async function loadIntradaySentiment(opts = {}) {
    const force = !!opts.force;
    const silent = !!opts.silent;
    const skipSub = !!opts.skipSub;
    const dateStr = opts.date !== undefined ? opts.date : store.selectedDate;
    if (silent && dateStr) return;

    const { token: reqId, signal } = intradayGuard.next();
    const timeEl = document.getElementById("intradayUpdateTime");
    if (!force && dateStr && intradayCacheByDate.has(dateStr)) {
        store.intradayData = intradayCacheByDate.get(dateStr);
        renderIntradaySentiment(store.intradayData);
        if (!skipSub) {
            loadIntradayCoreFlow(dateStr, null, force, { silent });
            loadIntradayOrgLeaderboard(dateStr, null, force, { silent });
        }
        if (timeEl) timeEl.textContent = `历史回放 ${store.intradayData.date || dateStr}`;
        return;
    }

    // 三路并发拉取：不等 sentiment 返回就同时并发拉取全A资金雷达与龙虎榜，大幅压缩首开时间
    if (!skipSub) {
        loadIntradayCoreFlow(dateStr, null, force, { silent });
        loadIntradayOrgLeaderboard(dateStr, null, force, { silent });
    }

    if (!silent && timeEl) timeEl.textContent = dateStr ? `回放 ${dateStr} 盘中情绪…` : "同步盘中数据…";
    try {
        const qs = new URLSearchParams();
        if (force) qs.set("force", "true");
        if (dateStr) qs.set("date", dateStr);
        const qStr = qs.toString();
        const res = await fetch(`/api/intraday/sentiment${qStr ? `?${qStr}` : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!intradayGuard.isLatest(reqId)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (js.status !== "success" || !js.data) throw new Error(js.message || "盘中数据拉取失败");
        if (dateStr) intradayCacheByDate.set(dateStr, js.data);
        store.intradayData = js.data;
        const nextSig = `${js.data.date || ""}|${js.data.generated_at || ""}|${js.data.sentiment?.score ?? ""}|${js.data.turnover?.today_cum_yi ?? ""}|${js.data.limits?.today?.limit_up ?? ""}`;
        if (!silent || nextSig !== lastIntradaySig) {
            lastIntradaySig = nextSig;
            renderIntradaySentiment(store.intradayData);
        }
        if (timeEl) {
            timeEl.textContent = js.data.is_replay || js.data.phase === "replay"
                ? `历史回放 ${store.intradayData.date || dateStr}`
                : `更新 ${store.intradayData.generated_at || "—"} · 耗时 ${store.intradayData.elapsed_sec ?? "—"}s`;
        }
    } catch (e) {
        if (isAbortError(e)) return;
        if (!intradayGuard.isLatest(reqId)) return;
        if (timeEl) timeEl.textContent = "拉取失败: " + (e.message || e);
        if (!store.intradayData) {
            const hero = document.getElementById("intradayDecisionHero");
            if (hero) hero.innerHTML = `<div class="report-error">${escapeHtml(e.message || String(e))}</div>`;
        }
    }
}

export function renderIntradaySentiment(d) {
    if (!d) return;
    const isReplay = Boolean(d.is_replay || d.phase === "replay");
    const titleEl = document.getElementById("intradayTitle");
    if (titleEl) {
        const prevTxt = d.prev_date ? ` vs 昨日 ${d.prev_date}` : "";
        titleEl.textContent = `A股盘中情绪监控 · ${d.date || "—"}${d.weekday ? `（${d.weekday}）` : ""}${prevTxt}`;
    }
    const phaseEl = document.getElementById("intradayPhaseBadge");
    if (phaseEl) {
        phaseEl.textContent = isReplay ? "历史收盘回放" : (d.phase_label || "盘面同步");
        phaseEl.className = `intraday-phase-badge phase-${isReplay ? "replay" : (d.phase || "closed")}`;
    }
    const replayBanner = document.getElementById("intradayReplayBanner");
    if (replayBanner) {
        if (isReplay) {
            const cov = d.replay_coverage || {};
            const sourceDesc = cov.source === "full_archive"
                ? "命中当日收盘全量存档（完整保留日内分时量能、涨跌停池、主攻题材与风控闸门）"
                : "当日无收盘全量存档，已基于点时间日K、60日主力资金与存档宽度/涨跌停重构，并对缺失维度动态重归一化权重";
            const missTxt = Array.isArray(cov.missing_dims) && cov.missing_dims.length
                ? ` · 缺失维度：${cov.missing_dims.join("、")}`
                : "";
            replayBanner.innerHTML = `<strong>⏪ 历史盘面回放（${escapeHtml(d.date || "")}）：</strong>${escapeHtml(sourceDesc)}${escapeHtml(missTxt)}`;
            replayBanner.style.display = "block";
        } else {
            replayBanner.style.display = "none";
        }
    }
    const discEl = document.getElementById("intradayDisclaimer");
    if (discEl && d.disclaimer) discEl.textContent = d.disclaimer;

    renderIntradayDecisionAndScore(d);
    renderIntradayGates(d);
    renderIntradayCompare(d);
    renderIntradayCharts(d);
    renderIntradayThemes(d);
    renderIntradayEcology(d);
    setTimeout(() => resizeIntradayCharts(), 80);
}

function renderIntradayDecisionAndScore(d) {
    const dec = d.decision || {};
    const sent = d.sentiment || {};
    const hero = document.getElementById("intradayDecisionHero");
    const level = dec.level || "cautious";
    const levelIcons = { no_go: "🚫", cautious: "⚠️", selective: "🟡", active: "🟢" };
    if (hero) {
        hero.className = `intraday-decision-hero level-${level}`;
        const warnList = (dec.warnings || []).map(w => `<li>${escapeHtml(w)}</li>`).join("");
        hero.innerHTML = `
            <div class="intraday-hero-top">
                <div class="intraday-hero-badge">${levelIcons[level] || "⚖️"} ${escapeHtml(dec.title || "评估中")}</div>
                <span class="intraday-cycle-pill">周期：${escapeHtml(dec.cycle_stage || "—")}</span>
                <span class="intraday-gate-summary">绿灯 ${dec.pass_count ?? 0} · 黄灯 ${dec.warn_count ?? 0} · 红灯 ${dec.block_count ?? 0}</span>
            </div>
            <div class="intraday-hero-pos">
                <span>参考仓位上限：</span>
                <strong>${escapeHtml(dec.position || "—")}</strong>
                ${dec.drawdown != null ? `<small>日内峰值 ${rptNum(dec.peak_score, 1)} 分 · 回落 ${rptNum(dec.drawdown, 1)} 分</small>` : ""}
            </div>
            <p class="intraday-hero-headline">${escapeHtml(dec.headline || "正在汇总盘面信号…")}</p>
            ${warnList ? `<ul class="intraday-hero-warnings">${warnList}</ul>` : ""}
            <div class="intraday-rule-box">
                <strong>📐 参与决策判定口径：</strong>
                <span>${escapeHtml(dec.rule_summary || "客观规则评估")}</span>
            </div>
        `;
    }

    const scorePanel = document.getElementById("intradayScorePanel");
    if (scorePanel) {
        const sc = sent.score;
        const delta = sent.delta;
        const comps = sent.components || [];
        scorePanel.innerHTML = `
            <div class="intraday-score-head">
                <div>
                    <div class="intraday-score-kicker">情绪温度计（0~100 · 非概率）</div>
                    <div class="intraday-score-main">
                        <span class="intraday-score-num">${sc != null ? Number(sc).toFixed(1) : "—"}</span>
                        <span class="intraday-score-label">${escapeHtml(sent.label || "数据不足")}</span>
                    </div>
                </div>
                <div class="intraday-score-compare">
                    <div>昨日对照：<b>${sent.prev_score != null ? Number(sent.prev_score).toFixed(1) + "分" : "—"}</b></div>
                    <div>较昨日：<span class="rpt-pct ${rptTone(delta)}">${delta != null ? fmtSigned(delta, 1, "分") : "—"}</span></div>
                </div>
            </div>
            <div class="intraday-dims-list">
                ${comps.map(c => `
                    <div class="intraday-dim-row" title="${escapeHtml(c.formula || "")}">
                        <div class="intraday-dim-meta">
                            <span>${escapeHtml(c.name || "")} <small>(${c.weight_pct ?? 0}%)</small></span>
                            <b>${c.score != null ? Number(c.score).toFixed(1) : "缺"}</b>
                        </div>
                        <div class="intraday-dim-track">
                            <div class="intraday-dim-fill" style="width:${c.score != null ? Math.max(0, Math.min(100, c.score)) : 0}%"></div>
                        </div>
                        <div class="intraday-dim-formula">${escapeHtml(c.formula || "")}</div>
                    </div>
                `).join("")}
            </div>
        `;
    }
}

function renderIntradayGates(d) {
    const grid = document.getElementById("intradayGatesGrid");
    if (!grid) return;
    const gates = (d.decision || {}).gates || [];
    if (!gates.length) {
        grid.innerHTML = `<div class="report-empty">暂无风控闸门数据</div>`;
        return;
    }
    grid.innerHTML = gates.map(g => `
        <article class="intraday-gate-card gate-${escapeHtml(g.status || "warn")}">
            <header class="intraday-gate-head">
                <strong>${escapeHtml(g.name || "")}</strong>
                <span class="intraday-gate-badge status-${escapeHtml(g.status || "warn")}">${escapeHtml(g.status_label || "—")}</span>
            </header>
            <div class="intraday-gate-vals">
                <div class="gate-cur">今日：<b>${escapeHtml(g.current_text || "—")}</b></div>
                <div class="gate-prev">${escapeHtml(g.prev_text || "昨 —")}</div>
            </div>
            <p class="intraday-gate-reason">${escapeHtml(g.reason || "")}</p>
            <div class="intraday-gate-rule"><span>口径：</span>${escapeHtml(g.rule_text || "")}</div>
        </article>
    `).join("");
}

function renderIntradayCompare(d) {
    const tv = d.turnover || {};
    const lim = (d.limits || {}).today || {};
    const lp = (d.limits || {}).prev || {};
    const br = d.breadth || {};
    const cf = d.capital_flow || {};
    const style = d.indices_style || {};

    const sub = document.getElementById("intradayCompareSub");
    if (sub) {
        sub.textContent = `今日 ${d.date || "—"} vs 上一交易日 ${d.prev_date || "—"} ｜ 截至 ${tv.latest_time || cf.time || "最新"}`;
    }

    const cards = document.getElementById("intradayCompareCards");
    if (cards) {
        const diffPct = tv.same_time_diff_pct;
        const yztDelta = (lim.prev_zt_avg_pct != null && lp.prev_zt_avg_pct != null)
            ? lim.prev_zt_avg_pct - lp.prev_zt_avg_pct : null;
        cards.innerHTML = [
            rptCard(
                `同刻成交额 (${tv.latest_time || "--"})`,
                tv.today_cum_yi != null ? `${(tv.today_cum_yi / 10000).toFixed(2)}万亿` : "—",
                `昨同刻 ${tv.prev_same_time_yi != null ? (tv.prev_same_time_yi / 10000).toFixed(2) + "万亿" : "—"} · ${rptPct(diffPct)} · 预计 ${tv.estimated_full_yi != null ? (tv.estimated_full_yi / 10000).toFixed(2) + "万亿" : "—"}`
            ),
            rptCard(
                "昨涨停隔日溢价",
                rptPct(lim.prev_zt_avg_pct),
                `红盘 ${rptNum(lim.prev_zt_up_ratio, 1)}% · 昨均 ${rptPct(lp.prev_zt_avg_pct)} · 大面率 ${rptNum(lim.big_loss_rate, 1)}%`
            ),
            rptCard(
                "涨停 / 连板高度",
                `<span class="rpt-pct up">${lim.limit_up ?? "—"}</span> / <b>${lim.max_board ?? "—"}板</b>`,
                `昨 ${lp.limit_up ?? "—"}涨停 / ${lp.max_board ?? "—"}板 · 封板率 ${rptNum(lim.seal_rate, 1)}% (昨${rptNum(lp.seal_rate, 1)}%)`
            ),
            rptCard(
                "跌停 / 炸板风险",
                `<span class="rpt-pct down">${lim.limit_down ?? "—"}跌停</span> / ${lim.broken ?? "—"}炸板`,
                `昨 ${lp.limit_down ?? "—"}跌停 / ${lp.broken ?? "—"}炸板 · 昨涨停Δ ${yztDelta != null ? fmtSigned(yztDelta, 2, "pp") : "—"}`
            ),
            rptCard(
                "全A涨跌分布",
                br.available ? `<span class="rpt-pct up">${br.up}涨</span> / <span class="rpt-pct down">${br.down}跌</span>` : "—",
                br.available ? `上涨占比 ${rptNum(br.up_ratio, 1)}% · 昨占比 ${br.prev_up_ratio != null ? rptNum(br.prev_up_ratio, 1) + "%" : "未存档"}` : "分布暂不可用"
            ),
            rptCard(
                cf.source === "ths_full" ? "全A主力资金净流入（同花顺）" : "大盘主力资金净流入",
                cf.available ? `<span class="rpt-pct ${rptTone(cf.main_yi)}">${fmtSigned(cf.main_yi, 1, "亿")}</span>` : "—",
                cf.source === "ths_full"
                    ? `总流入 ${rptNum(cf.in_yi, 0)}亿 / 总流出 ${rptNum(cf.out_yi, 0)}亿 · 昨 ${cf.prev_main_yi != null ? fmtSigned(cf.prev_main_yi, 1, "亿") : "未存档"}`
                    : `超大单 ${fmtSigned(cf.super_yi, 1, "亿")} · 昨全天 ${cf.prev_main_yi != null ? fmtSigned(cf.prev_main_yi, 1, "亿") : "—"}`
            ),
        ].join("");
    }

    const styleBar = document.getElementById("intradayStyleBar");
    if (styleBar) {
        const idxs = style.indices || [];
        styleBar.innerHTML = idxs.length ? `
            <div class="intraday-idx-strip">
                ${idxs.map(x => `<span class="intraday-idx-chip">
                    <b>${escapeHtml(x.name)}</b>
                    <span>${rptNum(x.price, 2)}</span>
                    ${rptPct(x.pct)}
                </span>`).join("")}
            </div>
            <div class="intraday-style-spreads">
                <span>大小盘差(中证1000-上证50)：<b>${fmtSigned(style.small_vs_large, 2, "%")}</b>（${escapeHtml(style.small_vs_large_label || "—")}）</span>
                <span>成长防御差(创指-红利)：<b>${fmtSigned(style.growth_vs_def, 2, "%")}</b>（${escapeHtml(style.growth_vs_def_label || "—")}）</span>
            </div>
        ` : "";
    }

    const tbl = document.getElementById("intradayCompareTable");
    if (tbl) {
        const rows = d.compare_rows || [];
        tbl.innerHTML = `<table class="report-table">
            <thead><tr><th>维度</th><th>指标</th><th>今日实时</th><th>上一交易日</th><th>日环比 Δ</th><th>盘面解读</th></tr></thead>
            <tbody>${rows.map(r => `<tr>
                <td><span class="intraday-cat-pill">${escapeHtml(r.category || "")}</span></td>
                <td>${escapeHtml(r.name || "")}</td>
                <td><strong>${escapeHtml(r.today || "—")}</strong></td>
                <td>${escapeHtml(r.prev || "—")}</td>
                <td><span class="rpt-pct ${escapeHtml(r.tone || "flat")}">${escapeHtml(r.delta || "—")}</span></td>
                <td class="muted">${escapeHtml(r.signal || "—")}</td>
            </tr>`).join("") || "<tr><td colspan=6>暂无对比数据</td></tr>"}</tbody>
        </table>`;
    }
}

function renderIntradayCharts(d) {
    const tv = d.turnover || {};
    const tSeries = tv.series || [];
    const ch1 = getOrInitChart("intradayTurnoverChart");
    if (ch1) {
        const th = chartTheme();
        ch1.setOption({
            ...th,
            title: { text: "两市累计成交额同刻对比（亿）", left: 0, top: 0, textStyle: { fontSize: 13, fontWeight: 700 } },
            legend: { data: ["今日累计", "昨日同刻", "同刻量差"], left: 0, top: 24, itemWidth: 14, itemHeight: 8, itemGap: 12, textStyle: { fontSize: 11.5 } },
            grid: { left: 58, right: 56, top: 76, bottom: 28 },
            xAxis: { type: "category", data: tSeries.map(x => x.time), axisLabel: { fontSize: 11 } },
            yAxis: [
                { type: "value", name: "累计(亿)", nameGap: 12, nameTextStyle: { fontSize: 11, color: "#64748b" } },
                { type: "value", name: "差值(亿)", nameGap: 12, nameTextStyle: { fontSize: 11, color: "#64748b" }, splitLine: { show: false } },
            ],
            graphic: tSeries.length ? [] : [{
                type: "text", left: "center", top: "middle",
                style: { text: tv.reason || "两市分时成交额暂不可用", fill: "#94a3b8", fontSize: 13, fontWeight: 600 },
            }],
            series: [
                { name: "今日累计", type: "line", showSymbol: false, data: tSeries.map(x => x.today_yi), itemStyle: { color: "#e11d48" }, lineStyle: { width: 2.2 } },
                { name: "昨日同刻", type: "line", showSymbol: false, data: tSeries.map(x => x.prev_yi), itemStyle: { color: "#64748b" }, lineStyle: { width: 1.8, type: "dashed" } },
                {
                    name: "同刻量差", type: "bar", yAxisIndex: 1, barMaxWidth: 6,
                    data: tSeries.map(x => x.diff_yi),
                    itemStyle: { color: (p) => (Number(p.value) >= 0 ? "rgba(225,29,72,0.45)" : "rgba(5,150,105,0.45)") },
                },
            ],
        }, true);
    }

    const cf = d.capital_flow || {};
    const cfSeries = cf.series || [];
    const tl = d.timeline || [];
    const prevTl = d.prev_timeline || [];
    const prevScore = (d.sentiment || {}).prev_score;
    const timeSet = Array.from(new Set([
        ...cfSeries.map(x => x.time),
        ...tl.map(x => x.time),
        ...prevTl.map(x => x.time),
    ])).sort();
    const cfMap = Object.fromEntries(cfSeries.map(x => [x.time, x]));
    const tlMap = Object.fromEntries(tl.map(x => [x.time, x]));
    const prevTlMap = Object.fromEntries(prevTl.map(x => [x.time, x]));
    const ch2 = getOrInitChart("intradayFlowMoodChart");
    if (ch2) {
        const th = chartTheme();
        const legendItems = ["主力净流入", "小单净流入", "情绪温度"];
        if (prevTl.length) legendItems.push("昨日情绪");
        const moodSeries = {
            name: "情绪温度", type: "line", yAxisIndex: 1, connectNulls: true,
            data: timeSet.map(t => tlMap[t]?.score ?? null),
            itemStyle: { color: "#f59e0b" }, lineStyle: { width: 2.2 },
        };
        if (!prevTl.length && prevScore != null) {
            moodSeries.markLine = {
                symbol: "none",
                label: { formatter: `昨收情绪 ${Number(prevScore).toFixed(1)}分`, position: "insideEndTop", fontSize: 10.5, color: "#64748b" },
                lineStyle: { color: "#94a3b8", type: "dashed", width: 1.4 },
                data: [{ yAxis: Number(prevScore) }],
            };
        }
        const mainSeries = {
            name: "主力净流入", type: "line", showSymbol: false,
            data: timeSet.map(t => cfMap[t]?.main_yi ?? null),
            itemStyle: { color: "#e11d48" }, lineStyle: { width: 2 },
        };
        if (cf.prev_main_yi != null) {
            mainSeries.markLine = {
                symbol: "none",
                label: { formatter: `昨全天主力 ${fmtSigned(cf.prev_main_yi, 0, "亿")}`, position: "insideStartTop", fontSize: 10.5, color: "#475569" },
                lineStyle: { color: "#cbd5e1", type: "dotted", width: 1.3 },
                data: [{ yAxis: Number(cf.prev_main_yi) }],
            };
        }
        const seriesList = [
            mainSeries,
            { name: "小单净流入", type: "line", showSymbol: false, data: timeSet.map(t => cfMap[t]?.small_yi ?? null), itemStyle: { color: "#0284c7" }, lineStyle: { width: 1.5, type: "dashed" } },
            moodSeries,
        ];
        if (prevTl.length) {
            seriesList.push({
                name: "昨日情绪", type: "line", yAxisIndex: 1, connectNulls: true, showSymbol: false,
                data: timeSet.map(t => prevTlMap[t]?.score ?? null),
                itemStyle: { color: "#94a3b8" }, lineStyle: { width: 1.6, type: "dashed" },
            });
        }
        ch2.setOption({
            ...th,
            title: { text: "大盘主力净流入（亿）与盘中情绪轨迹（含昨日对照）", left: 0, top: 0, textStyle: { fontSize: 13, fontWeight: 700 } },
            legend: { data: legendItems, left: 0, top: 24, itemWidth: 14, itemHeight: 8, itemGap: 12, textStyle: { fontSize: 11.5 } },
            grid: { left: 56, right: 50, top: 76, bottom: 28 },
            xAxis: { type: "category", data: timeSet, axisLabel: { fontSize: 11 } },
            yAxis: [
                { type: "value", name: "资金(亿)", nameGap: 12, nameTextStyle: { fontSize: 11, color: "#64748b" } },
                { type: "value", name: "情绪分", min: 0, max: 100, nameGap: 12, nameTextStyle: { fontSize: 11, color: "#64748b" }, splitLine: { show: false } },
            ],
            series: seriesList,
        }, true);
    }

    const lim = (d.limits || {}).today || {};
    const lp = (d.limits || {}).prev || {};
    const chEco = getOrInitChart("intradayEcologyChart");
    if (chEco) {
        const th = chartTheme();
        const ecoLabels = ["涨停家数", "连板股数", "首板家数", "炸板家数", "跌停家数", "最高连板", "昨涨停大面"];
        const tVals = [lim.limit_up ?? 0, lim.continuous ?? 0, lim.first_board ?? 0, lim.broken ?? 0, lim.limit_down ?? 0, lim.max_board ?? 0, lim.big_loss_count ?? 0];
        const pVals = [lp.limit_up ?? 0, lp.continuous ?? 0, lp.first_board ?? 0, lp.broken ?? 0, lp.limit_down ?? 0, lp.max_board ?? 0, lp.big_loss_count ?? 0];
        const prevDateTag = d.prev_date ? ` (${d.prev_date})` : "";
        chEco.setOption({
            ...th,
            title: { text: `情绪与涨跌停生态对比：今日 (${d.date || "—"}) vs 上一交易日${prevDateTag}`, left: 0, top: 0, textStyle: { fontSize: 13, fontWeight: 700 } },
            legend: { data: ["今日实时", "上一交易日"], left: 0, top: 24, itemWidth: 14, itemHeight: 8, itemGap: 14, textStyle: { fontSize: 11.5 } },
            grid: { left: 48, right: 20, top: 72, bottom: 28 },
            tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
            xAxis: { type: "category", data: ecoLabels, axisLabel: { fontSize: 11.5 } },
            yAxis: { type: "value", name: "家数/板数", nameGap: 10, nameTextStyle: { fontSize: 11, color: "#64748b" } },
            series: [
                { name: "今日实时", type: "bar", barMaxWidth: 24, data: tVals, itemStyle: { color: "#e11d48", borderRadius: [4, 4, 0, 0] }, label: { show: true, position: "top", fontSize: 10.5 } },
                { name: "上一交易日", type: "bar", barMaxWidth: 24, data: pVals, itemStyle: { color: "#94a3b8", borderRadius: [4, 4, 0, 0] }, label: { show: true, position: "top", fontSize: 10.5, color: "#64748b" } },
            ],
        }, true);
    }

    const br = d.breadth || {};
    const dist = br.distribution || [];
    const prevDist = br.prev_distribution || [];
    const prevDistMap = Object.fromEntries(prevDist.map(x => [x.range, x.count]));
    const ch3 = getOrInitChart("intradayDistChart");
    if (ch3) {
        const th = chartTheme();
        const hasPrevDist = !!(br.prev_distribution_available && prevDist.length);
        const subText = hasPrevDist
            ? `已对比昨日(${d.prev_date || "前一日"}) 11档完整分布（今日上涨占比 ${rptNum(br.up_ratio, 1)}% vs 昨 ${rptNum(br.prev_up_ratio, 1)}%）`
            : (br.prev_available
                ? `昨日(${d.prev_date || "前一日"})参照：${br.prev_up ?? "—"}涨 / ${br.prev_down ?? "—"}跌（上涨占比 ${rptNum(br.prev_up_ratio, 1)}% · 完整11档分布待昨日收盘存档后呈现）`
                : "完整11档分布将于每个交易日收盘自动存档后次日起双柱对照");
        const distSeries = [{
            name: "今日家数", type: "bar", data: dist.map(x => x.count), barMaxWidth: 26,
            label: { show: true, position: "top", fontSize: 10 },
            itemStyle: {
                color: (p) => {
                    const lab = dist[p.dataIndex]?.range || "";
                    if (lab === "平") return "#94a3b8";
                    return lab.startsWith("-") || lab.startsWith("跌") ? "#059669" : "#e11d48";
                },
            },
        }];
        if (hasPrevDist) {
            distSeries.push({
                name: "昨日家数", type: "bar", barMaxWidth: 20,
                data: dist.map(x => prevDistMap[x.range] ?? null),
                itemStyle: { color: "rgba(100,116,139,0.45)", borderRadius: [3, 3, 0, 0] },
                label: { show: false },
            });
        }
        ch3.setOption({
            ...th,
            title: { text: "全A实时涨跌幅分布（今日 vs 昨日）", subtext: subText, left: 0, top: 0, textStyle: { fontSize: 13, fontWeight: 700 }, subtextStyle: { fontSize: 11, color: "#64748b" } },
            legend: hasPrevDist ? { data: ["今日家数", "昨日家数"], right: 0, top: 4, itemWidth: 12, itemHeight: 8 } : undefined,
            grid: { left: 48, right: 20, top: 68, bottom: 32 },
            xAxis: { type: "category", data: dist.map(x => x.range), axisLabel: { fontSize: 11 } },
            yAxis: { type: "value" },
            series: distSeries,
        }, true);
    }
}

export function renderIntradayThemes(d) {
    const th = d.themes || {};
    const noteEl = document.getElementById("intradayThemeNote");
    if (noteEl && th.prev_theme_note) noteEl.textContent = th.prev_theme_note;

    const grid = document.getElementById("intradayMainAttackGrid");
    const attacks = th.main_attack || [];
    attacks.forEach(a => {
        rememberStockList(a.role_cards);
        rememberStockList(a.more_cards);
        rememberStockList(a.candidates);
    });
    if (grid) {
        grid.innerHTML = attacks.length
            ? attacks.map((a, i) => renderRichThemeCard(a, i, { prefix: "intraday_th", expandedSet: expandedRichThemeKeys })).join("")
            : `<div class="report-empty">当前无明显主力净流入与大资金放量共振的主攻方向（盘面分散或弱势轮动）</div>`;
    }

    const prevTrackEl = document.getElementById("intradayPrevHotTrack");
    if (prevTrackEl) {
        const track = th.prev_hot_tracking || [];
        prevTrackEl.innerHTML = track.length ? `
            <div class="intraday-track-title">昨日热点今日持续性追踪：</div>
            <div class="intraday-track-chips">
                ${track.map(t => `<span class="intraday-track-chip status-${escapeHtml(t.status)}">
                    <b>${escapeHtml(t.name)}</b>
                    ${t.today_pct != null ? rptPct(t.today_pct) : "<span>—</span>"}
                    <em>${escapeHtml(t.status)}</em>
                </span>`).join("")}
            </div>
        ` : "";
    }

    renderIntradayThemeTable(d);
}

export function renderIntradayThemeTable(d) {
    const tbl = document.getElementById("intradayThemeTable");
    if (!tbl || !d) return;
    const th = d.themes || {};
    const ztCmp = (d.limits || {}).zt_theme_compare || [];

    if (intradayThemeTab === "zt_themes") {
        tbl.innerHTML = `<table class="report-table">
            <thead><tr><th>涨停行业</th><th>今日涨停数</th><th>昨日涨停数</th><th>变化 Δ</th><th>持续性状态</th></tr></thead>
            <tbody>${ztCmp.map(r => `<tr>
                <td><strong>${escapeHtml(r.name)}</strong></td>
                <td>${r.today_zt}只</td>
                <td>${r.prev_zt}只</td>
                <td><span class="rpt-pct ${rptTone(r.delta)}">${r.delta > 0 ? "+" + r.delta : r.delta}只</span></td>
                <td><span class="intraday-cont-tag">${escapeHtml(r.status)}</span></td>
            </tr>`).join("") || "<tr><td colspan=5>暂无涨停行业对比</td></tr>"}</tbody>
        </table>`;
        return;
    }

    const renderBoardTable = (rows, emptyMsg) => `<table class="report-table">
        <thead><tr><th>板块/题材</th><th>类别</th><th>涨跌幅</th><th>主力净流入</th><th>近5日净流入</th><th>净占比</th><th>领涨股</th><th>涨停数</th><th>持续性</th></tr></thead>
        <tbody>${(rows || []).slice(0, 15).map(r => `<tr>
            <td><strong>${escapeHtml(r.name)}</strong></td>
            <td>${escapeHtml(r.kind || "")}</td>
            <td>${rptPct(r.pct)}</td>
            <td><span class="rpt-pct ${rptTone(r.net_yi)}">${fmtSigned(r.net_yi, 2, "亿")}</span></td>
            <td>${r.net_d5_yi != null ? `<span class="rpt-pct ${rptTone(r.net_d5_yi)}">${fmtSigned(r.net_d5_yi, 1, "亿")}</span>` : "—"}</td>
            <td>${rptPct(r.net_ratio_pct)}</td>
            <td>${escapeHtml(r.leader_name || "—")} ${rptPct(r.leader_pct)}</td>
            <td>${r.zt_count ?? 0}</td>
            <td><span class="intraday-cont-tag">${escapeHtml(r.continuity_tag || "—")}</span></td>
        </tr>`).join("") || `<tr><td colspan=9>${escapeHtml(emptyMsg)}</td></tr>`}</tbody>
    </table>`;

    if (intradayThemeTab === "concept_inflow") {
        tbl.innerHTML = renderBoardTable(th.concept_inflow, "暂无概念资金净流入数据");
    } else if (intradayThemeTab === "concept_hot") {
        tbl.innerHTML = renderBoardTable(th.concept_hot, "暂无盘中热点概念数据");
    } else {
        const inflow = renderBoardTable(th.industry_inflow, "暂无行业净流入数据");
        const outflowRows = (th.industry_outflow || []).slice(0, 10);
        const outflow = `<h4 class="intraday-sub-h">主力资金净流出重灾区（行业 Top 10）</h4>` + renderBoardTable(outflowRows, "暂无行业净流出数据");
        tbl.innerHTML = inflow + outflow;
    }
}

export function renderIntradayEcology(d) {
    const lt = (d.limits || {}).today || {};
    const lp = (d.limits || {}).prev || {};
    const ladCmp = (d.limits || {}).ladder_compare || [];
    const ladderEl = document.getElementById("intradayLadderPanel");
    if (ladderEl) {
        const isPrev = intradayLadderViewMode === "prev";
        const activeLim = isPrev ? lp : lt;
        const ladders = activeLim.ladder || [];
        const maxStocks = (activeLim.max_board_stocks || []).map(s => `${s.name}(${s.industry || ""})`).join("、");
        const cmpBarHtml = ladCmp.length ? `
            <div class="ladder-cmp-strip">
                <span class="ladder-cmp-title">📊 今/昨阶梯数对照：</span>
                ${ladCmp.slice(0, 6).map(x => `
                    <span class="ladder-cmp-chip">
                        <b>${x.board}板</b>
                        <span class="rpt-pct up">${x.today_count}</span><small class="muted">vs昨${x.prev_count}</small>
                    </span>`).join("")}
            </div>` : "";
        ladderEl.innerHTML = `
            <div class="ladder-panel-head">
                <div>
                    <h3>🪜 连板梯队（今 ${lt.max_board ?? "—"}板 vs 昨 ${lp.max_board ?? "—"}板）</h3>
                    <small class="muted">${activeLim.max_board ? `最高 ${activeLim.max_board}板：${escapeHtml(maxStocks || "—")}` : "当前暂无更高连板"} · 今连板 ${lt.continuous ?? "—"}只 / 昨 ${lp.continuous ?? "—"}只</small>
                </div>
                <div class="ladder-mode-tabs">
                    <button type="button" class="ladder-mode-btn${!isPrev ? " active" : ""}" data-ladder-mode="today">今日(${lt.limit_up ?? 0})</button>
                    <button type="button" class="ladder-mode-btn${isPrev ? " active" : ""}" data-ladder-mode="prev">昨日(${lp.limit_up ?? "—"})</button>
                </div>
            </div>
            ${cmpBarHtml}
            ${ladders.length ? ladders.map(g => `
                <div class="ladder-group">
                    <div class="ladder-h">${g.board}板 · ${g.count ?? g.stocks.length}只</div>
                    <div class="ladder-stocks">
                        ${(g.stocks || []).map(s => `<span class="ladder-chip" title="首封 ${escapeHtml(s.seal_time || "--")} · 封单 ${rptNum(s.fund_yi, 2)}亿 · ${escapeHtml(s.industry || "")}">
                            ${escapeHtml(s.name)} ${rptPct(s.pct)}
                            <small>${escapeHtml(s.seal_time || "")}</small>
                        </span>`).join("")}
                    </div>
                </div>
            `).join("") : `<p class='report-empty'>${isPrev ? "昨日连板梯队明细暂未存档" : "当前暂无涨停封板梯队"}</p>`}
        `;
    }

    const premEl = document.getElementById("intradayPremiumPanel");
    if (premEl) {
        const winners = lt.yzt_winners || [];
        const losers = lt.yzt_losers || [];
        const dtList = lt.dt_list || [];
        const zbList = lt.zb_list || [];
        const cmpPairs = [
            { k: "昨涨停均涨", t: lt.prev_zt_avg_pct != null ? fmtSigned(lt.prev_zt_avg_pct, 2, "%") : "—", p: lp.prev_zt_avg_pct != null ? fmtSigned(lp.prev_zt_avg_pct, 2, "%") : "—" },
            { k: "红盘率", t: lt.prev_zt_up_ratio != null ? `${rptNum(lt.prev_zt_up_ratio, 1)}%` : "—", p: lp.prev_zt_up_ratio != null ? `${rptNum(lp.prev_zt_up_ratio, 1)}%` : "—" },
            { k: "昨连板均涨", t: lt.prev_lianban_avg_pct != null ? fmtSigned(lt.prev_lianban_avg_pct, 2, "%") : "—", p: lp.prev_lianban_avg_pct != null ? fmtSigned(lp.prev_lianban_avg_pct, 2, "%") : "—" },
            { k: "大面率(≤-5%)", t: lt.big_loss_rate != null ? `${rptNum(lt.big_loss_rate, 1)}%` : "—", p: lp.big_loss_rate != null ? `${rptNum(lp.big_loss_rate, 1)}%` : "—" },
            { k: "跌停家数", t: `${lt.limit_down ?? "—"}只`, p: `${lp.limit_down ?? "—"}只` },
            { k: "炸板 / 封板率", t: `${lt.broken ?? "—"}炸 (${rptNum(lt.seal_rate, 0)}%)`, p: `${lp.broken ?? "—"}炸 (${rptNum(lp.seal_rate, 0)}%)` },
        ];
        premEl.innerHTML = `
            <h3>💰 昨日涨停今日盈亏两极（今 vs 昨接力对照）</h3>
            <div class="eco-prev-cmp-grid">
                ${cmpPairs.map(m => `
                    <div class="eco-cmp-cell">
                        <span class="eco-cmp-lbl">${escapeHtml(m.k)}</span>
                        <div class="eco-cmp-vals"><b>${escapeHtml(m.t)}</b> <small class="muted">昨 ${escapeHtml(m.p)}</small></div>
                    </div>`).join("")}
            </div>
            <div class="intraday-polar-grid">
                <div>
                    <h4>大肉榜 Top 6</h4>
                    <ul class="report-mini-list">${winners.slice(0, 6).map(s =>
            `<li><span>${escapeHtml(s.name)} <small>(${s.ylbc}板)</small></span>${rptPct(s.pct)}</li>`).join("") || "<li>暂无</li>"}</ul>
                </div>
                <div>
                    <h4>大面 / 核按钮榜 Top 6</h4>
                    <ul class="report-mini-list">${losers.slice(0, 6).map(s =>
                `<li><span>${escapeHtml(s.name)} <small>(${s.ylbc}板)</small></span>${rptPct(s.pct)}</li>`).join("") || "<li>暂无</li>"}</ul>
                </div>
            </div>
            <div class="intraday-polar-grid" style="margin-top:14px">
                <div>
                    <h4>跌停风险样本（今 ${lt.limit_down ?? 0}只 vs 昨 ${lp.limit_down ?? "—"}只）</h4>
                    <ul class="report-mini-list">${dtList.slice(0, 6).map(s =>
                    `<li><span>${escapeHtml(s.name)} <small>${escapeHtml(s.industry || "")}</small></span>${rptPct(s.pct)}</li>`).join("") || "<li>今日无跌停</li>"}</ul>
                </div>
                <div>
                    <h4>炸板样本（今 ${lt.broken ?? 0}只 vs 昨 ${lp.broken ?? "—"}只）</h4>
                    <ul class="report-mini-list">${zbList.slice(0, 6).map(s =>
                        `<li><span>${escapeHtml(s.name)} <small>炸${s.open_times}次</small></span>${rptPct(s.pct)}</li>`).join("") || "<li>今日无炸板</li>"}</ul>
                </div>
            </div>
        `;
    }
}

function bindIntradayEvents() {
    document.getElementById("intradayRefreshBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try { await loadIntradaySentiment({ force: true }); } finally { btn.classList.remove("is-loading"); }
    });

    document.getElementById("intradayWorkspace")?.addEventListener("click", (e) => {
        const ladBtn = e.target.closest("[data-ladder-mode]");
        if (ladBtn) {
            intradayLadderViewMode = ladBtn.dataset.ladderMode || "today";
            if (store.intradayData) renderIntradayEcology(store.intradayData);
            return;
        }
        const findIntradayStockName = (btn, code) => {
            const fromData = btn?.dataset?.stockName || "";
            if (fromData) return fromData;
            const cardName = btn?.closest?.(".rc-stock-mini")?.querySelector?.(".rc-st-name")?.textContent?.trim();
            if (cardName) return cardName;
            const btnText = btn?.textContent?.trim();
            if (btnText && btnText !== "👁" && btnText !== code && !/^\d{6}$/.test(btnText)) return btnText;
            return resolveStockName(code);
        };
        const peekBtn = e.target.closest("[data-peek-stock]");
        if (peekBtn?.dataset.peekStock) {
            const c = peekBtn.dataset.peekStock;
            openStockQuickView(c, { name: findIntradayStockName(peekBtn, c) });
            return;
        }
        const stBtn = e.target.closest("[data-jump-stock]");
        if (stBtn) {
            const code = stBtn.dataset.jumpStock;
            if (code) navigateToStock(code, { name: findIntradayStockName(stBtn, code) });
            return;
        }
        const moreBtn = e.target.closest("[data-toggle-more-theme]");
        if (moreBtn) {
            const k = moreBtn.dataset.toggleMoreTheme || "";
            if (k) {
                if (expandedRichThemeKeys.has(k)) expandedRichThemeKeys.delete(k);
                else expandedRichThemeKeys.add(k);
                if (store.intradayData) renderIntradayThemes(store.intradayData);
            }
            return;
        }
        if (e.target.closest("[data-goto-volume-pulse]")) {
            navigateToMacroSubView("volume_pulse");
            if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
        }
    });

    document.getElementById("intradayThemeTabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-theme-tab]");
        if (!btn) return;
        document.querySelectorAll("#intradayThemeTabs [data-theme-tab]").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        intradayThemeTab = btn.dataset.themeTab || "concept_inflow";
        renderIntradayThemeTable(store.intradayData);
    });

    document.getElementById("intradayCoreFlowHero")?.addEventListener("click", async (e) => {
        const btn = e.target.closest("[data-sync-em-history]");
        if (!btn || btn.disabled) return;
        const origText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "⏳ 正在探测东财节点...";
        try {
            const res = await fetch("/api/market/sync-em-history", { method: "POST" });
            const js = await res.json();
            const d = js?.data || {};
            await loadIntradayCoreFlow(store.selectedDate || null, null, true);
            const tipEl = document.getElementById("cfSyncStatusText");
            if (tipEl) {
                tipEl.textContent = d.synced
                    ? `✅ 已同步东财历史 ${d.total ?? d.count ?? ""} 日 (${d.host || "OK"})`
                    : `⚠️ 东财远端节点暂未连通（${d.reason || "网络断连"}），已展示全部本地历史存档`;
            }
        } catch (err) {
            btn.textContent = origText;
            btn.disabled = false;
            const tipEl = document.getElementById("cfSyncStatusText");
            if (tipEl) tipEl.textContent = `⚠️ 补拉请求异常: ${err?.message || "network error"}`;
        }
    });
}

export function mount(rootEl) {
    if (mountedEl) return mountedEl;
    const tmp = document.createElement("div");
    tmp.innerHTML = intradayTemplate.trim();
    mountedEl = tmp.firstElementChild;
    mountedEl.style.display = "none";
    rootEl.appendChild(mountedEl);

    bindIntradayEvents();

    registerWorkspace("intraday", () => {
        if (store.selectedDate) return;
        const auto = document.getElementById("intradayAutoRefreshToggle");
        if (auto && !auto.checked) return;
        loadIntradaySentiment({ silent: true });
    }, 45000, "intraday:poll");

    // SSE 实时推送接力：分频道独立静默秒更，互不牵连
    const autoEnabled = () => {
        const auto = document.getElementById("intradayAutoRefreshToggle");
        return !auto || auto.checked;
    };
    subscribeChannel("intraday", () => {
        if (store.activeTab !== "intraday" || store.selectedDate || !autoEnabled()) return;
        loadIntradaySentiment({ silent: true, skipSub: true });
    });
    subscribeChannel("core_flow", () => {
        if (store.activeTab !== "intraday" || store.selectedDate || !autoEnabled()) return;
        loadIntradayCoreFlow(null, null, false, { silent: true });
    });
    subscribeChannel("org_leaderboard", () => {
        if (store.activeTab !== "intraday" || store.selectedDate || !autoEnabled()) return;
        loadIntradayOrgLeaderboard(null, null, false, { silent: true });
    });

    return mountedEl;
}

export function onEnter(opts = {}) {
    const targetDate = opts?.date !== undefined ? opts.date : store.selectedDate;
    if (targetDate) {
        loadIntradaySentiment({ date: targetDate });
    } else if (store.intradayData && !store.intradayData.is_replay && store.intradayData.phase !== "replay") {
        // 已有实时快照直接保持瞬出，静默刷新三路接口（仅在数据变化时重绘）
        loadIntradaySentiment({ silent: true });
    } else {
        loadIntradaySentiment({ date: null });
    }
    setTimeout(() => resizeIntradayCharts(), 120);
}

export function onDateChange(date) {
    loadIntradaySentiment({ date });
}

export function onLeave() {
    intradayGuard.abort();
    coreFlowGuard.abort();
    orgLbGuard.abort();
}

export async function loadIntradayCoreFlow(dateStr = null, _reqId = null, force = false, opts = {}) {
    const silent = !!opts.silent;
    const { token, signal } = coreFlowGuard.next();
    try {
        const qs = new URLSearchParams();
        if (dateStr) qs.set("date", dateStr);
        if (force) qs.set("force", "true");
        const q = qs.toString();
        const res = await fetch(`/api/market/core-flow${q ? `?${q}` : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!coreFlowGuard.isLatest(token)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (js?.status === "success" && js.data) {
            const sig = `${js.data.trade_date || ""}|${js.data.realtime_time || ""}|${js.data.ths_flow?.total_net_yi ?? js.data.main_net_yi ?? ""}|${js.data.sample_count ?? ""}`;
            if (!silent || sig !== lastCoreFlowSig) {
                lastCoreFlowSig = sig;
                renderIntradayCoreFlow(js.data);
            }
        }
    } catch (err) {
        if (isAbortError(err)) return;
        console.warn("Core market flow load failed:", err);
    }
}

export function renderIntradayCoreFlow(cf) {
    const sumEl = document.getElementById("intradayCoreFlowSummary");
    const heroEl = document.getElementById("intradayCoreFlowHero");
    const inEl = document.getElementById("intradayCoreInflowTable");
    const outEl = document.getElementById("intradayCoreOutflowTable");
    if (!heroEl || !inEl || !outEl) return;

    if (!cf || !cf.available) {
        if (sumEl) sumEl.textContent = cf?.reason || "暂无核心主战场资金流数据";
        heroEl.innerHTML = `<div class="report-empty">${escapeHtml(cf?.reason || "暂无核心 240 股分档主力资金汇总数据")}</div>`;
        inEl.innerHTML = `<div class="report-empty">暂无主战场净流入数据</div>`;
        outEl.innerHTML = `<div class="report-empty">暂无主战场净流出数据</div>`;
        return;
    }

    const ths = cf.ths_flow && cf.ths_flow.available ? cf.ths_flow : null;
    const netYi = Number(ths ? ths.total_net_yi : (cf.main_net_yi || 0));
    const superYi = Number(cf.super_net_yi || 0);
    const medWan = Number(cf.median_main_wan || 0);
    const medTxt = Math.abs(medWan) >= 10000 ? `${medWan >= 0 ? "+" : ""}${(medWan / 10000).toFixed(2)}亿` : `${medWan >= 0 ? "+" : ""}${medWan.toFixed(0)}万`;
    const breadth = Number(cf.inflow_breadth_pct || 0);
    const shape = cf.intraday_shape || {};
    const series = cf.daily_series || [];

    if (sumEl) {
        const modePrefix = cf.is_realtime
            ? `⚡ 盘中实时 ${escapeHtml(cf.trade_date || "--")} (${escapeHtml(cf.realtime_time || "--")})`
            : `统计日 ${escapeHtml(cf.trade_date || "--")}`;
        const scopeTxt = ths
            ? `同花顺 ${ths.total_industries || 90} 行业 / ${ths.total_stocks || 0} 股 · 全A净额 <b class="${netYi >= 0 ? "rpt-pct up" : "rpt-pct down"}">${netYi >= 0 ? "+" : ""}${netYi.toFixed(2)}亿</b>`
            : `热门样本 ${cf.sample_count || 0} 只 · 成交 ${cf.total_amt_yi != null ? Number(cf.total_amt_yi).toFixed(0) : "—"} 亿`;
        sumEl.innerHTML = `${modePrefix} · ${scopeTxt} · <b>${escapeHtml(cf.market_state_label || "—")}</b>`;
    }

    const ledger = Array.isArray(cf.history_ledger) ? cf.history_ledger : [];
    const emFlow = cf.em_flow && (cf.em_flow.available || cf.em_flow.main_yi != null || cf.em_flow.total_net_yi != null) ? cf.em_flow : null;
    const emNetYi = emFlow ? Number(emFlow.total_net_yi ?? emFlow.main_yi ?? 0) : 0;

    const stripHtml = series.length ? `
        <div class="core-flow-10d-wrap">
            <div class="core-flow-10d-head">
                <div class="core-flow-10d-title">近 ${series.length} 个交易日资金节奏（已存档日用同花顺/东财全A真实净流入，未存档日列 240 股广度 · 红入/绿出）：</div>
                <div>
                    <small id="cfSyncStatusText" class="muted" style="margin-right:6px"></small>
                    <button type="button" class="btn-secondary cf-sync-btn" data-sync-em-history>🔄 补拉东财历史</button>
                </div>
            </div>
            <div class="core-flow-10d-strip">
                ${series.map(pt => {
                    const isThsPt = pt.net_source === "ths_full" && pt.ths_net_yi != null;
                    const isEmPt = !isThsPt && pt.net_source === "em_full" && pt.em_net_yi != null;
                    if (isThsPt || isEmPt) {
                        const v = Number(isThsPt ? pt.ths_net_yi : pt.em_net_yi);
                        const cls = v >= 100 ? "cf-hot-up" : (v >= 0 ? "cf-up" : (v <= -100 ? "cf-hot-down" : "cf-down"));
                        const srcTxt = isThsPt ? "同花顺全A" : "东财沪深";
                        return `
                            <div class="core-flow-day-chip ${cls}" title="日期 ${escapeHtml(pt.date || "")}｜口径:${srcTxt} ${v >= 0 ? "+" : ""}${v.toFixed(2)}亿｜均涨 ${pt.avg_change_pct != null ? pt.avg_change_pct + "%" : "--"}｜240股 ${pt.inflow_count ?? 0}/${pt.outflow_count ?? 0}">
                                <span class="cf-d">${escapeHtml(String(pt.date || "").slice(5))}</span>
                                <b class="cf-v">${v >= 0 ? "+" : ""}${v.toFixed(0)}亿</b>
                                <small class="cf-b">${srcTxt}</small>
                            </div>
                        `;
                    }
                    const inCnt = Number(pt.inflow_count || 0);
                    const outCnt = Number(pt.outflow_count || 0);
                    const avgChg = pt.avg_change_pct != null ? Number(pt.avg_change_pct) : null;
                    const isUpBias = avgChg != null ? (avgChg >= 0 && inCnt >= outCnt) : (inCnt >= outCnt);
                    const cls = isUpBias ? "cf-up" : "cf-down";
                    const mainTxt = avgChg != null ? `${avgChg >= 0 ? "+" : ""}${avgChg.toFixed(2)}%` : `${inCnt}/${outCnt}`;
                    return `
                        <div class="core-flow-day-chip ${cls}" title="日期 ${escapeHtml(pt.date || "")}｜未存档全A，暂以热门240股广度与均值涨跌替代｜240股流入${inCnt}/流出${outCnt}｜均涨 ${avgChg != null ? avgChg.toFixed(2) + "%" : "--"}">
                            <span class="cf-d">${escapeHtml(String(pt.date || "").slice(5))}</span>
                            <b class="cf-v">${mainTxt}</b>
                            <small class="cf-b">未存档(${inCnt}/${outCnt})</small>
                        </div>
                    `;
                }).join("")}
            </div>
        </div>
    ` : `
        <div class="core-flow-10d-wrap">
            <div class="core-flow-10d-head">
                <div class="core-flow-10d-title">大盘资金历史档案</div>
                <div>
                    <small id="cfSyncStatusText" class="muted" style="margin-right:6px"></small>
                    <button type="button" class="btn-secondary cf-sync-btn" data-sync-em-history>🔄 补拉东财历史</button>
                </div>
            </div>
        </div>
    `;

    const ledgerHtml = ledger.length ? `
        <div class="core-flow-10d-wrap">
            <div class="core-flow-10d-title">📅 收盘大盘主力资金永久台账（共 ${ledger.length} 个已存档交易日 · 同花顺盘后自动锁定 + 东财历史融合）：</div>
            <div class="core-flow-hist-scroll">
                <table class="report-table core-flow-hist-table">
                    <thead>
                        <tr><th>交易日</th><th>数据口径与锁定状态</th><th>全A主力净流入</th><th>流入/流出或超大单</th><th>行业多空 / 领流领出</th><th>存档时间</th></tr>
                    </thead>
                    <tbody>
                        ${ledger.map(row => {
                            const rowNet = Number(row.total_net_yi || 0);
                            const isThsRow = row.net_source === "ths_full";
                            const tagCls = isThsRow ? (row.is_final_close ? "is-locked" : "") : "is-em";
                            const tagTxt = isThsRow
                                ? (row.is_final_close ? "🔒 同花顺收盘" : "⚡ 同花顺盘中")
                                : "📦 东财沪深";
                            const detailCol = isThsRow
                                ? (row.total_in_yi != null ? `${Number(row.total_in_yi).toFixed(0)} / ${Number(row.total_out_yi || 0).toFixed(0)}亿` : "—")
                                : (row.super_yi != null ? `超大单 ${Number(row.super_yi) >= 0 ? "+" : ""}${Number(row.super_yi).toFixed(2)}亿` : "—");
                            const leaderCol = isThsRow
                                ? `${row.inflow_industries ?? "—"}/${row.outflow_industries ?? "—"}行业${row.top_in_name ? ` · 领入 ${escapeHtml(row.top_in_name)}` : ""}${row.top_out_name ? ` / 领出 ${escapeHtml(row.top_out_name)}` : ""}`
                                : (row.note ? escapeHtml(row.note) : "沪深两市主力净额");
                            const rawTs = row.closed_at ? String(row.closed_at) : "";
                            const tsTxt = rawTs
                                ? escapeHtml(/^\d{4}-\d{2}-\d{2}/.test(rawTs) ? rawTs.slice(5, 16) : rawTs)
                                : (row.is_final_close ? "已定格" : "实时");
                            return `
                                <tr>
                                    <td><strong>${escapeHtml(row.trade_date || "")}</strong></td>
                                    <td><span class="cf-lock-tag ${tagCls}">${tagTxt}</span></td>
                                    <td class="rpt-pct ${rowNet >= 0 ? "up" : "down"}"><b>${rowNet >= 0 ? "+" : ""}${rowNet.toFixed(2)}亿</b></td>
                                    <td>${detailCol}</td>
                                    <td>${leaderCol}</td>
                                    <td><small class="muted">${tsTxt}</small></td>
                                </tr>
                            `;
                        }).join("")}
                    </tbody>
                </table>
            </div>
        </div>
    ` : "";

    const hasSampleBreadth = Number(cf.sample_count || 0) > 0;
    const breadthHtml = hasSampleBreadth
        ? `<span class="rpt-pct up">${cf.inflow_count || 0}</span> / <span class="rpt-pct down">${cf.outflow_count || 0}</span> (${breadth.toFixed(1)}%)`
        : `<span class="muted">—</span>`;
    const kpisHtml = ths ? `
        <div class="cf-kpi"><span>全A主力净流入 (同花顺)</span><b class="rpt-pct ${netYi >= 0 ? "up" : "down"}">${netYi >= 0 ? "+" : ""}${netYi.toFixed(2)}亿</b></div>
        <div class="cf-kpi"><span>全A总流入 / 总流出</span><b>${Number(ths.total_in_yi || 0).toFixed(0)} / ${Number(ths.total_out_yi || 0).toFixed(0)}亿</b></div>
        <div class="cf-kpi"><span>行业流入 / 流出家数</span><b><span class="rpt-pct up">${ths.inflow_industries || 0}</span> / <span class="rpt-pct down">${ths.outflow_industries || 0}</span> (${ths.total_industries || 90}行业)</b></div>
        <div class="cf-kpi"><span>热门240股流入广度</span><b>${breadthHtml}</b></div>
        <div class="cf-kpi"><span>核心股均值涨跌</span><b class="rpt-pct ${Number(cf.avg_change_pct || 0) >= 0 ? "up" : "down"}">${cf.avg_change_pct != null ? `${Number(cf.avg_change_pct) >= 0 ? "+" : ""}${Number(cf.avg_change_pct).toFixed(2)}%` : "—"}</b></div>
    ` : (emFlow ? `
        <div class="cf-kpi"><span>沪深主力净流入 (东财)</span><b class="rpt-pct ${emNetYi >= 0 ? "up" : "down"}">${emNetYi >= 0 ? "+" : ""}${emNetYi.toFixed(2)}亿</b></div>
        <div class="cf-kpi"><span>超大单净流入 (东财)</span><b class="rpt-pct ${Number(emFlow.super_yi || 0) >= 0 ? "up" : "down"}">${Number(emFlow.super_yi || 0) >= 0 ? "+" : ""}${Number(emFlow.super_yi || 0).toFixed(2)}亿</b></div>
        <div class="cf-kpi"><span>热门240股流入广度</span><b>${breadthHtml}</b></div>
        <div class="cf-kpi"><span>样本均值涨跌</span><b class="rpt-pct ${Number(cf.avg_change_pct || 0) >= 0 ? "up" : "down"}">${cf.avg_change_pct != null ? `${Number(cf.avg_change_pct) >= 0 ? "+" : ""}${Number(cf.avg_change_pct).toFixed(2)}%` : "—"}</b></div>
        <div class="cf-kpi"><span>存档状态</span><b>📦 东财历史存档</b></div>
    ` : `
        <div class="cf-kpi"><span>热门240股净额 (辅助)</span><b class="rpt-pct ${netYi >= 0 ? "up" : "down"}">${netYi >= 0 ? "+" : ""}${netYi.toFixed(1)}亿</b></div>
        <div class="cf-kpi"><span>超大单净额 (热门股)</span><b class="rpt-pct ${superYi >= 0 ? "up" : "down"}">${superYi >= 0 ? "+" : ""}${superYi.toFixed(1)}亿</b></div>
        <div class="cf-kpi"><span>单股主力中位数</span><b class="rpt-pct ${medWan >= 0 ? "up" : "down"}">${medTxt}</b></div>
        <div class="cf-kpi"><span>流入 / 流出家数</span><b><span class="rpt-pct up">${cf.inflow_count || 0}</span> / <span class="rpt-pct down">${cf.outflow_count || 0}</span> (${breadth.toFixed(1)}%)</b></div>
        <div class="cf-kpi"><span>样本均值涨跌</span><b class="rpt-pct ${Number(cf.avg_change_pct || 0) >= 0 ? "up" : "down"}">${cf.avg_change_pct != null ? `${Number(cf.avg_change_pct) >= 0 ? "+" : ""}${Number(cf.avg_change_pct).toFixed(2)}%` : "—"}</b></div>
    `);

    const topRightStatus = cf.is_replay
        ? "⏪ 历史严格截断回放"
        : (cf.is_realtime
            ? `⚡ 盘中实时抓取 (${escapeHtml(cf.realtime_time || "最新")})`
            : (ths?.is_final_close
                ? `🔒 收盘已锁定 (${escapeHtml(ths.closed_at || cf.trade_date || "")})`
                : "📊 盘后收盘聚合"));

    heroEl.innerHTML = `
        <div class="core-flow-banner level-${escapeHtml(cf.market_alert_level || "neutral")}">
            <div class="core-flow-banner-top">
                <span class="core-flow-badge">${escapeHtml(cf.market_state_label || "资金分析")}</span>
                ${shape.available ? `<span class="core-flow-shape ${shape.slope_45_exit ? "is-exit" : (shape.slope_45_rally ? "is-rally" : "")}">${escapeHtml(shape.shape_label || "")}</span>` : ""}
                <small class="muted">${topRightStatus}</small>
            </div>
            <p class="core-flow-headline">${escapeHtml(cf.headline || "")}</p>
            <div class="core-flow-kpis">${kpisHtml}</div>
            ${stripHtml}
            ${ledgerHtml}
        </div>
    `;

    const renderIndTable = (rows, isIn) => {
        if (!rows || !rows.length) return "";
        return `
            <div class="intraday-panel-head">
                <strong>${isIn ? "🟢 全A行业主力净流入 TOP8（同花顺）" : "🚨 全A行业主力大幅出逃 TOP8（同花顺）"}</strong>
                <small>${isIn ? "全市场90行业净流入居前" : "全市场90行业净流出居前"}</small>
            </div>
            <table class="report-table">
                <thead>
                    <tr><th>行业板块</th><th>涨跌幅</th><th>主力净额</th><th>流出 / 流入</th></tr>
                </thead>
                <tbody>
                    ${rows.map(r => {
                        const chg = r.change_pct;
                        const netYiRow = Number(r.net_yi || 0);
                        return `
                            <tr>
                                <td><strong>${escapeHtml(r.name || "")}</strong> <small class="muted">${r.stock_count || 0}股</small></td>
                                <td class="rpt-pct ${chg != null ? (chg >= 0 ? "up" : "down") : ""}">${chg != null ? `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%` : "—"}</td>
                                <td class="rpt-pct ${netYiRow >= 0 ? "up" : "down"}"><b>${netYiRow >= 0 ? "+" : ""}${netYiRow.toFixed(2)}亿</b></td>
                                <td>${Number(r.out_yi || 0).toFixed(1)} / ${Number(r.in_yi || 0).toFixed(1)}亿</td>
                            </tr>
                        `;
                    }).join("")}
                </tbody>
            </table>
        `;
    };

    const renderCoreTable = (rows, isIn) => {
        if (!rows || !rows.length) {
            return `<div class="report-empty">${isIn ? "暂无主战场流入排行" : "暂无主战场出逃排行"}</div>`;
        }
        return `
            <div class="intraday-panel-head" ${ths ? 'style="margin-top:14px"' : ""}>
                <strong>${isIn ? "🔥 活跃热门个股扫货 TOP8（辅助）" : "⚠️ 活跃热门个股流出 TOP8（辅助）"}</strong>
                <small>${isIn ? "前240热门成交股净流入前8" : "前240热门成交股净流出前8"}</small>
            </div>
            <table class="report-table">
                <thead>
                    <tr><th>标的</th><th>涨跌幅</th><th>主力净额</th><th>当日成交</th></tr>
                </thead>
                <tbody>
                    ${rows.map(r => {
                        const chg = r.change_pct;
                        const netW = Number(r.main_net_wan || 0);
                        const netTxt = Math.abs(netW) >= 10000 ? `${netW >= 0 ? "+" : ""}${(netW / 10000).toFixed(2)}亿` : `${netW >= 0 ? "+" : ""}${netW.toFixed(0)}万`;
                        return `
                            <tr>
                                <td>
                                    <button type="button" class="link-stock-btn" data-jump-stock="${escapeHtml(r.code || "")}">${escapeHtml(r.name || r.code)}</button>
                                    <small class="mono-code">${escapeHtml(r.code || "")}</small>
                                </td>
                                <td class="rpt-pct ${chg != null ? (chg >= 0 ? "up" : "down") : ""}">${chg != null ? `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%` : "—"}</td>
                                <td class="rpt-pct ${netW >= 0 ? "up" : "down"}"><b>${netTxt}</b></td>
                                <td>${r.total_amt_yi != null ? `${Number(r.total_amt_yi).toFixed(1)}亿` : "—"}</td>
                            </tr>
                        `;
                    }).join("")}
                </tbody>
            </table>
        `;
    };

    const indInHtml = ths ? renderIndTable(ths.top_inflow_industries, true) : "";
    const indOutHtml = ths ? renderIndTable(ths.top_outflow_industries, false) : "";
    rememberStockList(cf.top_inflow);
    rememberStockList(cf.top_outflow);
    inEl.innerHTML = indInHtml + renderCoreTable(cf.top_inflow, true);
    outEl.innerHTML = indOutHtml + renderCoreTable(cf.top_outflow, false);
}

export async function loadIntradayOrgLeaderboard(dateStr = null, _reqId = null, force = false, opts = {}) {
    const silent = !!opts.silent;
    const { token, signal } = orgLbGuard.next();
    try {
        const qs = new URLSearchParams();
        if (dateStr) qs.set("date", dateStr);
        if (force) qs.set("force", "true");
        const q = qs.toString();
        const res = await fetch(`/api/market/org-leaderboard${q ? `?${q}` : ""}`, signal ? { signal } : {});
        const js = await res.json();
        if (!orgLbGuard.isLatest(token)) return;
        if ((store.selectedDate || null) !== (dateStr || null)) return;
        if (js?.status === "success" && js.data) {
            const sig = `${js.data.trade_date || ""}|${js.data.total_org_net_yi ?? ""}|${js.data.buy_count ?? ""}|${js.data.sell_count ?? ""}`;
            if (!silent || sig !== lastOrgLbSig) {
                lastOrgLbSig = sig;
                renderIntradayOrgLeaderboard(js.data);
            }
        }
    } catch (err) {
        if (isAbortError(err)) return;
        console.warn("Org leaderboard load failed:", err);
    }
}

export function renderIntradayOrgLeaderboard(lb) {
    const sumEl = document.getElementById("intradayOrgSummary");
    const buyEl = document.getElementById("intradayOrgBuyTable");
    const sellEl = document.getElementById("intradayOrgSellTable");
    if (!buyEl || !sellEl) return;

    if (!lb || !lb.available) {
        if (sumEl) sumEl.textContent = lb?.reason || "暂无龙虎榜机构席位披露数据";
        buyEl.innerHTML = `<div class="report-empty">暂无机构净买入数据</div>`;
        sellEl.innerHTML = `<div class="report-empty">暂无机构净卖出数据</div>`;
        return;
    }

    const netYi = Number(lb.total_org_net_yi || 0);
    const hasSd = lb.single_day_org_net_yi != null;
    const sdYi = Number(lb.single_day_org_net_yi || 0);
    if (sumEl) {
        const sdHtml = hasSd
            ? `纯单日异动 <b class="${sdYi >= 0 ? "rpt-pct up" : "rpt-pct down"}">${sdYi >= 0 ? "+" : ""}${sdYi.toFixed(2)}亿</b>(${lb.single_day_buy_count || 0}买/${lb.single_day_sell_count || 0}卖) · `
            : "";
        sumEl.innerHTML = `披露日 ${escapeHtml(lb.trade_date || "--")} · ${sdHtml}全量去重 <b class="${netYi >= 0 ? "rpt-pct up" : "rpt-pct down"}">${netYi >= 0 ? "+" : ""}${netYi.toFixed(2)}亿</b>（买${lb.buy_count || 0}/卖${lb.sell_count || 0}只）`;
    }

    const renderList = (rows, isBuy) => {
        if (!rows || !rows.length) {
            return `<div class="report-empty">${isBuy ? "当日无机构净买入上榜标的" : "当日无机构净卖出上榜标的"}</div>`;
        }
        return `
            <div class="intraday-panel-head">
                <strong>${isBuy ? "🟢 机构重仓扫货 TOP10" : "🚨 机构大幅出逃 TOP10"}</strong>
                <small>${isBuy ? "按龙虎榜机构净买额降序（已去重）" : "按龙虎榜机构净卖额降序（已去重）"}</small>
            </div>
            <table class="report-table">
                <thead>
                    <tr><th>标的</th><th>涨跌幅</th><th>机构净额</th><th>席位次数</th></tr>
                </thead>
                <tbody>
                    ${rows.map(r => {
                        const chg = r.change_pct;
                        const netW = Number(r.net_buy_wan || 0);
                        const netTxt = Math.abs(netW) >= 10000 ? `${netW >= 0 ? "+" : ""}${(netW / 10000).toFixed(2)}亿` : `${netW >= 0 ? "+" : ""}${netW.toFixed(0)}万`;
                        const multiTag = r.is_multi_day ? `<span class="lhb-multi-tag" title="${escapeHtml(r.reason || "多日累计上榜")}">多日</span>` : "";
                        return `
                            <tr>
                                <td>
                                    <button type="button" class="link-stock-btn" data-jump-stock="${escapeHtml(r.code || "")}">${escapeHtml(r.name || r.code)}</button>
                                    <small class="mono-code">${escapeHtml(r.code || "")}</small>${multiTag}
                                </td>
                                <td class="rpt-pct ${chg != null ? (chg >= 0 ? "up" : "down") : ""}">${chg != null ? `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%` : "—"}</td>
                                <td class="rpt-pct ${netW >= 0 ? "up" : "down"}"><b>${netTxt}</b></td>
                                <td>买${r.buy_times || 0} / 卖${r.sell_times || 0}</td>
                            </tr>
                        `;
                    }).join("")}
                </tbody>
            </table>
        `;
    };

    rememberStockList(lb.org_buy_top);
    rememberStockList(lb.org_sell_top);
    buyEl.innerHTML = renderList(lb.org_buy_top, true);
    sellEl.innerHTML = renderList(lb.org_sell_top, false);
}

