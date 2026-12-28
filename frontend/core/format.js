/**
 * 通用格式化、HTML 转义与图表主题工具
 */

export function escapeHtml(str) {
    return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

export function rptPct(v, digits = 2) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    const s = (n > 0 ? "+" : "") + n.toFixed(digits) + "%";
    return `<span class="rpt-pct ${n > 0 ? "up" : n < 0 ? "down" : "flat"}">${s}</span>`;
}

export function rptNum(v, digits = 2, suffix = "") {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return Number(v).toFixed(digits) + suffix;
}

export function rptTone(v) {
    if (v == null || Number.isNaN(Number(v))) return "flat";
    const n = Number(v);
    return n > 0 ? "up" : n < 0 ? "down" : "flat";
}

export function rptCard(label, valueHtml, sub = "") {
    return `<div class="report-card"><div class="report-card-label">${escapeHtml(label)}</div>
      <div class="report-card-value">${valueHtml}</div>
      ${sub ? `<div class="report-card-sub">${sub}</div>` : ""}</div>`;
}

export function fmtSigned(v, digits = 2, suffix = "") {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return `${n > 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`;
}

export function fmtRatio(val) {
    return val != null && Number.isFinite(Number(val)) ? `${Number(val).toFixed(2)}x` : "—";
}

/**
 * 由证券代码推导市场后缀: 6/9/5开头沪市, 4/8/92开头北交所, 其余深市
 */
export function formatCodeBadge(code) {
    const c = String(code || "");
    if (c.startsWith("4") || c.startsWith("8") || c.startsWith("92")) return `${c}.BJ`;
    if (c.startsWith("6") || c.startsWith("9") || c.startsWith("5")) return `${c}.SH`;
    return `${c}.SZ`;
}

export function chartTheme() {
    return {
        textStyle: { color: "#334155", fontFamily: "Plus Jakarta Sans, Noto Sans SC, sans-serif" },
        grid: { left: 14, right: 20, top: 38, bottom: 28, containLabel: true },
        tooltip: { trigger: "axis" },
    };
}

