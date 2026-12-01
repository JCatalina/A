/**
 * 次日预判与自动验证归因台账
 */
import { escapeHtml, rptPct, rptNum, rptCard } from "../../core/format.js";

export async function loadPredictionJournal() {
    const listEl = document.getElementById("journalList");
    if (!listEl) return;
    try {
        const res = await fetch("/api/prediction/journal");
        const js = await res.json();
        if (js.status !== "success" || !js.data) throw new Error(js.message || "台账加载失败");
        renderPredictionJournal(js.data);
    } catch (e) {
        listEl.innerHTML = `<div class="focus-empty report-error">${escapeHtml(e.message || String(e))}</div>`;
    }
}

export function renderPredictionJournal(data) {
    if (!data) return;
    const statsEl = document.getElementById("journalStats");
    const listEl = document.getElementById("journalList");
    const st = data.stats || {};
    if (statsEl) {
        statsEl.innerHTML = [
            rptCard("累计预判", `${st.total ?? 0} 期`, `已验证 ${st.verified ?? 0} · 待验证 ${st.pending ?? 0}`),
            rptCard("命中 / 部分 / 失误", `${st.hit ?? 0} / ${st.partial ?? 0} / ${st.miss ?? 0}`, "收盘后自动对照"),
            rptCard("方向命中率", st.direction_accuracy_pct != null ? `${rptNum(st.direction_accuracy_pct, 1)}%` : "—", "上证涨跌区间核对"),
            rptCard("情绪命中率", st.sentiment_accuracy_pct != null ? `${rptNum(st.sentiment_accuracy_pct, 1)}%` : "—", "升温/分化/退潮核对"),
        ].join("");
    }

    if (!listEl) return;
    const records = data.records || [];
    if (!records.length) {
        listEl.innerHTML = `<div class="focus-empty">暂无预判记录，点击右上角「⚡ 生成/更新当期预判」即可创建。</div>`;
        return;
    }

    listEl.innerHTML = records.map(rec => {
        const p = rec.prediction || {};
        const v = rec.verification;
        const a = rec.attribution;
        const isVer = rec.status === "verified" && v;
        const ov = isVer ? (v.overall_result || "—") : "待收盘验证";
        const ovCls = !isVer ? "pending" : (ov === "命中" ? "hit" : ov === "部分命中" ? "partial" : "miss");
        const act = (v && v.actual) || {};
        const sectors = (p.focus_sectors || []).map(s => `${escapeHtml(s.name)}(${escapeHtml(s.role || "")})`).join("、") || "—";
        const secChecks = (v && v.sector_checks) || [];
        const stageTxt = rec.stage ? ` · ${rec.stage}` : "";
        const initDiff = rec.initial_direction && rec.initial_direction !== p.index_direction
            ? `（盘后初版:${rec.initial_direction} → 隔夜美股修正:${p.index_direction}）` : "";

        return `
        <article class="journal-card status-${ovCls}">
            <header class="journal-card-head">
                <div class="journal-dates">
                    <strong>目标日：${escapeHtml(rec.target_date || "—")}</strong>
                    <small>基期：${escapeHtml(rec.base_date || "—")}${escapeHtml(stageTxt)} · 更新于 ${escapeHtml(rec.created_at || "—")}${escapeHtml(initDiff)}</small>
                </div>
                <span class="journal-result-badge ${ovCls}">${escapeHtml(ov)}</span>
            </header>

            <div class="journal-compare-grid">
                <div class="journal-col">
                    <h4>📌 预判内容</h4>
                    <ul>
                        <li>大盘方向：<b>${escapeHtml(p.index_direction || "—")}</b> <small>(${escapeHtml(p.expected_range || "—")})</small></li>
                        <li>情绪演变：<b>${escapeHtml(p.sentiment_trend || "—")}</b> · 量能：<b>${escapeHtml(p.volume_trend || "—")}</b></li>
                        <li>关注板块：${sectors}</li>
                        <li class="journal-rule-tip">口径：${escapeHtml(p.direction_rule || "")}</li>
                    </ul>
                    <div class="journal-drivers">
                        <div><b>外围依据：</b>${escapeHtml((p.external_drivers || []).join("；") || "—")}</div>
                        <div><b>内因依据：</b>${escapeHtml((p.internal_drivers || []).join("；") || "—")}</div>
                    </div>
                </div>

                <div class="journal-col">
                    <h4>📊 次日真实结果与核对</h4>
                    ${isVer ? `
                        <ul>
                            <li>上证实盘：<b>${rptNum(act.sh_close, 2)}</b> ${rptPct(act.sh_pct)}（实际：<b>${escapeHtml(act.index_direction || "—")}</b>）
                                <span class="journal-check ${v.direction_hit ? "ok" : "bad"}">${v.direction_hit ? "✓命中" : "✗偏离"}</span>
                            </li>
                            <li>情绪实盘：<b>${escapeHtml(act.sentiment_trend || "—")}</b>（涨停${act.limit_up ?? "—"} / 跌停${act.limit_down ?? "—"} / 昨涨停${rptPct(act.prev_zt_avg_pct)}）
                                <span class="journal-check ${v.sentiment_hit ? "ok" : "bad"}">${v.sentiment_hit ? "✓命中" : "✗偏离"}</span>
                            </li>
                            <li>量能实盘：${act.turnover_yi != null ? (act.turnover_yi / 10000).toFixed(2) + "万亿" : "—"} (${rptPct(act.turnover_chg_pct)} · ${escapeHtml(act.volume_trend || "—")})
                                <span class="journal-check ${v.volume_hit ? "ok" : "bad"}">${v.volume_hit ? "✓命中" : "✗偏离"}</span>
                            </li>
                            <li>板块检验：${secChecks.map(sc => `${escapeHtml(sc.name)} ${sc.pct != null ? rptPct(sc.pct) : "—"}`).join(" · ") || "—"}</li>
                        </ul>
                    ` : `<p class="journal-pending-note">目标交易日尚未收盘，15:15 后系统自动拉取收盘数据并完成对比验证与归因。</p>`}
                </div>
            </div>

            ${a ? `
                <div class="journal-attr-box">
                    <div class="journal-attr-lesson"><b>📝 复盘总结：</b>${escapeHtml(a.lesson || "")}</div>
                    <div class="journal-attr-cols">
                        <div>
                            <h5>🌍 外围原因检索</h5>
                            <ul>${(a.external_reasons || []).map(x => `<li>${escapeHtml(x)}</li>`).join("")}</ul>
                        </div>
                        <div>
                            <h5>🇨🇳 内因原因检索</h5>
                            <ul>${(a.internal_reasons || []).map(x => `<li>${escapeHtml(x)}</li>`).join("")}</ul>
                        </div>
                    </div>
                </div>
            ` : ""}
        </article>`;
    }).join("");
}

export function bindJournalEvents() {
    document.getElementById("journalGenerateBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try {
            await fetch("/api/prediction/generate?force=true", { method: "POST" });
            await loadPredictionJournal();
        } finally {
            btn.classList.remove("is-loading");
        }
    });
    document.getElementById("journalVerifyBtn")?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.classList.add("is-loading");
        try {
            const res = await fetch("/api/prediction/verify", { method: "POST" });
            const js = await res.json();
            if (js.status === "success" && js.data) renderPredictionJournal(js.data);
        } finally {
            btn.classList.remove("is-loading");
        }
    });
}

