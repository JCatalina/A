export const guideTemplate = `
        <main class="report-workspace guide-workspace" id="guideWorkspace">
            <section class="report-page-intro">
                <div>
                    <span class="report-eyebrow">A-QUANT MASTER · BEGINNER TO PRO HANDBOOK</span>
                    <h1 class="report-page-title">专业指标解说与快速上手指南</h1>
                    <p class="report-page-desc">用大白话讲透系统全部核心指标：它从哪来、有什么用、专业交易员怎么看、哪些坑千万别踩——让金融小白也能快速看懂并上手整套系统。</p>
                </div>
                <div class="report-live-status">
                    <span class="guide-count-badge" id="guideCountText">共 32 项指标</span>
                </div>
            </section>

            <!-- 每日 4 步实战看盘流程 -->
            <section class="guide-section">
                <div class="guide-sec-head">
                    <h2>🧭 普通人每日 3 分钟看盘 4 步流程（SOP）</h2>
                    <span class="guide-sec-sub">点击每一步右侧入口，可直接跳到对应实战看板</span>
                </div>
                <div class="guide-sop-grid" id="guideSopGrid"></div>
            </section>

            <!-- 指标分类筛选与关键词检索 -->
            <section class="guide-section">
                <div class="guide-sec-head">
                    <h2>📖 全系统指标百科（大白话 · 来源 · 用处 · 专业用法 · 避坑）</h2>
                    <div class="guide-sec-head-right">
                        <span class="guide-sec-sub">默认收起，点击任意指标卡片展开完整解说</span>
                        <button type="button" class="report-refresh-btn guide-toggle-all-btn"
                            id="guideToggleAllBtn">展开全部</button>
                    </div>
                </div>
                <div class="guide-toolbar">
                    <div class="guide-cat-tabs" id="guideCategoryTabs"></div>
                    <div class="guide-search-wrap">
                        <input type="search" id="guideSearchInput" placeholder="搜指标/关键词，如 封板率 / 溢价 / MACD / R:R / 北向..."
                            autocomplete="off">
                    </div>
                </div>
                <div class="guide-cards-grid" id="guideCardsGrid"></div>
            </section>

            <!-- 小白 6 条防踩坑铁律 -->
            <section class="guide-section">
                <div class="guide-sec-head">
                    <h2>🚧 新手防踩坑 6 条铁律</h2>
                    <span class="guide-sec-sub">先学会少亏钱、管住手，再谈稳定赚钱</span>
                </div>
                <div class="guide-pitfalls-grid" id="guidePitfallsGrid"></div>
            </section>

            <footer class="report-footer">
                <p>A-QUANT MASTER · 系统指标与量化口径说明书（投教向，不构成任何投资建议）</p>
                <small>所有评分与风控规则均为客观盘面状态描述，任何技术指标均存在失效场景，请始终严格执行止损纪律。</small>
            </footer>
        </main>
`;

