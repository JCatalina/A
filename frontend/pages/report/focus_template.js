export const focusTemplate = `
        <main class="report-workspace report-red-green" id="focusWorkspace">
            <section class="report-page-intro">
                <div>
                    <span class="report-eyebrow">A-SHARE · MORNING FOCUS BRIEF</span>
                    <h1 class="report-page-title" id="focusTitle">A股重点关注</h1>
                    <p class="report-page-desc" id="focusMeta">自动化晨报</p>
                </div>
                <div class="report-live-status">
                    <span class="report-live-dot"></span>
                    <span id="focusUpdateTime">同步中...</span>
                    <button type="button" class="report-refresh-btn" id="focusRefreshBtn" title="立即刷新">
                        <i class="fa-solid fa-rotate"></i> 刷新
                    </button>
                </div>
            </section>
            <div class="focus-sections" id="focusSections">
                <div class="focus-empty">正在生成晨报…</div>
            </div>
            <section class="focus-block journal-section aqm-disclosure" id="focusJournalSection" data-disc-key="focus:journal" data-disc-default="closed">
                <div class="aqm-disc-head" style="padding: 10px 14px;">
                    <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                        <span class="aqm-disc-title">五、次日预判与自动验证归因台账</span>
                        <span class="aqm-disc-caret">展开 ▾</span>
                    </button>
                </div>
                <div class="aqm-disc-body">
                    <div class="journal-head">
                        <div>
                            <p class="journal-sub">每日收盘自动验证前一日预判，并对命中/失误检索【外围】与【内因】原因留档</p>
                        </div>
                        <div class="journal-actions">
                            <button type="button" class="report-refresh-btn" id="journalGenerateBtn">⚡ 生成/更新当期预判</button>
                            <button type="button" class="report-refresh-btn" id="journalVerifyBtn">✅ 核对历史预判</button>
                        </div>
                    </div>
                    <div class="journal-stats" id="journalStats"></div>
                    <div class="journal-list" id="journalList">
                        <div class="focus-empty">正在加载预判与验证记录…</div>
                    </div>
                </div>
            </section>
            <footer class="report-footer">
                <p>明日重点关注 · 盘前自动化晨报，不构成投资建议</p>
                <small>板块与龙头由申万一级强弱、涨停题材与市值龙头自动挑选；MACD 状态基于日线计算。</small>
            </footer>
        </main>
`;

