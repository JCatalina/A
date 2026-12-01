export const reviewTemplate = `
        <main class="report-workspace report-red-green" id="reviewWorkspace">
            <section class="report-page-intro">
                <div>
                    <span class="report-eyebrow">A-SHARE · MULTI-DIM DAILY REVIEW</span>
                    <h1 class="report-page-title" id="reviewTitle">A股多维数据统计日报</h1>
                    <p class="report-page-desc" id="reviewMeta">自动化生成（盘前取上一交易日完整收盘数据）｜红涨绿跌</p>
                </div>
                <div class="report-live-status">
                    <span class="report-live-dot"></span>
                    <span id="reviewUpdateTime">同步中...</span>
                    <button type="button" class="report-refresh-btn" id="reviewRefreshBtn" title="立即刷新">
                        <i class="fa-solid fa-rotate"></i> 刷新
                    </button>
                </div>
            </section>
            <div class="report-state-bar" id="reviewStateBar"></div>
            <ul class="report-headline" id="reviewHeadline"></ul>
            <nav class="report-dim-tabs" id="reviewDimTabs" aria-label="八大维度">
                <button type="button" class="report-dim-tab active" data-dim="overview">市场概览</button>
                <button type="button" class="report-dim-tab" data-dim="sentiment">情绪</button>
                <button type="button" class="report-dim-tab" data-dim="north">北向</button>
                <button type="button" class="report-dim-tab" data-dim="sw">申万行业</button>
                <button type="button" class="report-dim-tab" data-dim="valuation">估值分位</button>
                <button type="button" class="report-dim-tab" data-dim="fear">恐贪指数</button>
                <button type="button" class="report-dim-tab" data-dim="margin">两融</button>
                <button type="button" class="report-dim-tab" data-dim="avgprice">平均股价</button>
            </nav>
            <div class="report-panels" id="reviewPanels">
                <section class="report-panel active" data-dim-panel="overview">
                    <div class="report-cards" id="reviewOverviewCards"></div>
                    <div class="report-chart" id="reviewTurnoverChart"></div>
                    <div class="report-chart" id="reviewIndexChart"></div>
                    <div class="report-table-wrap" id="reviewIndexTable"></div>
                </section>
                <section class="report-panel" data-dim-panel="sentiment">
                    <div class="report-cards" id="reviewSentimentCards"></div>
                    <div class="report-chart" id="reviewLimitChart"></div>
                    <div class="report-ladder" id="reviewLadder"></div>
                </section>
                <section class="report-panel" data-dim-panel="north">
                    <p class="report-note" id="reviewNorthNote"></p>
                    <div class="report-cards" id="reviewNorthCards"></div>
                    <div class="report-chart" id="reviewNorthChart"></div>
                </section>
                <section class="report-panel" data-dim-panel="sw">
                    <div class="report-cards" id="reviewSwCards"></div>
                    <div class="report-chart tall" id="reviewSwChart"></div>
                    <div class="report-table-wrap" id="reviewSwTable"></div>
                </section>
                <section class="report-panel" data-dim-panel="valuation">
                    <div class="report-cards" id="reviewValCards"></div>
                    <div class="report-chart" id="reviewValChart"></div>
                    <div class="report-table-wrap" id="reviewValTable"></div>
                </section>
                <section class="report-panel" data-dim-panel="fear">
                    <div class="report-cards" id="reviewFgCards"></div>
                    <div class="report-chart" id="reviewFgChart"></div>
                    <div class="report-table-wrap" id="reviewFgTable"></div>
                </section>
                <section class="report-panel" data-dim-panel="margin">
                    <p class="report-note" id="reviewMarginNote"></p>
                    <div class="report-cards" id="reviewMarginCards"></div>
                    <div class="report-chart" id="reviewMarginChart"></div>
                </section>
                <section class="report-panel" data-dim-panel="avgprice">
                    <div class="report-cards" id="reviewAvgCards"></div>
                    <div class="report-chart" id="reviewAvgChart"></div>
                    <div class="report-chart" id="reviewDistChart"></div>
                </section>
            </div>
            <footer class="report-footer">
                <p>A股复盘日报 · 自动化统计，不构成投资建议</p>
                <small>涨跌家数/平均股价依赖收盘存档；北向净买入自 2024-08-19 起停止披露日频数据，报表仅展示成交额。</small>
            </footer>
        </main>
`;

