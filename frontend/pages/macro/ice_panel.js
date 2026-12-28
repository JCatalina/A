/**
 * 大盘 10 日波动阈值穿越概率（冰点面板）
 */
import { createAbortableGuard, isAbortError } from "../../core/api.js";
import { store } from "../../core/store.js";

export const ICE_INDEX_NAMES = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sz399006": "创业板指",
    "sh000688": "科创50",
};

const iceGuard = createAbortableGuard();
const iceCache = new Map();
let lastIceSig = "";

export function abortIceRequest() {
    iceGuard.abort();
}

export async function loadIceRebound(symbol, opts = {}) {
    symbol = symbol || store.currentMacroSymbol || "sh000001";
    const dateStr = opts.date !== undefined ? opts.date : store.selectedDate;
    const silent = !!opts.silent;
    if (silent && dateStr) return;
    const cacheKey = `${symbol}:${dateStr || ""}`;
    const { token: requestId, signal } = iceGuard.next();

    if (symbol === store.currentMacroSymbol) {
        if (iceCache.has(cacheKey)) {
            // 已有同标的同日期缓存时不再先清空成 "--"，直接保持画面等待最新响应（失败仍严格清盘）
            if (!silent) renderIcePanel(iceCache.get(cacheKey));
        } else if (!silent) {
            renderIcePanel({ symbol, message: dateStr ? `正在读取 ${dateStr} 波动率回放…` : "正在读取历史估计…" });
        }
    }
    try {
        const qs = new URLSearchParams({ symbol });
        if (dateStr) qs.set("date", dateStr);
        const fetchOpts = signal ? { signal } : {};
        const res = await fetch(`/api/index/ice?${qs.toString()}`, fetchOpts);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        if (
            iceGuard.isLatest(requestId)
            && symbol === store.currentMacroSymbol
            && (store.selectedDate || null) === (dateStr || null)
        ) {
            const payload = { ...json, symbol };
            if (json.status === "success" && Number.isFinite(json.rebound_prob_10d_pct)) {
                iceCache.set(cacheKey, payload);
            } else {
                iceCache.delete(cacheKey);
            }
            const sig = `${cacheKey}|${payload.status}|${payload.update_time || ""}|${payload.rebound_prob_10d_pct ?? ""}|${payload.ice_score_0_100 ?? ""}|${payload.live_sentiment?.up_count ?? ""}`;
            if (!silent || sig !== lastIceSig || json.status !== "success") {
                lastIceSig = sig;
                renderIcePanel(payload);
            }
        }
    } catch (e) {
        if (isAbortError(e)) return;
        iceCache.delete(cacheKey);
        lastIceSig = "";
        if (iceGuard.isLatest(requestId) && symbol === store.currentMacroSymbol) {
            renderIcePanel({ symbol, message: "请求失败，历史估计暂不可用" });
        }
    }
}

export function renderIcePanel(json = {}) {
    json = json || {};
    const set = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
    set("iceIndexName", ICE_INDEX_NAMES[json.symbol] || json.symbol || ICE_INDEX_NAMES[store.currentMacroSymbol]);
    set("iceProbNum", "--");
    set("iceScoreVal", "--");
    set("iceUpdateTime", "--");
    ["iceCI", "iceLift", "iceFactors", "iceSentiment", "iceValidation", "iceDisclaimer",
        "iceSymmetry", "iceBand"].forEach(id => set(id, ""));
    const fill = document.getElementById("iceScoreFill");
    if (fill) fill.style.width = "0%";
    const liftEl = document.getElementById("iceLift");
    if (liftEl) liftEl.className = "ice-lift";

    const f = json.factors || {};
    if (json.status !== "success" || !Number.isFinite(json.rebound_prob_10d_pct)) {
        set("iceValidation", json.message || "概率暂不可用");
        set("iceDisclaimer", json.disclaimer || "仅供历史参考，不构成预测承诺或投资建议。");
        return;
    }

    const validation = json.validation || {};
    const validationLabels = {
        insufficient_oos: "样本外验证不足",
        no_oos_edge: "样本外未优于基率",
        positive_oos_skill: "样本外 Brier 评分优于基率（不保证未来表现）",
        validated_oos_skill: "样本外 Brier 优于基率且通过区块自助检验（不保证未来表现）",
    };
    const probabilityLabels = {
        vol_conditional_validated: "波动率条件化概率（样本外已验证）",
        vol_conditional_unvalidated: "波动率条件化概率（样本外未验证）",
        historical_estimate: "历史估计",
        insufficient_bin: "分箱样本不足，暂无概率估计",
        uncalibrated: "未校准，仅供历史参考",
    };
    const partitions = Number.isFinite(validation.partitions_positive) && Number.isFinite(validation.partitions)
        ? ` · 切分 ${validation.partitions_positive}/${validation.partitions} 为正` : "";
    set("iceValidation", `${probabilityLabels[json.probability_status] || "概率状态未提供或未知"} · ` +
        `${validationLabels[validation.status] || "样本外状态未提供或未知"} · ` +
        `样本外 n=${Number.isFinite(validation.n) ? validation.n : "--"}` +
        (Number.isFinite(validation.n_eff_overlap_adj) ? `（去重叠 ${validation.n_eff_overlap_adj}）` : "") +
        (Number.isFinite(validation.brier_skill) ? ` · Brier skill=${validation.brier_skill.toFixed(4)}` : "") +
        (Number.isFinite(validation.bootstrap_p_value) ? ` · p=${validation.bootstrap_p_value.toFixed(3)}` : "") +
        partitions);
    set("iceDisclaimer", json.disclaimer || "仅供历史参考，不构成预测承诺或投资建议。");
    set("iceUpdateTime", `${json.update_time || "--"} · 数据截至 ${json.asof_date || "--"}`);

    const prob = json.rebound_prob_10d_pct;
    if (Number.isFinite(prob)) {
        set("iceProbNum", prob.toFixed(1));
        if (Number.isFinite(json.drop_prob_10d_pct)) {
            set("iceSymmetry", `同口径下跌 ≥2.5% 概率 ${json.drop_prob_10d_pct.toFixed(1)}% · 模型只判波动幅度，不判方向`);
        }
        const hint = json.reliability_hint;
        if (hint && Number.isFinite(json.ci_low_pct) && Number.isFinite(json.ci_high_pct)) {
            set("iceCI", `历史上报出 ${hint.mean_pred_pct}% 时实际发生 ${hint.realized_pct}%` +
                `（样本 ${json.calib_bin ?? "--"}，Wilson 区间 ${json.ci_low_pct}~${json.ci_high_pct}%）`);
        }
        const lift = json.lift_vs_baseline_pp;
        if (Number.isFinite(lift) && Number.isFinite(json.baseline_rebound_pct) && liftEl) {
            liftEl.textContent = (lift >= 0 ? "高于历史无条件基线 " : "低于历史无条件基线 ")
                + Math.abs(lift).toFixed(1) + "pp (基线 " + json.baseline_rebound_pct + "%)";
            liftEl.className = "ice-lift " + (lift >= 0 ? "pos" : "neg");
        }
    }
    const band = json.band68_pct;
    if (Array.isArray(band) && band.every(Number.isFinite)) {
        const empirical = json.band_method === "pit_empirical_quantile_fhs";
        const coverage = (empirical ? json.band_coverage?.band_68_empirical : null) || json.band_coverage?.band_68;
        const b90 = json.band90_pct;
        set("iceBand", `10日 68% 波动区间 ${band[0]}% ~ +${band[1]}%` +
            (Array.isArray(b90) && b90.every(Number.isFinite) ? `，90% ${b90[0]}% ~ +${b90[1]}%` : "") +
            (coverage ? `（历史实际覆盖 ${coverage.realized_pct}%${empirical ? "，经验分位" : ""}）` : ""));
    }
    const sc = json.ice_score_0_100;
    if (Number.isFinite(sc)) {
        set("iceScoreVal", sc.toFixed(0) + " 分 · 仅状态描述");
        if (fill) fill.style.width = Math.max(0, Math.min(100, sc)) + "%";
    } else {
        set("iceScoreVal", "特征缺失");
    }
    const num = (v, digits = 2, sign = false) => Number.isFinite(v)
        ? (sign && v >= 0 ? "+" : "") + v.toFixed(digits) : "--";
    const chips = [
        `10日波动率 ${num(json.sigma10_pct, 1)}%`,
        `${num(f.price_ret20_pct, 2, true)}% / 20日`,
        `连跌 ${Number.isFinite(f.consec_down_days) ? f.consec_down_days : "--"} 日`,
        `量能比 ${num(f.volume_ratio_20d)}`,
        `融资5日 ${num(f.margin5d_pct, 2, true)}%`,
    ].map(t => `<span class="ice-chip">${t}</span>`).join("");
    const facEl = document.getElementById("iceFactors");
    if (facEl) facEl.innerHTML = chips;
    const s = json.live_sentiment || {};
    const count = value => Number.isFinite(value) ? value : "--";
    set("iceSentiment",
        `实时情绪: 上涨 ${count(s.up_count)} / 下跌 ${count(s.down_count)} · 涨停 ${count(s.limit_up)} / 跌停 ${count(s.limit_down)}` +
        (s.asof ? ` · 数据日 ${s.asof}` : ""));
}

