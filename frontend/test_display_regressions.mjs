import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// ---------------------------------------------------------------------------
// 轻量级无头 Mock DOM / Browser 环境（零外部依赖运行真实 ES Modules）
// ---------------------------------------------------------------------------
const elements = new Map();
const makeClassList = (el) => {
    const set = new Set();
    return {
        add: (...cls) => cls.forEach(c => set.add(c)),
        remove: (...cls) => cls.forEach(c => set.delete(c)),
        toggle: (c, force) => {
            if (force === undefined) {
                if (set.has(c)) { set.delete(c); return false; }
                set.add(c); return true;
            }
            if (force) set.add(c); else set.delete(c);
            return !!force;
        },
        contains: (c) => set.has(c),
        toString: () => [...set].join(" "),
    };
};

const createMockNode = (id = "") => {
    let _html = "";
    const node = {
        id,
        textContent: "",
        innerText: "",
        className: "",
        title: "",
        style: {},
        dataset: {},
        children: [],
        isConnected: true,
        clientWidth: 800,
        clientHeight: 400,
        get innerHTML() { return _html; },
        set innerHTML(val) {
            _html = String(val ?? "");
            const m = _html.match(/<[a-zA-Z0-9-]+\b[^>]*\bid="([^"]+)"/);
            if (m && !node.id) {
                node._extractedId = m[1];
            }
        },
        get firstElementChild() {
            const childId = node._extractedId || "";
            if (childId && elements.has(childId)) return elements.get(childId);
            const child = createMockNode(childId);
            if (childId) elements.set(childId, child);
            return child;
        },
        appendChild(child) {
            node.children.push(child);
            if (child?.id) elements.set(child.id, child);
            return child;
        },
        addEventListener() { },
        removeEventListener() { },
        setAttribute() { },
        querySelector: () => createMockNode(),
        querySelectorAll: () => [],
        insertAdjacentHTML(_pos, htmlStr) { _html += htmlStr; },
    };
    node.classList = makeClassList(node);
    return node;
};

const element = (id) => {
    if (!elements.has(id)) elements.set(id, createMockNode(id));
    return elements.get(id);
};

let capturedGaugeOption = null;
let capturedKlineOption = null;
let capturedMacroKlineOption = null;
const chartInstances = new Map();

globalThis.document = {
    readyState: "complete",
    visibilityState: "visible",
    addEventListener() { },
    createElement: () => createMockNode(),
    getElementById: (id) => element(id),
    querySelector: (sel) => {
        if (typeof sel === "string" && sel.startsWith("#") && !sel.includes(" ")) {
            return element(sel.slice(1));
        }
        return element(sel);
    },
    querySelectorAll: () => [],
};

globalThis.window = {
    innerWidth: 1440,
    location: { hash: "#/macro" },
    history: {
        replaceState(_s, _t, url) {
            globalThis.window.location.hash = url;
        },
    },
    addEventListener() { },
    scrollTo() { },
};

globalThis.CSS = { escape: (s) => String(s) };
globalThis.ResizeObserver = class {
    observe() { }
    disconnect() { }
};
globalThis.echarts = {
    init(dom) {
        const inst = {
            setOption(opt) {
                if (dom?.id === "probGaugeChart") capturedGaugeOption = opt;
                if (dom?.id === "klineChart") capturedKlineOption = opt;
                if (dom?.id === "macroKlineChart") capturedMacroKlineOption = opt;
            },
            resize() { },
            clear() { },
            on() { },
            isDisposed: () => false,
            dispose() { },
        };
        if (dom) chartInstances.set(dom, inst);
        return inst;
    },
    getInstanceByDom(dom) {
        return chartInstances.get(dom) || null;
    },
};
globalThis.fetch = async () => {
    throw new Error("Network disabled in regression tests");
};

// ---------------------------------------------------------------------------
// 动态导入真实 ES Modules
// ---------------------------------------------------------------------------
const formatMod = await import("./core/format.js");
const storeMod = await import("./core/store.js");
const pollerMod = await import("./core/poller.js");
const mainMod = await import("./main.js");
const headerMod = await import("./pages/header.js");
const stockMod = await import("./pages/stock/index.js");
const macroMod = await import("./pages/macro/index.js");
const newsMod = await import("./pages/news/index.js");
const intradayMod = await import("./pages/intraday/index.js");
const reportReviewMod = await import("./pages/report/review_view.js");
const reportFocusMod = await import("./pages/report/focus_view.js");
const journalMod = await import("./pages/report/journal_view.js");
const atlasMod = await import("./pages/atlas/index.js");
const volumeSurgeMod = await import("./pages/volume_surge/index.js");
const guideMod = await import("./pages/guide/index.js");

const { stockTemplate } = await import("./pages/stock/template.js");
const { macroTemplate } = await import("./pages/macro/template.js");
const { usMacroTemplate } = await import("./pages/us_macro/template.js");
const { mrdiTemplate } = await import("./pages/mrdi/template.js");
const { newsTemplate } = await import("./pages/news/template.js");
const { intradayTemplate } = await import("./pages/intraday/template.js");
const { reviewTemplate } = await import("./pages/report/review_template.js");
const { focusTemplate } = await import("./pages/report/focus_template.js");
const { atlasTemplate } = await import("./pages/atlas/template.js");
const { volumeSurgeTemplate } = await import("./pages/volume_surge/template.js");
const { guideTemplate } = await import("./pages/guide/template.js");

async function main() {
    // -----------------------------------------------------------------------
    // 1. 模块化 CSS 结构 & 禁词静态检查
    // -----------------------------------------------------------------------
    const mainCssPath = path.join(__dirname, "styles", "main.css");
    assert.ok(fs.existsSync(mainCssPath), "missing styles/main.css");
    const mainCss = fs.readFileSync(mainCssPath, "utf8");
    const importMatches = [...mainCss.matchAll(/@import\s+url\(["']\.\/([^"'?]+)(?:\?[^"']*)?["']\)/g)];
    assert.ok(importMatches.length >= 10, `expected >=10 @import stylesheets, got ${importMatches.length}`);

    let allCss = "";
    for (const m of importMatches) {
        const filePath = path.join(__dirname, "styles", m[1]);
        assert.ok(fs.existsSync(filePath), `missing imported css: styles/${m[1]}`);
        const content = fs.readFileSync(filePath, "utf8");
        assert.ok(content.trim().length > 50, `empty imported css: styles/${m[1]}`);
        allCss += "\n" + content;
    }
    assert.ok(allCss.includes("table.rebound-picks-table thead th"));
    assert.ok(allCss.includes(".rebound-bt-cards"));
    assert.ok(allCss.includes("@media (max-width: 768px)"));

    const shellHtml = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");
    assert.ok(shellHtml.includes('/static/styles/main.css?v=4.11.5'));
    assert.ok(shellHtml.includes('type="module" src="/static/main.js?v=4.11.5"'));
    assert.ok(shellHtml.includes('id="tabAtlasView"'));
    assert.ok(shellHtml.includes('id="tabVolumeSurgeView"'));
    assert.ok(shellHtml.includes('id="globalDateBar"'));
    assert.ok(shellHtml.includes('id="globalDateBtn"'));
    assert.ok(shellHtml.includes('id="globalPrevDayBtn"'));
    assert.ok(shellHtml.includes('id="globalStyleBar"'));
    assert.ok(shellHtml.includes('id="globalOuterTicker"'));
    assert.ok(shellHtml.includes('id="globalDefenseTicker"'));
    assert.ok(shellHtml.includes('id="globalStyleSpread"'));
    assert.ok(shellHtml.includes('id="globalReplayNotice"'));
    assert.ok(shellHtml.includes('id="workspaceRoot"'));
    assert.ok(!shellHtml.includes("/static/app.js") && !shellHtml.includes("/static/style.css") && !shellHtml.includes("/static/guide_data.js"));

    const allMarkup = [
        shellHtml, stockTemplate, macroTemplate, usMacroTemplate, mrdiTemplate,
        newsTemplate, intradayTemplate, reviewTemplate, focusTemplate, atlasTemplate, volumeSurgeTemplate, guideTemplate,
    ].join("\n");
    assert.ok(allMarkup.includes('id="intradayReplayBanner"'));

    assert.ok(!allMarkup.includes("高胜率"), "forbidden word 高胜率 in markup");
    assert.ok(!allMarkup.includes("多头期望"), "forbidden word 多头期望 in markup");
    assert.ok(!allCss.includes("高胜率") && !allCss.includes("多头期望"));

    const guideDataSrc = fs.readFileSync(path.join(__dirname, "pages", "guide", "guide_data.js"), "utf8");
    assert.ok(!guideDataSrc.includes("高胜率") && !guideDataSrc.includes("多头期望"));

    // -----------------------------------------------------------------------
    // 2. Hash 路由、按需挂载与轮询活跃 Tab 隔离测试
    // -----------------------------------------------------------------------
    assert.deepEqual(mainMod.parseHashRoute(""), { tab: "index", opts: { subView: "single" } });
    assert.deepEqual(mainMod.parseHashRoute("#/macro"), { tab: "index", opts: { subView: "single" } });
    assert.deepEqual(mainMod.parseHashRoute("#/macro/resonance"), { tab: "index", opts: { subView: "resonance" } });
    assert.deepEqual(mainMod.parseHashRoute("#/macro/pulse"), { tab: "index", opts: { subView: "volume_pulse" } });
    assert.deepEqual(mainMod.parseHashRoute("#/macro/bottom"), { tab: "index", opts: { subView: "bottom" } });
    assert.equal(mainMod.buildHashRoute("index", { subView: "bottom" }), "#/macro/bottom");
    assert.deepEqual(mainMod.parseHashRoute("#/stock/300750"), { tab: "stock", opts: { code: "300750" } });
    assert.deepEqual(mainMod.parseHashRoute("#/intraday"), { tab: "intraday", opts: {} });
    assert.deepEqual(mainMod.parseHashRoute("#/guide"), { tab: "guide", opts: {} });
    assert.deepEqual(mainMod.parseHashRoute("#/atlas"), { tab: "atlas", opts: {} });
    assert.deepEqual(mainMod.parseHashRoute("#/volume-surge"), { tab: "volume_surge", opts: {} });
    assert.deepEqual(mainMod.parseHashRoute("#/volume-surge?date=2026-11-27"), { tab: "volume_surge", opts: { date: "2026-11-27" } });
    assert.equal(mainMod.buildHashRoute("volume_surge", { date: "2026-11-27" }), "#/volume-surge?date=2026-11-27");
    assert.deepEqual(mainMod.parseHashRoute("#/atlas?date=2026-11-27"), { tab: "atlas", opts: { date: "2026-11-27" } });
    assert.deepEqual(mainMod.parseHashRoute("#/review?date=2026-11-27"), { tab: "review", opts: { date: "2026-11-27" } });
    assert.deepEqual(mainMod.parseHashRoute("#/stock/600519?date=2026-11-27"), { tab: "stock", opts: { code: "600519", date: "2026-11-27" } });
    assert.equal(mainMod.buildHashRoute("review", { date: "2026-11-27" }), "#/review?date=2026-11-27");
    assert.equal(mainMod.buildHashRoute("stock", { code: "600519", date: "2026-11-27" }), "#/stock/600519?date=2026-11-27");

    // 按需挂载验证：首次切换到 index 与 us 时 workspaceRoot 子节点应分别为 1、2，再次切回 index 不重复挂载
    const rootEl = element("workspaceRoot");
    mainMod.switchWorkspace("index", { fromHash: true });
    assert.equal(rootEl.children.length, 1);
    mainMod.switchWorkspace("us", { fromHash: true });
    assert.equal(rootEl.children.length, 2);
    mainMod.switchWorkspace("index", { fromHash: true });
    assert.equal(rootEl.children.length, 2);
    assert.equal(element("indexWorkspace").style.display, "flex");
    assert.equal(element("usWorkspace").style.display, "none");

    // 验证轮询器仅激活当前 Tab 对应的任务
    pollerMod.resetPoller();
    let globalHits = 0;
    let indexHits = 0;
    let intradayHits = 0;
    pollerMod.registerGlobal("g", () => { globalHits += 1; }, 60000);
    pollerMod.registerWorkspace("index", () => { indexHits += 1; }, 60000, "idx");
    pollerMod.registerWorkspace("intraday", () => { intradayHits += 1; }, 60000, "intra");
    pollerMod.notifyTabActivated("index");
    pollerMod.tickPoller();
    assert.equal(globalHits, 1);
    assert.equal(indexHits, 1);
    assert.equal(intradayHits, 0);
    pollerMod.notifyTabActivated("intraday");
    pollerMod.tickPoller();
    assert.equal(globalHits, 2);
    assert.equal(indexHits, 1);
    assert.equal(intradayHits, 1);
    pollerMod.setWorkspacePollingPaused(true);
    pollerMod.tickPoller();
    assert.equal(globalHits, 3);
    assert.equal(intradayHits, 1);
    pollerMod.setWorkspacePollingPaused(false);
    pollerMod.tickPoller();
    assert.equal(intradayHits, 2);
    pollerMod.resetPoller();

    // 验证全局日期 store 切换发出事件
    const dateEvents = [];
    const offDate = storeMod.on("date:changed", (p) => dateEvents.push(p));
    assert.equal(storeMod.setSelectedDate("2026-11-27"), "2026-11-27");
    assert.equal(storeMod.store.selectedDate, "2026-11-27");
    assert.equal(storeMod.setSelectedDate(null), null);
    assert.equal(dateEvents.length, 2);
    offDate();

    // -----------------------------------------------------------------------
    // 3. 个股评分与横截面因子披露回归
    // -----------------------------------------------------------------------
    stockMod.renderPredictionAndPlan({ prediction: { bullish_score: 0, bullish_probability: 50 } });
    assert.equal(element("bullishProbNum").innerText, "0.0");
    assert.equal(capturedGaugeOption.series[0].data[0].value, 0);
    stockMod.renderPredictionAndPlan({ prediction: {} });
    assert.equal(element("bullishProbNum").innerText, "--");
    assert.equal(capturedGaugeOption.series[0].data.length, 0);
    stockMod.renderPredictionAndPlan({ prediction: { bullish_probability: 62 } });
    assert.equal(element("bullishProbNum").innerText, "62.0");
    assert.equal(element("factorPct").textContent, "不可用");
    stockMod.renderPredictionAndPlan({ prediction: {}, factor_model: { available: false, reason: "factor model not built" } });
    assert.match(element("factorDrivers").textContent, /factor model not built/);
    stockMod.renderPredictionAndPlan({
        prediction: {},
        factor_model: {
            available: true, in_universe: false, composite_percentile: 73.4, asof_date: "2026-10-15",
            top_drivers: [{ factor: "turn_abn", label: "异常换手", contribution: 0.12 }],
            evidence: {
                status: "validated_rank_only", oos_rank_ic_mean: 0.0506, oos_rank_ic_nw_t: 4.04,
                quintile_beat_median_prob_pct: { Q1: 46.4, Q5: 51.7 }, caveats: ["幸存者偏差"],
            },
            interpretation: "仅为相对强弱倾向",
        },
    });
    assert.equal(element("factorPct").textContent, "73% (池外映射)");
    assert.equal(element("factorIc").textContent, "0.051 / t=4.0");
    assert.equal(element("factorBeat").textContent, "51.7% vs 46.4%");
    assert.match(element("factorDrivers").textContent, /异常换手\+/);
    assert.match(element("factorDrivers").textContent, /等权均值价差不显著/);
    assert.doesNotMatch(element("factorDrivers").textContent, /undefined|NaN/);
    assert.match(element("factorModelBox").title, /幸存者偏差/);

    // -----------------------------------------------------------------------
    // 3b. 新增指标副图 (SKDJ/DMI/MFI/OBV) 与 BBI 主图叠加回归
    // -----------------------------------------------------------------------
    const sampleKline = {
        kline_chart_data: Array.from({ length: 10 }, (_, i) => ({
            date: `2026-01-${String(i + 1).padStart(2, "0")}`,
            open: 10, close: 10.2, low: 9.9, high: 10.3, volume: 1000,
            ma5: 10, ma20: 10, ma60: 10, boll_upper: 11, boll_lower: 9,
            macd_dif: 0.1, macd_dea: 0.05, macd_hist: 0.1,
            kdj_k: 50, kdj_d: 50, kdj_j: 50,
            bbi: 10.1, skdj_k: 55, skdj_d: 53, skdj_j: 59,
            dmi_pdi: 30, dmi_mdi: 12, dmi_adx: 42, dmi_adxr: 40,
            obv: i * 1000, mfi: 66,
        })),
        clustered_levels: {},
    };
    const klineSeriesNames = () => capturedKlineOption.series.map((s) => s.name);

    storeMod.store.currentSubchart = "DMI";
    stockMod.renderKlineAndSubchart(sampleKline);
    for (const nm of ["+DI", "-DI", "ADX", "ADXR"]) {
        assert.ok(klineSeriesNames().includes(nm), `DMI 副图缺少 ${nm} 系列`);
    }
    assert.deepEqual(
        capturedKlineOption.series.find((s) => s.name === "ADX").markLine.data,
        [{ yAxis: 25 }],
        "ADX 强度参考线应为 25"
    );

    storeMod.store.currentSubchart = "SKDJ";
    stockMod.renderKlineAndSubchart(sampleKline);
    assert.ok(klineSeriesNames().includes("SKDJ·K") && klineSeriesNames().includes("SKDJ·D"));

    storeMod.store.currentSubchart = "MFI";
    stockMod.renderKlineAndSubchart(sampleKline);
    assert.deepEqual(
        capturedKlineOption.series.find((s) => s.name === "MFI").markLine.data.map((d) => d.yAxis),
        [80, 20],
        "MFI 超买超卖参考线应为 80/20"
    );

    storeMod.store.currentSubchart = "OBV";
    stockMod.renderKlineAndSubchart(sampleKline);
    assert.ok(klineSeriesNames().includes("OBV"), "OBV 副图缺少系列");

    // 默认 BBI 层开启: 主图应叠加 BBI 多空线
    storeMod.store.currentSubchart = "MACD";
    stockMod.renderKlineAndSubchart(sampleKline);
    assert.ok(klineSeriesNames().includes("BBI"), "默认应叠加 BBI 多空线");

    // -----------------------------------------------------------------------
    // 4. 冰点概率回归（对称概率、隔离降级、失败清盘）
    // -----------------------------------------------------------------------
    const success = {
        status: "success", symbol: "sh000001", rebound_prob_10d_pct: 42,
        drop_prob_10d_pct: 42, probability_status: "vol_conditional_validated",
        ice_score_0_100: 70, sigma10_pct: 5.1, band68_pct: [-5.1, 5.1],
        band_coverage: { band_68: { realized_pct: 69.2 } },
        ci_low_pct: 20, ci_high_pct: 65, calib_bin: "n=100(去重叠 9)",
        reliability_hint: { bucket: "0.35-0.45", n: 100, mean_pred_pct: 40, realized_pct: 44 },
        lift_vs_baseline_pp: 2, baseline_rebound_pct: 40, asof_date: "2026-09-11",
        missing_features: [],
        factors: { price_ret20_pct: -5, consec_down_days: 3, volume_ratio_20d: 0.8, margin5d_pct: -1 },
        validation: { status: "insufficient_oos", n: 35, brier_skill: null },
    };
    macroMod.renderIcePanel(success);
    assert.equal(element("iceProbNum").textContent, "42.0");
    assert.match(element("iceValidation").textContent, /样本外验证不足/);
    assert.doesNotMatch(element("iceValidation").textContent, /skill=/);
    assert.match(element("iceSymmetry").textContent, /同口径下跌 ≥2.5% 概率 42.0%/);
    assert.match(element("iceCI").textContent, /实际发生 44%/);
    assert.match(element("iceBand").textContent, /68% 波动区间/);
    macroMod.renderIcePanel({
        ...success, ice_score_0_100: null, missing_features: ["ice_p_margin"],
        factors: { ...success.factors, margin5d_pct: null },
    });
    assert.equal(element("iceProbNum").textContent, "42.0");
    assert.equal(element("iceScoreVal").textContent, "特征缺失");
    assert.doesNotMatch(element("iceFactors").innerHTML, /undefined|NaN/);
    macroMod.renderIcePanel({ ...success, rebound_prob_10d_pct: null });
    assert.equal(element("iceProbNum").textContent, "--");
    assert.equal(element("iceCI").textContent, "");
    assert.equal(element("iceLift").textContent, "");
    assert.equal(element("iceSymmetry").textContent, "");
    macroMod.renderIcePanel(success);
    macroMod.renderIcePanel({ status: "unavailable", message: "波动率估计缺失，无法输出概率" });
    for (const id of ["iceCI", "iceLift", "iceFactors", "iceSentiment", "iceBand"]) {
        assert.equal(element(id).textContent, "");
    }
    assert.equal(element("iceScoreFill").style.width, "0%");

    const validated = {
        ...success,
        validation: {
            status: "validated_oos_skill", n: 3610, n_eff_overlap_adj: 328,
            brier_skill: 0.0376, bootstrap_p_value: 0.0015, partitions_positive: 11, partitions: 11,
        },
    };
    macroMod.renderIcePanel(validated);
    assert.match(element("iceValidation").textContent, /skill=0.0376 · p=0.002 · 切分 11\/11 为正/);
    macroMod.renderIcePanel(success);
    await macroMod.loadIceRebound("sh000001");
    assert.equal(element("iceProbNum").textContent, "--");
    assert.match(element("iceValidation").textContent, /请求失败/);

    // -----------------------------------------------------------------------
    // 5. 选股池、Markup IDs 与通用格式化工具检查
    // -----------------------------------------------------------------------
    const origFetch = globalThis.fetch;
    globalThis.fetch = async () => ({
        json: async () => ({
            data: [{
                code: "600519", name: "测试", price: 100, change_pct: 0,
                prediction: { bullish_score: 0, bullish_probability: 50, trade_plan: { rr_ratio: 0 } },
            }],
        }),
    });
    await stockMod.loadScreenerResults("ALL");
    globalThis.fetch = origFetch;
    assert.match(element("screenerList").innerHTML, /0 分 · 多头评分/);
    assert.match(element("screenerList").innerHTML, /R:R 0:1/);
    assert.doesNotMatch(element("screenerList").innerHTML, /多头期望/);

    for (const id of ["iceValidation", "iceDisclaimer", "factorModelBox", "factorPct", "factorIc", "factorBeat", "factorDrivers"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing id=${id}`);
    }
    for (const id of ["tabNewsView", "newsWorkspace", "newsFeedList", "newsRefreshBtn", "newsSearchInput", "newsDigest"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing news markup id=${id}`);
    }
    for (const id of ["tabReviewView", "reviewWorkspace", "reviewHeadline", "reviewDimTabs", "reviewPanels",
        "tabFocusView", "focusWorkspace", "focusSections", "reviewRefreshBtn", "focusRefreshBtn"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing report markup id=${id}`);
    }
    assert.ok(allMarkup.includes("report-red-green"));
    assert.ok(allMarkup.includes('data-dim="fear"') && allMarkup.includes('data-dim="north"'));
    assert.ok(typeof reportReviewMod.loadReviewReport === "function");
    assert.ok(typeof reportFocusMod.loadFocusReport === "function");
    assert.ok(typeof reportReviewMod.renderReviewReport === "function");
    assert.ok(typeof reportFocusMod.renderFocusReport === "function");
    assert.match(formatMod.rptPct(1.5), /rpt-pct up/);
    assert.match(formatMod.rptPct(-1.5), /rpt-pct down/);
    assert.doesNotMatch(formatMod.rptPct(null), /NaN|undefined/);

    // -----------------------------------------------------------------------
    // 6. 金融消息面回归
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('data-news-region="cn"'));
    assert.ok(allMarkup.includes('data-news-region="foreign"'));
    assert.ok(allMarkup.includes('data-news-imp="55"') && allMarkup.includes('data-news-sort="importance"'));
    const card = newsMod.renderNewsCard({
        id: "demo1", source: "财联社", region: "cn", title: "美联储降息", summary: "宽松预期升温",
        url: "https://example.com", published_at: "2026-10-15 10:00:00", tags: ["宏观"],
        interpretation: {
            stance: "dovish", stance_label: "偏鸽/宽松",
            plain_summary: "钱变便宜了", market_impact: "风险偏好上升",
            bullish_sectors: [{ name: "成长股", reason: "估值受益" }],
            bearish_sectors: [{ name: "现金", reason: "机会成本上升" }],
            transmission_chain: ["降息 → 利率下行", "资金涌入风险资产"],
            why_it_matters: "记住传导链第一环往往是利率",
        },
    });
    assert.match(card, /AI 通俗解读/);
    assert.match(card, /传导链/);
    assert.match(card, /利好 · 成长股/);
    assert.match(card, /利空 · 现金/);
    assert.doesNotMatch(card, /undefined|NaN/);

    const full = newsMod.renderNewsCard({
        id: "demo2", source: "财联社", region: "foreign", regions: ["foreign", "cn"], importance: 82,
        title: "Fed hikes rates", title_zh: "美联储加息", summary: "", published_ts: Date.now() / 1000 - 120,
        also_reported_by: ["金十数据"],
        interpretation: {
            stance: "hawkish", stance_label: "偏鹰/紧缩", importance_label: "重大", category_label: "货币政策",
            headline_take: "美联储加息：成长股承压",
            markets: [{ market: "A股", direction: "down", text: "外资流出压力" }, { market: "美股", direction: "sideways" }],
            watch: ["点阵图"], glossary: [{ term: "鹰派", explain: "倾向收紧" }, {}],
            related_indices: [{ symbol: "usixic", name: "纳斯达克", market: "us" }],
            evidence: ["美联储·加息"], confidence: 0.85,
        },
    });
    assert.match(full, /news-card imp-major collapsed/);
    assert.match(full, /展开解读/);
    newsMod.newsExpandedIds.add("demo2");
    assert.match(newsMod.renderNewsCard({ id: "demo2", importance: 82, interpretation: {} }), /news-card imp-major expanded/);
    assert.match(full, /重大 82/);
    assert.match(full, /外国[\s\S]*中国/);
    assert.match(full, /\+1 家同报/);
    assert.match(full, /原文：Fed hikes rates/);
    assert.match(full, /美联储加息：成长股承压/);
    assert.match(full, /A股<\/em>▼ 偏空/);
    assert.match(full, /美股<\/em>● 中性/);
    assert.match(full, /data-index-symbol="usixic"/);
    assert.match(full, /名词小课堂/);
    assert.match(full, /置信度 85%/);
    assert.match(full, /分钟前/);
    assert.doesNotMatch(full, /undefined|NaN/);

    const compact = newsMod.renderNewsCard({
        id: "demo3", source: "BBC", importance: 4, title: "Toilet paper",
        interpretation: { relevant: false, stance: "neutral", headline_take: "与市场关联较弱" },
    });
    assert.match(compact, /news-card compact/);
    assert.doesNotMatch(compact, /传导链/);
    assert.doesNotMatch(newsMod.renderNewsCard({}), /undefined|NaN/);

    const digest = newsMod.renderNewsDigest({
        hours: 12, count: 3, mood_label: "偏冷", stance_count: { positive: 1, negative: 2, neutral: 0 },
        bullish_heat: [{ name: "石油石化", bull: 2, bear: 0, score: 120, news: [{ title: "x" }] }], bearish_heat: [],
        top_events: [{ id: "demo2", title: "美联储加息", importance: 82, headline_take: "成长股承压", source: "财联社" }],
    });
    assert.match(digest, /偏冷/);
    assert.match(digest, /data-news-sector="石油石化"/);
    assert.match(digest, /暂无集中方向/);
    assert.match(digest, /data-news-jump="demo2"/);
    assert.doesNotMatch(digest, /undefined|NaN/);
    assert.match(newsMod.renderNewsDigest({ hours: 12, count: 0 }), /暂无/);

    // -----------------------------------------------------------------------
    // 7. 盘中情绪监控 & 接力生态回归
    // -----------------------------------------------------------------------
    for (const id of ["tabIntradayView", "intradayWorkspace", "intradayDecisionHero", "intradayScorePanel",
        "intradayGatesGrid", "intradayCompareCards", "intradayCompareTable",
        "intradayMainAttackGrid", "intradayThemeTable", "intradayLadderPanel", "intradayPremiumPanel", "intradayEcologyChart"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing intraday markup id=${id}`);
    }
    intradayMod.renderIntradaySentiment({
        date: "2026-11-27", weekday: "周五", prev_date: "2026-11-26",
        phase: "trading_am", phase_label: "早盘实时交易中",
        decision: {
            level: "no_go", title: "禁手观望 · 不建议参与", position: "0% (空仓等待)",
            cycle_stage: "分歧退潮期", headline: "跌停家数触发熔断红线，建议空仓等待。",
            rule_summary: "四档判定口径：触发任意≥1条红灯熔断则禁手观望",
            block_count: 1, warn_count: 1, pass_count: 4, peak_score: 62.0, drawdown: 14.0,
            warnings: ["主力大幅流出"],
            gates: [{
                key: "loss_gate", name: "1. 亏钱效应红线", status: "block", status_label: "熔断",
                current_text: "跌停 18 家", prev_text: "昨跌停 3 家",
                rule_text: "绿: 跌停≤5 ｜ 红(熔断): 跌停≥15", reason: "跌停触发红线",
            }],
        },
        sentiment: {
            score: 32.5, label: "偏冷 · 弱势", prev_score: 54.0, delta: -21.5,
            components: [{ key: "relay_premium", name: "接力溢价", weight_pct: 25, score: 28.0, formula: "昨涨停均涨+红盘率" }],
        },
        compare_rows: [{ category: "量能", name: "同刻成交额", today: "5,000亿", prev: "5,500亿", delta: "-500亿", tone: "down", signal: "温和缩量" }],
        turnover: { available: true, latest_time: "11:30", today_cum_yi: 5000, prev_same_time_yi: 5500, same_time_diff_pct: -9.09, estimated_full_yi: 8000 },
        limits: {
            today: { limit_up: 28, limit_down: 18, broken: 15, seal_rate: 65.1, max_board: 3, prev_zt_avg_pct: -1.4, prev_zt_up_ratio: 35.0, big_loss_rate: 28.0 },
            prev: { limit_up: 52, limit_down: 3, broken: 8, seal_rate: 86.7, max_board: 5, prev_zt_avg_pct: 1.8 },
        },
        breadth: { available: true, up: 1200, down: 3900, up_ratio: 23.0, prev_up_ratio: 62.0 },
        capital_flow: { available: true, main_yi: -260.5, super_yi: -180.0, prev_main_yi: 45.0 },
        themes: { main_attack: [], concept_inflow: [], concept_hot: [], industry_inflow: [], industry_outflow: [] },
        indices_style: { indices: [{ name: "上证指数", price: 3450.0, pct: -0.9 }], small_vs_large: -0.8, small_vs_large_label: "大盘权重占优", growth_vs_def: -1.1, growth_vs_def_label: "红利防御占优" },
    });
    assert.match(element("intradayDecisionHero").innerHTML, /禁手观望/);
    assert.match(element("intradayDecisionHero").innerHTML, /参与决策判定口径/);
    assert.match(element("intradayGatesGrid").innerHTML, /跌停≥15/);
    assert.doesNotMatch(element("intradayDecisionHero").innerHTML, /undefined|NaN/);
    assert.doesNotMatch(element("intradayGatesGrid").innerHTML, /undefined|NaN/);
    assert.doesNotMatch(element("intradayCompareTable").innerHTML, /undefined|NaN/);
    intradayMod.renderIntradaySentiment({});
    assert.doesNotMatch(element("intradayScorePanel").innerHTML, /undefined|NaN/);

    intradayMod.renderIntradayEcology({
        limits: {
            today: { limit_up: 100, continuous: 20, first_board: 80, max_board: 6, limit_down: 0, broken: 10, seal_rate: 90, prev_zt_avg_pct: 5.5, prev_zt_up_ratio: 82, prev_lianban_avg_pct: 6.1, big_loss_rate: 3.1, ladder: [{ board: 6, count: 1, stocks: [{ name: "克莱机电", pct: 10.02, seal_time: "13:10" }] }] },
            prev: { limit_up: 50, continuous: 10, first_board: 40, max_board: 5, limit_down: 4, broken: 18, seal_rate: 73, prev_zt_avg_pct: 1.2, prev_zt_up_ratio: 54, prev_lianban_avg_pct: 2.1, big_loss_rate: 17.6, ladder: [{ board: 5, count: 1, stocks: [{ name: "克来机电", pct: 10.0, seal_time: "09:31" }] }] },
            ladder_compare: [{ board: 6, today_count: 1, prev_count: 0, delta: 1 }, { board: 5, today_count: 0, prev_count: 1, delta: -1 }],
        },
    });
    assert.match(element("intradayLadderPanel").innerHTML, /今\/昨阶梯数对照/);
    assert.match(element("intradayPremiumPanel").innerHTML, /今 vs 昨接力对照/);

    // -----------------------------------------------------------------------
    // 8. 次日预判台账与专业解说指南回归
    // -----------------------------------------------------------------------
    for (const id of ["focusJournalSection", "journalStats", "journalList", "journalGenerateBtn", "journalVerifyBtn"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing journal markup id=${id}`);
    }
    journalMod.renderPredictionJournal({
        stats: { total: 1, verified: 1, pending: 0, hit: 0, partial: 0, miss: 1, direction_accuracy_pct: 0, sentiment_accuracy_pct: 0 },
        records: [{
            target_date: "2026-11-27", base_date: "2026-11-26", created_at: "2026-11-26 16:00:00", status: "verified",
            prediction: {
                index_direction: "看涨", direction_rule: "上证>+0.30%为看涨", expected_range: "支撑 3420 ~ 压力 3510",
                sentiment_trend: "升温", volume_trend: "放量", focus_sectors: [{ name: "电子", role: "主线" }],
                external_drivers: ["美股收涨"], internal_drivers: ["两市放量"],
            },
            verification: {
                overall_result: "失误", direction_hit: false, sentiment_hit: false, volume_hit: false,
                actual: { sh_close: 3410, sh_pct: -1.92, index_direction: "看跌", sentiment_trend: "降温退潮", limit_up: 22, limit_down: 24, prev_zt_avg_pct: -2.4, turnover_yi: 11000, turnover_chg_pct: -16.5, volume_trend: "缩量" },
                sector_checks: [{ name: "电子", pct: -3.5 }],
            },
            attribution: {
                lesson: "外围放鹰叠加内因缩量退潮导致预判失误。",
                external_reasons: ["富时A50期货波动显著(-1.80%)"],
                internal_reasons: ["两市缩量16.5%"],
            },
        }],
    });
    assert.match(element("journalList").innerHTML, /失误/);
    assert.match(element("journalList").innerHTML, /外围原因检索/);
    assert.match(element("journalList").innerHTML, /内因原因检索/);
    assert.doesNotMatch(element("journalList").innerHTML, /undefined|NaN/);

    for (const id of ["tabGuideView", "guideWorkspace", "guideSopGrid", "guideCategoryTabs",
        "guideSearchInput", "guideCardsGrid", "guidePitfallsGrid", "guideCountText", "guideToggleAllBtn"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing guide markup id=${id}`);
    }
    const gd = guideMod.GUIDE_DATA;
    assert.ok(gd && Array.isArray(gd.indicators) && gd.indicators.length >= 31);
    for (const ind of gd.indicators) {
        assert.ok(ind.name && ind.plain && ind.source && ind.purpose && ind.proUsage && ind.pitfall,
            `incomplete guide indicator ${ind.id}`);
    }
    guideMod.renderGuideWorkspace();
    const cardsHtml = element("guideCardsGrid").innerHTML;
    assert.doesNotMatch(cardsHtml, /guide-card is-expanded/);
    assert.match(cardsHtml, /aria-expanded="false"/);
    assert.match(cardsHtml, /class="guide-card-body"/);
    assert.match(cardsHtml, /小白大白话/);
    assert.match(cardsHtml, /数据与公式来源/);
    assert.match(cardsHtml, /专业实战用法/);
    assert.match(cardsHtml, /避坑与口径红线/);
    assert.doesNotMatch(cardsHtml, /undefined|NaN/);
    assert.doesNotMatch(element("guideSopGrid").innerHTML, /undefined|NaN/);

    // -----------------------------------------------------------------------
    // 9. 六指数共振、反抽选股 & 五指数去U型分时量价脉搏回归
    // -----------------------------------------------------------------------
    for (const id of ["macroSubviewBar", "subTabSingleMacro", "subTabResonance", "subTabResonanceBadge",
        "macroSingleView", "macroResonanceView", "resonanceHero", "resonanceMatrix",
        "resonanceBacktest", "resonanceAlertBar", "macroResonanceLink", "screenerEnvBar",
        "reboundPicksSection", "reboundStyleBanner", "reboundThemesGrid",
        "reboundTopPicks", "reboundPicksBacktest", "reboundTopPicksTitle"]) {
        assert.ok(allMarkup.includes(`id="${id}"`), `missing resonance/picks markup id=${id}`);
    }
    assert.ok(allMarkup.includes("rebound-picks-scroll"));
    assert.ok(allMarkup.includes("rebound-scroll-hint"));
    assert.ok(!allMarkup.includes('class="report-dim-tab active" data-pick-role'));
    assert.ok(allMarkup.includes('class="rebound-role-btn active" data-pick-role="all"'));
    assert.ok(allMarkup.includes('data-pick-role="first_mover"'));

    const resonanceSample = {
        generated_at: "2026-11-27 15:00:00",
        elapsed_sec: 1.2,
        disclaimer: "仅作规则状态描述。",
        summary: {
            phase: "confirm", phase_label: "右侧共振确认（可轻仓博弈）",
            phase_desc: "中小盘与成长同步拐头", warn_count: 5, confirm_count: 4,
            small_cap_in: true, warn_symbols: ["上证指数", "中证1000"], confirm_symbols: ["创业板指", "中证1000"],
            fake_bottom: { flag: true, spread_pct: 1.4, message: "上证护盘而中小盘仍偏弱" },
            reasons: [], rule: "左侧≥4指数超跌；右侧≥3指数拐头且含中小盘",
        },
        cycle: { mode: "bear", label: "大周期偏空（逆势）", detail: "周线-0.5 · 日线-0.2", op_license: "空头承压，防守观望" },
        sentiment_gate: { status: "pass", label: "跌停未扩散", reason: "跌停 4 家 (昨 6 家)" },
        plan: { active: true, mode: "bear", title: "逆势超短反抽", headline: "逆势超短反抽：15% ~ 30%（试错仓）", position: "15% ~ 30%", hold: "2~3个交易日", exit: "破低点止损" },
        env_link: {
            key: "counter_rebound", title: "逆势超短反抽期", tone: "up", position: "15% ~ 30%",
            headline: "优先超跌背离与回踩支撑",
            recommend: [{ key: "OVERSOLD_DIVERGENCE", label: "超跌背离" }],
            caution: [{ key: "BREAKOUT_PRESSURE", label: "放量突破" }],
        },
        indices: [{
            symbol: "sh000852", name: "中证1000", layer: "中小盘", is_small_cap: true, day_pct: -0.6,
            periods: {
                "15": { state: "confirm", label: "拐头确认", oversold_score: 62, rsi14: 26, blunt: true, desc: "拐头" },
                "30": { state: "warning", label: "超跌预警", oversold_score: 68, rsi14: 24, blunt: false, desc: "超跌" },
                "60": { state: "weak", label: "下行中", oversold_score: 30, rsi14: 38, blunt: false, desc: "下行" },
            },
            levels: { close: 5500, stop: 5400, target: 5680, rr: 1.8 },
        }],
        backtest: {
            "60": {
                period: "60", label: "60分钟", status: "insufficient_data", n: 2, sample_from: "2026-08-01 10:30:00", sample_to: "2026-11-27 15:00:00",
                reason: "已到期样本 2 次 < 5 次", horizons: [{ k: 1, n: 2, avg_ret_pct: null, win_rate_pct: null, baseline_avg_pct: 0.05, baseline_win_pct: 51 }],
                events: [{ time: "2026-11-20 14:00:00", confirm_count: 4, t1_pct: 0.8 }], rule: "冷却2日",
            },
        },
    };
    macroMod.renderResonancePanel(resonanceSample);
    stockMod.renderScreenerEnvLink(resonanceSample);
    assert.match(element("resonanceHero").innerHTML, /右侧共振确认/);
    assert.match(element("resonanceAlertBar").innerHTML, /权重护盘伪低点预警/);
    assert.match(element("resonanceMatrix").innerHTML, /中证1000/);
    assert.match(element("resonanceMatrix").innerHTML, /背离钝化/);
    assert.match(element("resonanceBacktest").innerHTML, /样本不足/);
    assert.match(element("macroResonanceLink").innerHTML, /小周期共振触发/);
    assert.match(element("screenerEnvBar").innerHTML, /超跌背离/);
    assert.doesNotMatch(element("resonanceHero").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("resonanceBacktest").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("screenerEnvBar").innerHTML, /高胜率|多头期望|undefined|NaN/);
    macroMod.renderResonancePanel({});
    assert.doesNotMatch(element("resonanceHero").innerHTML, /undefined|NaN/);
    assert.doesNotMatch(element("resonanceMatrix").innerHTML, /undefined|NaN/);

    macroMod.renderResonancePanel({
        summary: { phase: "extended", phase_label: "反抽已达目标（勿追高 · 分批止盈）", extended_count: 5 },
        indices: [{ symbol: "sh000001", name: "上证指数", layer: "权重", periods: {}, levels: { close: 3600, target: 3517, target_reached: true, rr: null } }],
    });
    assert.match(element("subTabResonanceBadge").textContent, /勿追/);
    assert.match(element("resonanceAlertBar").innerHTML, /切勿追高/);
    assert.match(element("resonanceMatrix").innerHTML, /已达/);

    macroMod.renderReboundPicks({
        phase: "extended",
        phase_label: "反抽已达目标（勿追高 · 分批止盈）",
        index_timing: { low_time: "09:55", turn_time: "10:08", low_pct: 0.19, detail: "代表指数于 09:55 探明低点，于 10:08 共振启动" },
        style_guidance: { tone: "warn", small_vs_large: "成长/小盘占优", growth_vs_def: "成长占优", message: "严禁在日内暴涨后盲目追高！" },
        role_meta: {
            first_mover: { label: "🚀 先手共振首攻", desc: "早于或与指数同步点火" },
            trend_pullback: { label: "🏛️ 强趋势低吸", desc: "60日主线强+回调不透支" },
        },
        role_counts: { all: 40, first_mover: 20, trend_pullback: 20, capacity_leader: 20, oversold_bounce: 20 },
        themes: [{
            name: "半导体", kind: "行业", continuity_tag: "主线延续", pct: 15.23, net_yi: 232.99, net_ratio_pct: 18.2, zt_count: 64,
            candidates: [{ code: "002463", name: "沪电股份", role: "first_mover", role_label: "🚀 先手共振首攻", pct: 4.5, amount_yi: 90.8, launch_time: "09:58", peak_time: "14:30", sync_code: "lead", sync_label: "🚀 领涨先手(早10分)", buy_status: "可跟踪低吸", buy_tone: "buyable" }],
        }],
        top_picks: {
            all: [{
                code: "002463", name: "沪电股份", board_name: "半导体", role: "first_mover", role_label: "🚀 先手共振首攻",
                price: 38.5, pct: 4.5, amount_yi: 90.8, ret60_pct: 28.0, ret5_pct: -2.1, dist_ma20_pct: 1.5, amt_ratio: 1.1,
                launch_time: "09:58", peak_time: "14:30", sync_code: "lead", sync_label: "🚀 领涨先手(早10分)",
                buy_status: "可跟踪低吸", buy_tone: "buyable", reason: "早于指数共振拐点启动",
            }],
        },
        backtest: {
            available: true,
            scenarios: {
                left_ice: { title: "左侧冰点", desc: "说明", trigger_days: 52, strategies: [{ key: "trend_pullback", label: "🏛️ 强趋势低吸", status: "ok", n: 48, t1_avg_pct: 0.88, t1_win_pct: 58.3, t3_avg_pct: 1.34, t3_win_pct: 58.3, t5_avg_pct: 1.73, t5_win_pct: 58.3, mfe3_avg_pct: 7.48, t3_alpha_pct: 0.91 }] },
                right_turn: { title: "右侧止跌", desc: "说明", trigger_days: 66, strategies: [{ key: "benchmark", label: "基准", status: "insufficient_data", n: 2 }] },
            },
            caveats: ["存在幸存者偏差"],
        },
    });
    assert.match(element("reboundStyleBanner").innerHTML, /10:08/);
    assert.match(element("reboundThemesGrid").innerHTML, /半导体/);
    assert.match(element("reboundThemesGrid").innerHTML, /09:58/);
    assert.match(element("reboundTopPicks").innerHTML, /沪电股份/);
    assert.match(element("reboundTopPicks").innerHTML, /领涨先手\(早10分\)/);
    assert.match(element("reboundPicksBacktest").innerHTML, /\+1\.34%/);
    assert.match(element("reboundPicksBacktest").innerHTML, /样本不足/);
    assert.doesNotMatch(element("reboundThemesGrid").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("reboundTopPicks").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("reboundPicksBacktest").innerHTML, /高胜率|多头期望|undefined|NaN/);
    macroMod.renderReboundPicks({});
    assert.doesNotMatch(element("reboundThemesGrid").innerHTML, /undefined|NaN/);
    assert.doesNotMatch(element("reboundTopPicks").innerHTML, /undefined|NaN/);

    macroMod.renderReboundPicks({
        phase: "confirm",
        themes: [{
            name: "CPO概念", kind: "概念", continuity_tag: "主线延续", pct: 12.59, pct_5d: 14.32, net_yi: 180.0, net_d5_yi: 240.0,
            amount_yi: 2518.0, amt_ratio_prev: 1.66, amt_ratio_ma60: 1.41, market_share_pct: 12.3, zt_share_pct: 10.0,
            zt_count: 40, early_zt_count: 3, first_seal_time: "09:37", filtered_noise_count: 18,
            tier_label: "核心主线 85", tags: ["全程抗跌共振", "早盘3板", "101只"],
            days_5: [{ md: "11-25", env: "深跌", is_deep_drop: true, pct: -5.1, excess_pct: -1.9 }, { md: "11-27", env: "反弹", pct: 12.59, excess_pct: 6.1 }],
            role_cards: [
                { code: "300308", name: "中际旭创", badge: "资金龙头", tone: "gold", pct: 19.25, meta: "流5694亿 · 额313亿 · 换6.0%" },
                { code: "601138", name: "工业富联", badge: "权重龙头", tone: "blue", pct: 9.15, meta: "流8880亿 · 额86亿 · 换1.0%" },
            ],
            more_cards: [{ code: "300502", name: "新易盛", badge: "容量中军·封板", tone: "midcap", pct: 20.0, is_zt: true, meta: "流2846亿 · 14:47封 · 封5.9亿" }],
            more_zt_count: 1, more_midcap_count: 1,
        }],
    });
    assert.match(element("reboundThemesGrid").innerHTML, /核心主线 85/);
    assert.match(element("reboundThemesGrid").innerHTML, /资金龙头/);
    assert.match(element("reboundThemesGrid").innerHTML, /权重龙头/);
    assert.match(element("reboundThemesGrid").innerHTML, /已自动屏蔽.*18/);
    assert.match(element("reboundThemesGrid").innerHTML, /展开更多核心股/);
    assert.doesNotMatch(element("reboundThemesGrid").innerHTML, /undefined|NaN/);

    assert.ok(allMarkup.includes('id="subTabVolumePulse"'));
    assert.ok(allMarkup.includes('id="macroPulseView"'));
    assert.ok(allMarkup.includes('id="volumePulseChart"'));
    assert.ok(allMarkup.includes("data-goto-volume-pulse"));
    macroMod.switchMacroSubView("volume_pulse", { silentRoute: true });
    assert.equal(element("macroPulseView").style.display, "flex");
    assert.equal(element("macroSingleView").style.display, "none");
    macroMod.renderVolumePulsePanel({
        default_symbol: "sh000001",
        stale: false,
        cross_summary: {
            headline: "高弹性成长与中小盘带量领涨",
            lead_symbol: "sz399006",
            healthy_count: 4,
            bleed_count: 0,
            overview: [
                { symbol: "sh000001", name: "上证指数", role: "大盘权重基准", today_cum_pct: 1.5, up_avg_ratio: 1.32, down_avg_ratio: 0.91, quality_ratio: 1.45, verdict: { tone: "bull", label: "放量拉升 · 缩量回踩" } },
                { symbol: "sh000852", name: "中证1000", role: "中小盘弹性代表", today_cum_pct: 4.82, up_avg_ratio: 1.68, down_avg_ratio: 0.85, quality_ratio: 1.98, verdict: { tone: "bull", label: "放量拉升 · 缩量回踩" } },
            ],
        },
        indices: {
            sh000001: {
                symbol: "sh000001", name: "上证指数", status: "ok", source: "qq_mkline",
                trade_date: "2026-11-27", asof_time: "15:00", prev_close: 3300.0, latest_price: 3349.5, today_cum_pct: 1.5, base_day_count: 6, ratio_cap: 3.5,
                summary: { up_avg_ratio: 1.32, down_avg_ratio: 0.91, quality_ratio: 1.45, expand_up_count: 14, expand_down_count: 3 },
                verdict: { code: "healthy_rally", tone: "bull", label: "放量拉升 · 缩量回踩", desc: "测试健康结构说明" },
                current_segment: { seg_id: 0, time_range: "09:30–15:00", tag: "带量拉升", ret_pct: 1.5, avg_ratio: 1.32, peak_ratio: 2.1, bar_count: 48 },
                segments: [{ seg_id: 0, start_idx: 0, end_idx: 0, time_range: "09:30–15:00", direction: "up", tag: "带量拉升", tag_tone: "up_expand", ret_pct: 1.5, avg_ratio: 1.32, peak_ratio: 2.1, bar_count: 48, start_price: 3300.0, end_price: 3349.5, is_current: true }],
                bars: [{ idx: 0, time: "15:00", close: 3349.5, vol_ratio: 1.32, display_ratio: 1.32, capped: false, bar_ret_pct: 0.25, cum_pct: 1.5, style: "expand_up", style_label: "放量拉升" }],
            },
        },
    });
    assert.match(element("pulseIndexOverview").innerHTML, /中证1000/);
    assert.match(element("pulseDiagnosisBanner").innerHTML, /放量拉升 · 缩量回踩/);
    assert.match(element("pulseSegmentsGrid").innerHTML, /09:30–15:00/);
    assert.doesNotMatch(element("pulseIndexOverview").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("pulseDiagnosisBanner").innerHTML, /高胜率|多头期望|undefined|NaN/);
    assert.doesNotMatch(element("pulseSegmentsGrid").innerHTML, /高胜率|多头期望|undefined|NaN/);
    macroMod.renderVolumePulsePanel({ indices: {} });
    assert.doesNotMatch(element("pulseDiagnosisBanner").innerHTML, /undefined|NaN/);

    // -----------------------------------------------------------------------
    // 11. 外围科技联动 & 成长vs防守红利对比条渲染回归
    // -----------------------------------------------------------------------
    headerMod.renderGlobalStyleBar({
        global_indices: [
            { symbol: "znb_KOSPI", name: "韩国KOSPI", price: 5332.18, change_pct: 0.9, tag: "亚太盘中" },
            { symbol: "hf_NQ", name: "纳指期货", price: 27312.38, change_pct: -0.91, tag: "白天实时" },
            { symbol: "us.IXIC", name: "纳斯达克", price: 24800.05, change_pct: 1.31, tag: "美股", nav_market: "us", nav_symbol: "usixic" },
        ],
        defense_indices: [
            { symbol: "sh000922", name: "中证红利", price: 5467.08, decimals: 2, change_pct: -0.49 },
            { symbol: "sh512890", name: "红利低波", price: 1.242, decimals: 3, change_pct: -0.32 },
            { symbol: "sz399986", name: "中证银行", price: 8054.58, decimals: 2, change_pct: -0.11 },
            { symbol: "sh000932", name: "中证消费", price: 13168.54, decimals: 2, change_pct: 0.77 },
        ],
        style_compare: { available: true, spread_pct: -2.72, label: "防守避险", tone: "defense", detail: "测试对比" },
    });
    assert.match(element("globalOuterTicker").innerHTML, /韩国KOSPI/);
    assert.match(element("globalOuterTicker").innerHTML, /纳指期货/);
    assert.match(element("globalOuterTicker").innerHTML, /data-nav-symbol="usixic"/);
    assert.match(element("globalDefenseTicker").innerHTML, /红利低波/);
    assert.match(element("globalDefenseTicker").innerHTML, /1\.242/);
    assert.match(element("globalStyleSpread").textContent, /防守避险 -2\.72%/);
    assert.doesNotMatch(element("globalOuterTicker").innerHTML, /undefined|NaN|高胜率|多头期望/);
    assert.doesNotMatch(element("globalDefenseTicker").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // -----------------------------------------------------------------------
    // 12. 共振攻击图谱选股 (v4.3.0) 工作区挂载、迷你SVG高亮与契约回归
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('id="atlasWorkspace"'));
    assert.ok(allMarkup.includes('id="atlasTopologyChart"'));
    assert.ok(allMarkup.includes('id="atlasWatchlistCard"'));
    assert.ok(allMarkup.includes('id="atlasCardsGrid"'));
    mainMod.switchWorkspace("atlas", { fromHash: true });
    assert.equal(element("atlasWorkspace").style.display, "flex");
    atlasMod.renderAtlasPage({
        mode: "live",
        target_date: "2026-12-02",
        updated_at: "2026-12-02 15:00:00",
        index_turn_time: "09:45",
        market_context: {
            window_code: "rebound_day1",
            window_label: "🟢 回调反弹第 1 天 · 破冰先手窗",
            window_desc: "测试窗口描述",
            position_hint: "25% ~ 40%",
            resonance_label: "右侧共振确认",
            indices: [{ symbol: "sh000001", name: "上证指数", today_pct: 1.25, prev_pct: -0.9, drawdown_15d_pct: -3.8 }],
        },
        summary: { total: 1, strict_pattern_count: 1, pattern_counts: { "1-1": 1, "2-2": 0, REVERSAL: 0, BREAKOUT: 0 } },
        graph: { categories: [{ name: "大盘转折" }, { name: "主攻板块" }, { name: "2-2 双阳接力" }, { name: "1-1 破冰首阳" }], nodes: [], links: [] },
        candidates: [{
            code: "600036", name: "招商银行", board_name: "银行", price: 38.5, pct: 4.2, ret2_pct: 4.5, vol_ratio: 1.65,
            float_yi: 750.0, amount_yi: 42.5, is_limit_up: false, buy_status: "可跟踪·分歧低吸", buy_tone: "buyable",
            primary_pattern: "1-1", primary_label: "🔥 1-1 破冰首阳", pattern_reason: "测试首阳说明",
            dip_zone: [37.4, 37.9], defense_price: 36.8, score: 82.5, sync_label: "🚀 领涨先手(早8分)",
            indicators: [{ key: "BBI", status: "bull", detail: "测试" }, { key: "SKDJ", status: "bull", detail: "测试" }],
            mini_kline: [
                { date: "2026-12-01", open: 36.8, high: 37.1, low: 36.6, close: 36.95, volume: 1000, bbi: 37.0, highlight: false },
                { date: "2026-12-02", open: 37.0, high: 38.6, low: 36.9, close: 38.5, volume: 2200, bbi: 37.3, highlight: true },
            ],
        }],
        watchlist: {
            total: 1,
            broken_count: 2,
            zone_counts: { in_dip_zone: 1, near_dip_zone: 0, strong_run: 0, near_defense: 0 },
            items: [{
                code: "600584", name: "长电科技", days_ago: 1, trigger_date: "2026-12-01", trigger_pct: 10.0,
                primary_pattern: "2-2", primary_label: "🚀 2-2 双阳接力",
                price: 57.5, pct: -0.58, since_trigger_pct: -0.58, excess_vs_sh_pct: 0.42,
                amount_yi: 42.0, float_yi: 1020.0, dip_zone: [56.2, 57.8], defense_price: 54.6,
                zone_code: "in_dip_zone", zone_label: "🎯 正处分歧低吸区", zone_hint: "承接观察", dist_to_defense_pct: 5.31,
            }],
        },
        backtest: { available: true, sample_from: "2016-01-01", sample_to: "2026-12-01", trigger_days: 50, cost_pct: 0.25, strategies: [{ key: "1-1", label: "🔥 1-1 破冰首阳", status: "insufficient_data", n: 2 }] },
    });
    assert.match(element("atlasWindowLabel").textContent, /回调反弹第 1 天/);
    assert.match(element("atlasCardsGrid").innerHTML, /招商银行/);
    assert.match(element("atlasCardsGrid").innerHTML, /1-1 破冰首阳/);
    assert.match(element("atlasCardsGrid").innerHTML, /37\.40 ~ 37\.90/);
    assert.match(element("atlasCardsGrid").innerHTML, /stroke-dasharray="3 2"/);
    assert.match(element("atlasWatchlistBody").innerHTML, /长电科技/);
    assert.match(element("atlasWatchlistBody").innerHTML, /正处分歧低吸区/);
    assert.match(element("atlasWatchlistBrokenHint").textContent, /跌破结构防守线 2 只/);
    assert.doesNotMatch(element("atlasWatchlistBody").innerHTML, /undefined|NaN|高胜率|多头期望/);
    assert.doesNotMatch(element("atlasCardsGrid").innerHTML, /undefined|NaN|高胜率|多头期望/);
    assert.doesNotMatch(element("atlasBtTableWrap").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // 无个股节点时应渲染清晰空态提示而非异常图谱
    atlasMod.renderAtlasPage({
        mode: "history",
        target_date: "2026-11-27",
        market_context: { window_label: "🟡 震荡偏强", indices: [] },
        summary: { total: 0, strict_pattern_count: 0, pattern_counts: {} },
        graph: { categories: [], nodes: [], links: [] },
        candidates: [],
        backtest: { available: false, message: "测试空态" },
    });
    assert.match(element("atlasTopologyChart").innerHTML, /暂无命中的中大盘个股/);
    assert.match(element("atlasCardsGrid").innerHTML, /暂无命中该图谱的标的/);

    // -----------------------------------------------------------------------
    // 13. v4.4.0 闭环进化（大盘/美股BBI与7副图、个股图谱叠加、明日重点摘要、自选抽屉、双口径体检）
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('id="globalWatchlistBtn"'));
    assert.ok(allMarkup.includes('id="globalWatchlistBadge"'));
    assert.ok(allMarkup.includes('class="macro-indicator-bar"'));
    assert.ok(allMarkup.includes('data-mlayer="bbi"'));
    for (const sub of ["MACD", "VOL", "SKDJ", "KDJ", "DMI", "MFI", "OBV"]) {
        assert.ok(allMarkup.includes(`data-msub="${sub}"`), `missing macro subchart ${sub}`);
    }
    assert.ok(allMarkup.includes('id="stockAtlasBadge"'));
    assert.ok(allMarkup.includes('id="stockWatchlistBtn"'));
    assert.ok(allMarkup.includes('id="layerAtlas"'));
    assert.ok(allMarkup.includes('id="atlasBtToggleBtn"'));
    assert.ok(allMarkup.includes('id="atlasBtDetailBody"'));
    assert.ok(allMarkup.includes('id="atlasBtRegimeTabs"'));

    stockMod.renderStockSummary({
        code: "600584", name: "长电科技", industry: "半导体", price: 62.32, change_pct: 4.5,
        turnover: 5.2, chips: { profit_ratio: 91, concentration_90: 8.5 },
        prediction: { weekly_trend_text: "多头排列" },
        atlas_context: {
            in_picks: true, in_watchlist: true, primary_pattern: "2-2", primary_label: "🚀 2-2 双阳接力",
            zone_label: "🚀 强势延续加速", dip_zone: [56.4, 57.5], defense_price: 54.0,
        },
    });
    assert.match(element("stockAtlasBadge").textContent, /2-2 双阳接力/);
    assert.equal(element("layerAtlasWrap").style.display, "inline-flex");

    mainMod.switchWorkspace("focus", { fromHash: true });
    reportFocusMod.renderFocusReport({
        base_date: "2026-12-02", focus_date: "2026-12-03", focus_word: "明日", focus_weekday: "周四", today_weekday: "周三",
        global: { tone: { label: "偏暖", lines: [] }, news: [] },
        a_share: { state: { label: "震荡偏强", tone: "up" }, summary: [], policy: [] },
        sectors: [], hot_themes: [], watch: [], risk: [],
        atlas_summary: {
            available: true, stage_label: "🟢 回调反弹第 1 天", watchlist_total: 12, broken_count: 1,
            sectors: [{ name: "半导体", pct: 3.2 }],
            watchlist_top: [{
                code: "600584", name: "长电科技", primary_pattern: "2-2", primary_label: "🚀 2-2 双阳接力",
                zone_label: "🎯 正处分歧低吸区", price: 57.2, pct: -0.5, dip_zone: [56.4, 57.5], defense_price: 54.0,
            }],
        },
    });
    assert.match(element("focusSections").innerHTML, /focusAtlasSection/);
    assert.match(element("focusSections").innerHTML, /长电科技/);
    assert.doesNotMatch(element("focusSections").innerHTML, /undefined|NaN|高胜率|多头期望/);

    atlasMod.renderAtlasPage({
        mode: "live", target_date: "2026-12-02",
        market_context: { window_label: "🟢 回调反弹第 1 天", indices: [] },
        summary: { total: 0, strict_pattern_count: 0, pattern_counts: {} },
        graph: { categories: [], nodes: [], links: [] },
        candidates: [],
        backtest: {
            available: true, sample_from: "2020-01-01", sample_to: "2026-12-02", trigger_days: 40, cost_pct: 0.25,
            dual_comparison: {
                all: {
                    "2-2": {
                        pattern: "2-2", label: "🚀 2-2 双阳接力",
                        chase_next_open: { status: "ok", n: 120, ret_3d_median: 1.2, ret_5d_median: 2.1, ret_10d_median: 3.4, pos_rate_5d_pct: 58.0, max_dd_5d_median: -3.2, stop_trigger_rate_pct: 18.5 },
                        dip_3d_entry: { status: "ok", n: 85, attempts: 120, fill_rate_pct: 70.8, ret_3d_median: 1.8, ret_5d_median: 2.9, ret_10d_median: 4.1, pos_rate_5d_pct: 63.5, max_dd_5d_median: -2.1, stop_trigger_rate_pct: 12.0 },
                    },
                    "1-1": { pattern: "1-1", label: "🔥 1-1 破冰首阳", chase_next_open: { status: "insufficient_data", n: 2 }, dip_3d_entry: { status: "insufficient_data", n: 1 } },
                },
            },
            caveats: ["客观统计披露"],
        },
    });
    assert.match(element("atlasBtTableWrap").innerHTML, /起爆次日开盘直追/);
    assert.match(element("atlasBtTableWrap").innerHTML, /3日内回踩分歧低吸区介入/);
    assert.match(element("atlasBtTableWrap").innerHTML, /70\.8%/);
    assert.doesNotMatch(element("atlasBtTableWrap").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // -----------------------------------------------------------------------
    // 10. 个股详情快捷返回来源页 + 历史栈 + 速览抽屉事件与 DOM 契约回归
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('id="stockOriginBar"'));
    assert.ok(allMarkup.includes('id="stockBackOriginBtn"'));
    mainMod.switchWorkspace("atlas", { fromHash: true });
    storeMod.store.selectedDate = null;
    mainMod.switchWorkspace("stock", { code: "300394", historyMode: "push" });
    assert.equal(storeMod.store.lastNonStockOrigin?.tabKey, "atlas");
    assert.equal(storeMod.store.lastNonStockOrigin?.label, "图谱选股");
    assert.equal(element("stockOriginBar").style.display, "flex");
    assert.match(element("stockBackOriginBtn").textContent, /返回图谱选股/);

    // 在个股页内切第二只股票，不应覆盖最初来源工作区
    mainMod.switchWorkspace("stock", { code: "300502", historyMode: "push" });
    assert.equal(storeMod.store.lastNonStockOrigin?.tabKey, "atlas");
    storeMod.returnToOriginWorkspace();
    assert.equal(storeMod.store.activeTab, "atlas");

    // 校验速览事件与 DOM 抽屉生命周期
    const drawerMod = await import("./core/stock_drawer.js");
    drawerMod.initStockQuickDrawer();
    storeMod.openStockQuickView("300394");
    assert.equal(drawerMod.isStockQuickDrawerOpen(), true);
    assert.equal(element("stockQuickDrawer").style.display, "flex");
    assert.match(element("sqdWatchlistBtn").textContent, /自选/);
    drawerMod.closeStockQuickDrawer();
    assert.equal(drawerMod.isStockQuickDrawerOpen(), false);
    assert.equal(element("stockQuickDrawer").style.display, "none");

    // -----------------------------------------------------------------------
    // 11. 个股「⚡ 分时做T」切换、诊断条与抽屉渲染契约
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('data-period="intraday_t"'));
    assert.ok(allMarkup.includes('id="intradayTEnvBar"'));
    assert.ok(allMarkup.includes('id="intradayTSignalsCard"'));
    const tChartMod = await import("./core/intraday_t_chart.js");
    const envHtml = tChartMod.renderIntradayTEnvHtml({
        available: true,
        granularity: "1m",
        is_replay: false,
        benchmark: { name: "创业板指", sync_label: "同步共振", rs_diff_pct: 1.45 },
        environment: { label: "🟢 适宜双向做 T", tone: "ok", desc: "测试描述", amplitude_pct: 3.8, bias_thr_pct: 1.8, current_bias_pct: -1.5, above_vwap_pct: 52.0 },
    });
    assert.match(envHtml, /适宜双向做 T/);
    assert.doesNotMatch(envHtml, /高胜率|多头期望/);

    // -----------------------------------------------------------------------
    // 12. 艾略特波浪 ABC 按需图层（默认关闭 + 点击开启）与周期底部阶梯雷达回归
    // -----------------------------------------------------------------------
    assert.ok(allMarkup.includes('data-mlayer="wave"'));
    assert.ok(allMarkup.includes('id="layerWave"'));
    assert.ok(allMarkup.includes('id="macroWaveBanner"'));
    assert.ok(allMarkup.includes('id="usMacroWaveBanner"'));
    assert.ok(allMarkup.includes('id="stockWaveBanner"'));
    assert.ok(allMarkup.includes('id="subTabBottomSignal"'));
    assert.ok(allMarkup.includes('id="macroBottomView"'));
    // 默认未勾选，禁止在 markup 中出现 checked 的波浪复选框
    assert.doesNotMatch(allMarkup, /data-mlayer="wave"\s+checked/);
    assert.doesNotMatch(allMarkup, /id="layerWave"\s+checked/);

    const waveChartMod = await import("./core/wave_chart.js");
    const sampleWave = {
        available: true,
        structure_type: "correction_abc_down",
        structure_label: "调整浪 A-B-C 结构",
        current_wave: "C浪在途演化 (C≈0.85×A)",
        zigzag_pct: 3.5,
        pivots: [
            { index: 0, date: "2026-11-01", price: 3400, kind: "H", label: "0", wave_group: "abc", confirmed: true },
            { index: 1, date: "2026-11-10", price: 3150, kind: "L", label: "A", wave_group: "abc", confirmed: true },
            { index: 2, date: "2026-11-20", price: 3300, kind: "H", label: "B", wave_group: "abc", confirmed: true },
            { index: 3, date: "2026-12-02", price: 3088, kind: "L", label: "C?", wave_group: "abc", confirmed: false },
        ],
        abc_summary: {
            direction: "down",
            a_start: 3400, a_end: 3150, b_end: 3300, c_current: 3088,
            b_retrace_ratio: 0.6, c_vs_a_ratio: 0.848, c_0618_target: 3145.5, c_1000_target: 3050.0,
        },
        key_levels: [
            { name: "C=1.000×A 等长核心位", price: 3050.0, role: "support", desc: "等长位", show_on_chart: true },
            { name: "B浪颈线反转确认位", price: 3300.0, role: "confirm", desc: "颈线", show_on_chart: true },
        ],
        summary: "A浪下探3150，B浪反弹至3300，当前C浪在途演化。",
        disclaimer: "客观几何测算，仅供参考。",
    };
    const sampleDates = ["2026-11-01", "2026-11-10", "2026-11-20", "2026-12-02"];
    const sampleK = sampleDates.map((d, idx) => ({
        date: d, open: 3200 - idx * 20, close: 3190 - idx * 20, low: 3080, high: 3410,
        volume: 100000, ma5: 3200, ma20: 3250, ma60: 3300, bbi: 3220, boll_upper: 3420, boll_lower: 3060,
        macd_dif: -10, macd_dea: -8, macd_hist: -4,
    }));

    // 默认关闭波浪层：不生成波浪折线且 banner 隐藏
    macroMod.CN_MACRO_PANEL.layers = { levels: true, boll: true, bbi: true, wave: false };
    macroMod.CN_MACRO_PANEL.data = { wave_data: sampleWave, all_wave_data: { "240": sampleWave } };
    macroMod.renderMacroKlineChart(sampleK, { supports: [], resistances: [] }, macroMod.CN_MACRO_PANEL);
    assert.equal(element("macroWaveBanner").style.display, "none");
    assert.equal(capturedMacroKlineOption.series.some((s) => String(s.name || "").includes("调整浪")), false);

    // 点击开启波浪层：立即叠加 ABC 折线、拐点标注与点位解析卡
    macroMod.CN_MACRO_PANEL.layers.wave = true;
    macroMod.renderMacroKlineChart(sampleK, { supports: [], resistances: [] }, macroMod.CN_MACRO_PANEL);
    assert.equal(element("macroWaveBanner").style.display, "block");
    assert.match(element("macroWaveBanner").innerHTML, /调整浪 A-B-C 结构/);
    assert.match(element("macroWaveBanner").innerHTML, /3050\.00/);
    assert.equal(capturedMacroKlineOption.series.some((s) => String(s.name || "").includes("调整浪")), true);
    const waveOv = waveChartMod.buildWaveChartOverlays(sampleWave, sampleDates);
    assert.equal(waveOv.markPoints.length, 4);
    assert.equal(waveOv.markLines.length, 2);

    // 周期底部与点火雷达渲染断言
    macroMod.renderBottomSignalPanel({
        available: true,
        is_replay: false,
        asof_date: "2026-12-04",
        close: 3089.0,
        change_pct: 0.12,
        stage: "MARKET_BOTTOM_EVE",
        stage_label: "🕯️ 市场底前夜 · T-1 左侧提前建仓",
        stage_short: "🕯️ 市场底前夜",
        stage_tone: "eve",
        target_pos: "25% ~ 40%",
        action: "分批打入底仓",
        stage_reason: "地量窒息与旗手抗跌命中",
        context: { dd60_pct: -9.1, dd120_pct: -10.5, pos_250_pct: 18.0, wave_desc: "C浪到位" },
        policy_anchor: { date: "2026-11-20", title: "重磅宽松政策落地" },
        left_clues: [{ key: "liquidity_dryup", name: "极致地量窒息", hit: true, status: "hit", value: "38%", rule: "缩量" }],
        left_hit_count: 3,
        left_avail_count: 6,
        ignition_signals: [{ key: "volume_surge", name: "同刻爆量突围", hit: false, value: "0.85x", rule: ">=1.40x" }],
        ignition_hit_count: 0,
        ladder_plan: [{ step: "阶段 2 · 市场底前夜", active: true, trigger: "命中3项", pos: "25%~40%", targets: "宽基+旗手", discipline: "分批低吸" }],
        backtest: { status: "ok", eve: { status: "insufficient_data", n: 2, reason: "样本不足" }, ignition: { status: "insufficient_data", n: 1, reason: "样本不足" }, recent_events: [] },
        disclaimer: "客观规则归类，不构成收益承诺。",
    });
    assert.match(element("bottomHeroBox").innerHTML, /市场底前夜/);
    assert.match(element("bottomLeftCluesGrid").innerHTML, /极致地量窒息/);
    assert.match(element("macroBottomSignalLink").innerHTML, /25% ~ 40%/);
    assert.doesNotMatch(element("bottomHeroBox").innerHTML + element("macroWaveBanner").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // P0-9 & P1-18: 前端 Wilder RSI 与 MRDI 边界防复发断言
    const indMod = await import("./core/indicators.js");
    const mrdiEngineMod = await import("./pages/mrdi/engine.js");
    const mrdiPageMod = await import("./pages/mrdi/index.js");
    const flatCloses = new Array(25).fill(100);
    const upCloses = Array.from({ length: 25 }, (_, i) => 100 + i);
    const flatRsi = indMod.calcRSI(flatCloses, 14);
    const upRsi = indMod.calcRSI(upCloses, 14);
    assert.equal(flatRsi[flatRsi.length - 1], 50, "平盘序列 Wilder RSI 必须为 50");
    assert.equal(upRsi[upRsi.length - 1], 100, "纯涨序列 Wilder RSI 必须为 100");
    const maxScore = mrdiEngineMod.scoreMrdiRdCd({
        rsi: 10, j: -5, deviation: -8, hist: -0.2, prevHist: -0.5,
        consecutiveDown: 6, consecutiveUp: 0, volRatio: 0.4, chg5d: -12,
    });
    assert.ok(maxScore.rd <= 100 && maxScore.cd <= 100, "MRDI RD/CD 得分必须钳位在 [0, 100]");
    const flatK = Array.from({ length: 50 }, (_, i) => ({
        date: `2026-10-${String((i % 28) + 1).padStart(2, "0")}`,
        open: 3000, close: 3000, high: 3000, low: 3000, volume: 0,
    }));
    const flatMrdi = mrdiEngineMod.calculateMRDI(flatK);
    assert.equal(flatMrdi.rd, 0, "无成交平盘不应触发缩量超跌加分");
    assert.equal(flatMrdi.rdPct, "0.0", "RD=0 时严格小于分位必须为 0.0%");
    mrdiPageMod.renderMrdiLevels({ supports: [], resistances: [] }, flatK);
    assert.match(element("mrdiSupportList").innerHTML, /暂无有效支撑带/);
    assert.match(element("mrdiResistanceList").innerHTML, /暂无有效压力带/);

    // v4.8.0: 机构资金建仓/出逃警示卡、FLOW 副图按钮与盘中龙虎榜机构榜契约
    const stockPageMod = await import("./pages/stock/index.js");
    const intradayPageMod = await import("./pages/intraday/index.js");
    assert.ok(stockTemplate.includes('data-sub="FLOW"'), "缺少个股机构资金 FLOW 副图按钮");
    assert.ok(stockTemplate.includes('id="stockSmartMoneyCard"'), "缺少个股机构资金警示卡容器");
    assert.ok(intradayTemplate.includes('id="intradayOrgLeaderboardSection"'), "缺少盘中龙虎榜机构席位榜单容器");

    stockPageMod.renderSmartMoneyCard({
        available: true,
        state: "HEAVY_EXIT",
        state_label: "🚨 机构大幅出逃",
        alert_level: "danger",
        score: -58.5,
        is_replay: false,
        headline: "高位大单持续撤离，存在机构大幅出逃风险",
        action_hint: "严控仓位，借反弹逢高减仓",
        evidences: [{ dim: "资金剪刀差", tone: "danger", text: "近5日主力净流出 -3200万" }],
        metrics: { main_net_1d_wan: -1200, main_net_5d_wan: -3200, main_ratio_5d_pct: -4.2, main_net_20d_wan: -5500, retail_net_5d_wan: 2600, lhb_org_net_30d_wan: -4500, pos_120_pct: 88 },
        lhb_records: [{ date: "2026-12-04", net_buy_wan: -4500, buy_times: 1, sell_times: 4 }],
        disclaimer: "口径声明：分档大单属代理估算。",
    });
    assert.equal(element("stockSmartMoneyCard").style.display, "block");
    assert.match(element("stockSmartMoneyCard").innerHTML, /机构大幅出逃/);
    assert.doesNotMatch(element("stockSmartMoneyCard").innerHTML, /undefined|NaN|高胜率|多头期望/);

    intradayPageMod.renderIntradayOrgLeaderboard({
        available: true,
        trade_date: "2026-12-04",
        total_org_net_yi: 1.83,
        single_day_org_net_yi: -0.7,
        buy_count: 23,
        sell_count: 23,
        single_day_buy_count: 16,
        single_day_sell_count: 13,
        org_buy_top: [{ code: "300750", name: "宁德时代", change_pct: 6.5, net_buy_wan: 15000, buy_times: 3, sell_times: 1, is_multi_day: true }],
        org_sell_top: [{ code: "300308", name: "中际旭创", change_pct: -4.2, net_buy_wan: -9000, buy_times: 1, sell_times: 3, is_multi_day: false }],
    });
    assert.match(element("intradayOrgBuyTable").innerHTML, /宁德时代/);
    assert.match(element("intradayOrgBuyTable").innerHTML, /多日/);
    assert.match(element("intradayOrgSellTable").innerHTML, /中际旭创/);
    assert.doesNotMatch(element("intradayOrgBuyTable").innerHTML + element("intradayOrgSellTable").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // v4.9.0: 全A主战场240股资金流雷达与日内45°出逃预警断言
    assert.ok(intradayTemplate.includes('id="intradayCoreFlowSection"'), "缺少全A主战场240股资金雷达容器");
    intradayPageMod.renderIntradayCoreFlow({
        available: true,
        trade_date: "2026-12-07",
        is_replay: false,
        is_realtime: false,
        primary_source: "ths_full",
        ths_flow: {
            available: true,
            total_industries: 90,
            total_stocks: 5666,
            total_in_yi: 4793.94,
            total_out_yi: 5033.50,
            total_net_yi: -239.61,
            inflow_industries: 42,
            outflow_industries: 48,
            is_final_close: true,
            closed_at: "2026-12-07 15:10:00",
            top_inflow_industries: [{ name: "白酒", change_pct: 4.29, net_yi: 23.48, in_yi: 100.68, out_yi: 77.2, stock_count: 19 }],
            top_outflow_industries: [{ name: "通信设备", change_pct: -3.58, net_yi: -59.99, in_yi: 200.0, out_yi: 259.99, stock_count: 85 }],
        },
        history_ledger: [
            { trade_date: "2026-12-07", net_source: "ths_full", source_label: "同花顺全A", total_net_yi: -239.61, total_in_yi: 4793.94, total_out_yi: 5033.50, inflow_industries: 42, outflow_industries: 48, top_in_name: "白酒", top_in_net_yi: 23.48, top_out_name: "通信设备", top_out_net_yi: -59.99, is_final_close: true, closed_at: "2026-12-07 15:10:00" },
            { trade_date: "2026-12-01", net_source: "em_full", source_label: "东财沪深", total_net_yi: -556.59, super_yi: -282.51, is_final_close: true },
        ],
        sample_count: 240,
        total_amt_yi: 6905.0,
        main_net_yi: 96.4,
        super_net_yi: 132.3,
        median_main_wan: 771,
        inflow_count: 123,
        outflow_count: 117,
        inflow_breadth_pct: 51.2,
        avg_change_pct: -1.73,
        market_state: "UNILATERAL_EXIT",
        market_state_label: "🚨 全A主力大幅净流出",
        market_alert_level: "danger",
        headline: "同花顺全A（90行业 / 5666股）主力资金大幅净流出 -239.61 亿",
        intraday_shape: { available: true, slope_45_exit: false, shape_label: "⚖️ 日内常规震荡分化" },
        top_inflow: [{ code: "688795", name: "摩尔线程", change_pct: 4.27, main_net_wan: 356400, total_amt_yi: 84.9 }],
        top_outflow: [{ code: "300308", name: "中际旭创", change_pct: -5.63, main_net_wan: -89200, total_amt_yi: 95.0 }],
        daily_series: [
            { date: "2026-12-01", main_net_yi: -102.0, em_net_yi: -556.59, display_net_yi: -556.59, net_source: "em_full", inflow_count: 98, outflow_count: 141, avg_change_pct: -0.93 },
            { date: "2026-12-04", main_net_yi: -59.0, display_net_yi: -59.0, net_source: "core_240", inflow_count: 88, outflow_count: 152, avg_change_pct: -2.23 },
            { date: "2026-12-07", main_net_yi: 96.4, ths_net_yi: -239.61, display_net_yi: -239.61, net_source: "ths_full", inflow_count: 123, outflow_count: 117, avg_change_pct: -1.73 },
        ],
    });
    assert.match(element("intradayCoreFlowSummary").innerHTML, /-239\.61亿/);
    assert.match(element("intradayCoreFlowHero").innerHTML, /-240亿/);
    assert.match(element("intradayCoreFlowHero").innerHTML, /同花顺收盘/);
    assert.match(element("intradayCoreFlowHero").innerHTML, /东财沪深/);
    assert.match(element("intradayCoreFlowHero").innerHTML, /-557亿/);
    assert.match(element("intradayCoreInflowTable").innerHTML, /白酒/);
    assert.match(element("intradayCoreOutflowTable").innerHTML, /通信设备/);
    assert.doesNotMatch(element("intradayCoreFlowHero").innerHTML + element("intradayCoreOutflowTable").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // v4.10.0: 异常放量突击选股工作区 & 雷达池 VOLUME_SURGE 双入口断言
    assert.ok(stockTemplate.includes('data-strategy="VOLUME_SURGE"'), "缺少个股雷达池 VOLUME_SURGE 策略按钮");
    assert.ok(stockTemplate.includes('id="screenerGotoVsBtn"'), "缺少雷达池自由调参跳转按钮");
    const miniSvg = volumeSurgeMod.buildMiniVolSvg([
        { date: "2026-12-03", ratio: 0.9, is_up: false, in_recent: false },
        { date: "2026-12-04", ratio: 2.8, is_up: true, in_recent: true },
    ]);
    assert.match(miniSvg, /<svg/);
    assert.match(miniSvg, /<rect/);
    volumeSurgeMod.renderVolumeSurgeData({
        available: true,
        asof_date: "2026-12-07",
        is_replay: false,
        is_projected: true,
        intraday_progress: 0.58,
        elapsed_minutes: 120,
        early_warning: false,
        universe_size: 800,
        params: { multiplier: 2.0, recent_days: 3, baseline_label: "前5日均量", mode_label: "🔥 有效放量进攻" },
        stage_counts: { ALL: 2, early: 1, mid: 0, late: 0, divergence: 1 },
        items: [{
            code: "600519", name: "贵州茅台", industry: "白酒", date: "2026-12-07",
            price: 1500.0, change_pct: 3.6, amount_yi: 42.5, turnover: 1.8,
            surge_ratio: 2.65, median_ratio: 2.7,
            stage: "early", stage_label: "🌱 起涨点", stage_tone: "early",
            stage_reason: "连续2天放量 · 启动累涨 +4.1%", behavior_tag: "🔥 底部倍量点火",
            pos_60_pct: 32.0, close_pos_pct: 88.0, defense_price: 1445.0, score: 84.5,
            vol_bars_10d: [{ date: "2026-12-07", ratio: 2.65, is_up: true, in_recent: true }],
        }],
    });
    assert.ok(volumeSurgeTemplate.includes('data-vs-stage="divergence"'), "放量选股缺少 divergence 阶段筛选按钮");
    assert.ok(volumeSurgeTemplate.includes('id="vsKpiDivergence"'), "放量选股缺少 divergence KPI 卡片");
    assert.equal(element("vsKpiEarly").textContent, "1");
    assert.equal(element("vsKpiDivergence").textContent, "1");
    assert.match(element("vsResultBody").innerHTML, /贵州茅台/);
    assert.match(element("vsResultBody").innerHTML, /起涨点/);
    assert.doesNotMatch(element("vsResultBody").innerHTML, /undefined|NaN|高胜率|多头期望/);
    volumeSurgeMod.renderVolumeSurgeBacktest({
        status: "sufficient_data",
        window: "2026-06-01 ~ 2026-12-01",
        cost_pct: 0.25,
        overall: { status: "sufficient_data", sample_count: 50, t1_median_pct: 0.5, t1_pos_rate_pct: 54, t3_median_pct: 1.1, t3_pos_rate_pct: 56, t5_median_pct: 1.6, t5_mean_pct: 1.8, t5_pos_rate_pct: 58, t10_median_pct: 2.4, t10_pos_rate_pct: 60, t5_max_dd_median_pct: -3.1 },
        by_stage: { early: { status: "sufficient_data", sample_count: 20, t1_median_pct: 0.8, t1_pos_rate_pct: 60, t3_median_pct: 1.6, t3_pos_rate_pct: 62, t5_median_pct: 2.1, t5_mean_pct: 2.3, t5_pos_rate_pct: 64, t10_median_pct: 3.1, t10_pos_rate_pct: 65, t5_max_dd_median_pct: -2.6 } },
        by_position: { low_pos: { status: "insufficient_data", sample_count: 5 }, high_pos: { status: "insufficient_data", sample_count: 4 } },
        caveats: ["含幸存者偏差"],
    });
    assert.match(element("vsBtContent").innerHTML, /起涨点阶段/);
    assert.doesNotMatch(element("vsBtContent").innerHTML, /undefined|NaN|高胜率|多头期望/);

    // -----------------------------------------------------------------------
    // 14. 盘中极致秒切、请求取消、SSE 安全降级、MRDI 零延迟复用与复盘惰性渲染回归
    // -----------------------------------------------------------------------
    const apiMod = await import("./core/api.js");
    const realtimeMod = await import("./core/realtime.js");

    // 14.1 createAbortableGuard 自动中止旧请求与 isAbortError 识别
    const guard = apiMod.createAbortableGuard();
    const r1 = guard.next();
    assert.equal(guard.isLatest(r1.token), true);
    const r2 = guard.next();
    assert.equal(guard.isLatest(r1.token), false);
    assert.equal(guard.isLatest(r2.token), true);
    if (r1.signal) assert.equal(r1.signal.aborted, true, "新请求必须自动中止旧请求 signal");
    guard.abort();
    if (r2.signal) assert.equal(r2.signal.aborted, true, "onLeave abort() 必须中止当前在途请求");
    assert.equal(apiMod.isAbortError({ name: "AbortError" }), true);
    assert.equal(apiMod.isAbortError(new Error("normal")), false);

    // 14.2 SSE realtime 模块在无 EventSource 环境安全降级，且订阅路由支持精确+通配
    realtimeMod.connectRealtime();
    assert.equal(realtimeMod.isRealtimeConnected(), false);
    const rtHits = [];
    const unsub1 = realtimeMod.subscribeChannel("macro:*", (ev) => rtHits.push(`wild:${ev.channel}`), { debounceMs: 5 });
    const unsub2 = realtimeMod.subscribeChannel("intraday", (ev) => rtHits.push(`exact:${ev.channel}`), { debounceMs: 5 });
    realtimeMod.__emitRealtimeForTest({ channel: "macro:sh000001" });
    realtimeMod.__emitRealtimeForTest({ channel: "intraday" });
    realtimeMod.__emitRealtimeForTest({ channel: "atlas" });
    await new Promise((r) => setTimeout(r, 30));
    unsub1();
    unsub2();
    assert.deepEqual(rtHits.sort(), ["exact:intraday", "wild:macro:sh000001"]);

    // 14.3 MRDI 切入时 0ms 直接复用 store.currentMacroData（无需等待网络请求）
    storeMod.store.selectedDate = null;
    storeMod.store.currentMacroSymbol = "sh000001";
    storeMod.store.currentMrdiSymbol = "sh000001";
    storeMod.store.currentMacroData = {
        symbol: "sh000001",
        update_time: "2026-12-18 10:30:05",
        current_price: 3350.0,
        asof_date: "2026-12-18",
        is_replay: false,
        daily_kline_full: Array.from({ length: 40 }, (_, i) => ({
            date: `2026-11-${String((i % 28) + 1).padStart(2, "0")}`,
            open: 3300 + i, close: 3310 + i, high: 3320 + i, low: 3290 + i, volume: 100000,
        })),
        clustered_levels: { supports: [], resistances: [] },
        timeframes: { "30": { score: 0.2, label: "偏强" }, "60": { score: 0.3, label: "偏强" }, "240": { score: 0.4, label: "偏多" } },
    };
    await mrdiPageMod.loadMrdiAnalysis("sh000001");
    assert.equal(element("mrdiUpdateTime").textContent, "2026-12-18 10:30:05", "MRDI 必须 0ms 复用同指数大盘缓存");

    // 14.4 复盘日报惰性维度渲染：默认只渲染 overview，不提前构建隐藏维度的卡片与图表
    element("reviewOverviewCards").innerHTML = "";
    element("reviewSentimentCards").innerHTML = "";
    reportReviewMod.renderReviewReport({
        date: "2026-12-18", weekday: "周五", generated_at: "2026-12-18 15:35:00",
        state: { tone: "up", label: "温和放量" }, headline: ["测试摘要"],
        indices: [{ symbol: "sh000001", name: "上证指数", close: 3350, pct: 0.8, pct5: 1.5, amount_yi: 4500 }],
        turnover: { amount_yi: 12000, label: "放量", change_pct: 8.2, prev_yi: 11000, series: [] },
        breadth: { available: true, up: 3500, down: 1500, up_ratio: 70.0 },
        limits: { limit_up: 66, limit_down: 3, broken: 8, seal_rate: 89.2, max_board: 5, continuous: 12, promotion_rate: 30.0 },
        limit_history: [],
    });
    assert.match(element("reviewOverviewCards").innerHTML, /上证指数/, "当前可见 overview 维度应立即渲染");
    assert.equal(element("reviewSentimentCards").innerHTML, "", "隐藏的 sentiment 维度不应在首屏同步渲染");
    reportReviewMod.switchReviewDim("sentiment");
    assert.match(element("reviewSentimentCards").innerHTML, /66/, "切换到 sentiment 维度后应按需惰性渲染");

    // -----------------------------------------------------------------------
    // 15. 个股详情跳转/名称兜底/防异常/返回原处 专项回归
    // -----------------------------------------------------------------------
    const stockMetaMod = await import("./core/stock_meta.js");
    // 15.1 个股模板初始态严禁硬编码“贵州茅台”，避免跳任意股票时错闪茅台标题
    assert.ok(!stockTemplate.includes("贵州茅台"), "stockTemplate 初始态不应硬编码贵州茅台");
    assert.ok(stockTemplate.includes('id="stockStatusBanner"'), "缺少内联错误/重试提示条 stockStatusBanner");
    assert.ok(stockTemplate.includes('id="stockChartLoadingMask"'), "缺少 K 线加载遮罩 stockChartLoadingMask");

    // 15.2 股票名称注册中心拒收占位名并跨页共享真实中文名
    assert.equal(stockMetaMod.isPlaceholderStockName("标的600584", "600584"), true);
    assert.equal(stockMetaMod.isPlaceholderStockName("600584", "600584"), true);
    assert.equal(stockMetaMod.isPlaceholderStockName("长电科技", "600584"), false);
    assert.equal(stockMetaMod.rememberStockName("688999", "标的688999"), "");
    stockMetaMod.rememberStockName("688999", "测试芯片", "半导体");
    assert.equal(stockMetaMod.resolveStockName("688999", "标的688999"), "测试芯片");
    assert.equal(stockMetaMod.resolveStockIndustry("688999"), "半导体");

    // 15.3 renderStockSummary 遇到占位名与缺失 price/change_pct 时不崩溃且优先显示已知中文名
    stockMod.renderStockSummary({
        code: "688999", name: "标的688999", industry: "", price: null, change_pct: undefined,
        turnover: null, chips: {}, prediction: {},
    });
    assert.equal(element("stockTitle").innerText, "测试芯片");
    assert.equal(element("stockIndustryBadge").innerText, "半导体");
    assert.equal(element("currentPrice").innerText, "--");
    assert.equal(element("changePct").innerText, "--%");

    // 15.4 renderLevelsMatrix 遇到缺字段条目时不崩溃
    stockMod.renderLevelsMatrix({
        supports: [{ label: "S1", center_price: null, price_range: null, stars: null, sources: null }],
        resistances: [{ label: "R1", center_price: 25.5, price_range: [25.0, 26.0], stars: 3, sources: ["前高"] }],
    });
    assert.match(element("levelsGrid").innerHTML, /25\.50元/);
    assert.doesNotMatch(element("levelsGrid").innerHTML, /NaN|undefined/);

    // 15.5 来源工作区快照记录 sourceCode / historyDepth，连续跳两只股不覆盖来源页且返回用 replace 不鬼打墙
    const historyOps = [];
    const origPush = globalThis.window.history.pushState;
    const origReplace = globalThis.window.history.replaceState;
    globalThis.window.scrollY = 920;
    globalThis.window.history.pushState = (st, _t, url) => {
        historyOps.push(["push", url, st]);
        globalThis.window.location.hash = url;
        globalThis.window.history.state = st;
    };
    globalThis.window.history.replaceState = (st, _t, url) => {
        historyOps.push(["replace", url, st]);
        globalThis.window.location.hash = url;
        globalThis.window.history.state = st;
    };
    try {
        mainMod.switchWorkspace("volume_surge", { fromHash: true });
        globalThis.window.scrollY = 920;
        mainMod.switchWorkspace("stock", { code: "688999", historyMode: "push" });
        assert.equal(storeMod.store.lastNonStockOrigin?.tabKey, "volume_surge");
        assert.equal(storeMod.store.lastNonStockOrigin?.sourceCode, "688999");
        assert.equal(storeMod.store.lastNonStockOrigin?.scrollY, 920);
        assert.equal(storeMod.store.lastNonStockOrigin?.historyDepth, 1);

        // 个股页内再切第二只股票：来源仍为 volume_surge，historyDepth 增为 2
        mainMod.switchWorkspace("stock", { code: "300308", historyMode: "push" });
        assert.equal(storeMod.store.lastNonStockOrigin?.tabKey, "volume_surge");
        assert.equal(storeMod.store.lastNonStockOrigin?.sourceCode, "688999");
        assert.equal(storeMod.store.lastNonStockOrigin?.historyDepth, 2);

        // 点击返回来源页：应使用 replaceState 切回 volume_surge，避免 pushState 造成后退鬼打墙
        historyOps.length = 0;
        storeMod.returnToOriginWorkspace();
        assert.equal(storeMod.store.activeTab, "volume_surge");
        assert.equal(historyOps.some(op => op[0] === "push"), false, "多级跳转返回不应再 pushState 制造历史循环");
        assert.equal(historyOps.some(op => op[0] === "replace" && op[1] === "#/volume-surge"), true);
    } finally {
        globalThis.window.history.pushState = origPush;
        globalThis.window.history.replaceState = origReplace;
        globalThis.window.scrollY = 0;
    }

    // 15.6 intraday_t 无分时数据时渲染清晰提示而非空白 clear()
    let lastOption = null;
    tChartMod.renderIntradayTChart({ setOption: (opt) => { lastOption = opt; }, clear: () => { throw new Error("不应只调用 clear() 留白屏"); } }, { available: false, message: "暂未获取到分时数据" });
    assert.ok(lastOption?.graphic?.length >= 1, "分时无数据时应渲染 graphic 空态文案");

    // -----------------------------------------------------------------------
    // 16. 响应式壳层、渐进式折叠、图表左防裁切与支撑压力标签防重叠回归
    // -----------------------------------------------------------------------
    const discMod = await import("./core/collapsible.js");
    const stockCacheMod = await import("./core/stock_analysis_cache.js");

    // 16.1 移动端底部 5 格导航 + 更多抽屉 DOM 契约 + 禁止在任意断点隐藏五大A股指数条
    assert.ok(shellHtml.includes('id="mobileBottomNav"'), "缺少移动端底部固定导航");
    assert.ok(shellHtml.includes('id="mobileMoreSheet"'), "缺少移动端更多抽屉");
    assert.ok(shellHtml.includes('id="hdrMoreBtn"'), "缺少桌面端更多菜单按钮");
    const respCss = fs.readFileSync(path.join(__dirname, "styles", "responsive.css"), "utf8");
    const baseCss = fs.readFileSync(path.join(__dirname, "styles", "base.css"), "utf8");
    const macroCss = fs.readFileSync(path.join(__dirname, "styles", "macro.css"), "utf8");
    assert.doesNotMatch(respCss, /\.market-ticker\s*\{\s*display\s*:\s*none/i, "严禁在任何视口隐藏五大 A 股核心指数条 .market-ticker");
    assert.doesNotMatch(respCss, /\.gsb-chip-price\s*\{\s*display\s*:\s*none/i, "严禁在窄屏隐藏外围/风格现价点位 .gsb-chip-price");
    assert.doesNotMatch(respCss, /\.chips-viewport\s*\{\s*display\s*:\s*none/i, "严禁在移动端强制隐藏默认勾选的筹码图 .chips-viewport");
    assert.doesNotMatch(macroCss, /(^|[\r\n])\s*\.macro-indicator-bar\s*\{\s*display\s*:\s*none/i, "严禁直接隐藏公共 .macro-indicator-bar（会误杀美股页副图/图层栏）");
    const stockCss = fs.readFileSync(path.join(__dirname, "styles", "stock.css"), "utf8");
    const compCss = fs.readFileSync(path.join(__dirname, "styles", "components.css"), "utf8");
    assert.match(baseCss, /\.market-ticker\s*\{[\s\S]*grid-template-columns:\s*repeat\(5,\s*minmax\(0,\s*1fr\)\)/, "桌面端 .market-ticker 应采用 5 列等宽自适应栅格");
    assert.match(respCss, /\.ticker-item:last-child:nth-child\(odd\)\s*\{[\s\S]*grid-column:\s*1\s*\/\s*-1/, "移动端 5 个指数时第 5 张应横跨整行避免半行留白");
    assert.match(stockCss, /\.charts-master-container\.no-chips\s*\{[\s\S]*grid-template-columns:\s*1fr/, "桌面端隐藏筹码图或切分时做T时 .charts-master-container.no-chips 应撑满单列");
    assert.match(compCss, /\.search-box-wrapper\.is-mobile-open\s+input[\s\S]*flex:\s*1/, "移动端弹出搜索框输入框应弹性撑满避免右侧留白");

    // 16.2 chartTheme() 启用 containLabel 防 Y 轴刻度左裁切
    assert.equal(formatMod.chartTheme().grid?.containLabel, true, "chartTheme 必须开启 containLabel 防止长数字 Y 轴裁切");

    // 16.3 collapsible.js 默认态、切换展开与无 localStorage 降级
    const mockDisc = createMockNode("discTest");
    mockDisc.dataset = { discKey: "test:panel", discDefault: "closed" };
    discMod.applyDisclosureState(mockDisc, false, { persist: false, resize: false, notify: false });
    assert.equal(discMod.isDisclosureOpen(mockDisc), false);
    discMod.applyDisclosureState(mockDisc, true, { persist: false, resize: false, notify: false });
    assert.equal(discMod.isDisclosureOpen(mockDisc), true);

    // 16.4 个股 K 线默认精简支撑压力短标签（仅标近端 2 级，保留全部 5 级线防重叠）
    const denseLevels = {
        supports: [1, 2, 3, 4, 5].map((i) => ({ label: `S${i}`, center_price: 70 - i, stars: 3, price_range: [69 - i, 71 - i] })),
        resistances: [1, 2, 3, 4, 5].map((i) => ({ label: `R${i}`, center_price: 80 + i, stars: 3, price_range: [79 + i, 81 + i] })),
    };
    const mk = stockCacheMod.buildStockKlineMarkings(
        { kline_chart_data: [], clustered_levels: denseLevels },
        "daily",
        { support: true, resistance: true, maxLabelCount: 2 }
    );
    assert.equal(mk.markLines.length, 10, "全部 10 条支撑压力参考线仍应保留绘制");
    const visibleLabels = mk.markLines.filter((l) => l.label?.show === true);
    assert.equal(visibleLabels.length, 4, "默认桌面仅应显示 S1/S2 与 R1/R2 共 4 个短标签");
    assert.equal(visibleLabels[0].label.formatter, "S1 69.00");

    console.log("PASS: ESM architecture, hash router, active-tab poller, modular CSS, score/ICE/factor/screener/news/intraday/journal/guide/resonance/rebound-picks/volume-pulse/atlas/realtime-perf/stock-nav/responsive-ux display regressions");
    process.exit(0);
}

main().catch((error) => {
    console.error(error);
    process.exit(1);
});

