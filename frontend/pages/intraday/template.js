export const intradayTemplate = `
        <main class="report-workspace report-red-green intraday-workspace" id="intradayWorkspace">
            <section class="report-page-intro">
                <div>
                    <span class="report-eyebrow">A-SHARE · INTRADAY SENTIMENT &amp; RISK GATE</span>
                    <h1 class="report-page-title" id="intradayTitle">A股盘中情绪与昨日对比监控</h1>
                    <p class="report-page-desc" id="intradayMeta">实时追踪同刻成交量、昨涨停隔日溢价、连板生态、热点主攻与赚钱效应｜红涨绿跌｜情绪不稳不参与</p>
                </div>
                <div class="report-live-status">
                    <span class="intraday-phase-badge" id="intradayPhaseBadge">同步中</span>
                    <span class="report-live-dot"></span>
                    <span id="intradayUpdateTime">同步中...</span>
                    <label class="intraday-auto-toggle" title="盘中每45秒自动静默刷新">
                        <input type="checkbox" id="intradayAutoRefreshToggle" checked>
                        <span>自动刷新</span>
                    </label>
                    <button type="button" class="report-refresh-btn" id="intradayRefreshBtn" title="立即强制刷新实时数据">
                        <i class="fa-solid fa-rotate"></i> 刷新
                    </button>
                </div>
            </section>

            <!-- 历史回放覆盖率说明条（非实时模式展示） -->
            <div class="intraday-replay-banner" id="intradayReplayBanner" style="display: none;"></div>

            <!-- 1. 参与决策灯塔 + 情绪温度计 + 口径说明 -->
            <section class="intraday-hero-grid">
                <div class="intraday-decision-hero level-cautious" id="intradayDecisionHero">
                    <div class="intraday-hero-empty">正在评估盘中情绪与风控闸门…</div>
                </div>
                <div class="intraday-score-panel" id="intradayScorePanel">
                    <div class="intraday-hero-empty">正在计算6维情绪温度…</div>
                </div>
            </section>

            <!-- 2. 六大硬性风控熔断闸门 (每项显式标注判定口径) -->
            <section class="intraday-section">
                <div class="intraday-sec-head">
                    <h2>🛡️ 情绪稳定性风控闸门（带判定口径）</h2>
                    <span class="intraday-sec-sub">任一红灯熔断或处于分歧退潮期，系统自动判定「禁手观望 · 不参与」</span>
                </div>
                <div class="intraday-gates-grid" id="intradayGatesGrid"></div>
            </section>

            <!-- 3. 今日盘中 vs 上一交易日 核心数据对比 -->
            <section class="intraday-section">
                <div class="intraday-sec-head">
                    <h2>⚖️ 今日实时 vs 上一交易日 核心对比</h2>
                    <span class="intraday-sec-sub" id="intradayCompareSub">全维度对照（含同刻量能、隔日溢价、连板高度与亏钱效应）</span>
                </div>
                <div class="report-cards" id="intradayCompareCards"></div>
                <div class="intraday-style-bar" id="intradayStyleBar"></div>
                <section class="aqm-disclosure is-subtle" data-disc-key="intraday:compare_table" data-disc-default="closed">
                    <div class="aqm-disc-head">
                        <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                            <span class="aqm-disc-title">📋 全维度今昨指标对比明细表</span>
                            <span class="aqm-disc-caret">展开 ▾</span>
                        </button>
                    </div>
                    <div class="aqm-disc-body is-flush">
                        <div class="report-table-wrap aqm-table-scroll" id="intradayCompareTable"></div>
                    </div>
                </section>
            </section>

            <!-- 4. ECharts 分时量能对比 & 主力资金情绪轨迹 -->
            <section class="intraday-section">
                <div class="intraday-sec-head">
                    <h2>📈 分时量能与主力资金情绪轨迹</h2>
                    <button type="button" class="pulse-jump-btn" data-goto-volume-pulse>🫀 查看五指数(含中证1000)去U型分时量价脉搏 →</button>
                </div>
                <div class="intraday-charts-grid">
                    <div class="report-chart intraday-chart" id="intradayTurnoverChart"></div>
                    <div class="report-chart intraday-chart" id="intradayFlowMoodChart"></div>
                </div>
            </section>

            <!-- 5. 热点题材 / 资金净流入 / 主力主攻方向 -->
            <section class="intraday-section">
                <div class="intraday-sec-head">
                    <h2>🎯 主力主攻方向与热点资金追踪</h2>
                    <span class="intraday-sec-sub" id="intradayThemeNote">交叉融合主力净流入(45%) + 涨幅(30%) + 涨停共振(25%)</span>
                </div>
                <div class="intraday-attack-grid" id="intradayMainAttackGrid"></div>
                <div class="intraday-prev-track" id="intradayPrevHotTrack"></div>
                <div class="intraday-theme-tabs" id="intradayThemeTabs">
                    <button type="button" class="report-dim-tab active" data-theme-tab="concept_inflow">主力净流入概念</button>
                    <button type="button" class="report-dim-tab" data-theme-tab="concept_hot">盘中涨幅热点概念</button>
                    <button type="button" class="report-dim-tab" data-theme-tab="industry_flow">行业资金净流入 / 净流出</button>
                    <button type="button" class="report-dim-tab" data-theme-tab="zt_themes">涨停题材昨日对比</button>
                </div>
                <div class="report-table-wrap" id="intradayThemeTable"></div>
            </section>

            <!-- 5b. 全A全市场主力资金雷达（同花顺90行业全覆盖主口径，默认折叠按需展开） -->
            <section class="intraday-section aqm-disclosure" id="intradayCoreFlowSection" data-disc-key="intraday:core_flow" data-disc-default="closed">
                <div class="aqm-disc-head">
                    <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                        <span class="aqm-disc-title">🏛️ 全A全市场主力资金雷达（同花顺 90 行业全覆盖）</span>
                        <span class="aqm-disc-summary" id="intradayCoreFlowSummary">汇总中…</span>
                        <span class="aqm-disc-caret">展开 ▾</span>
                    </button>
                </div>
                <div class="aqm-disc-body">
                    <div class="intraday-panel-box" id="intradayCoreFlowHero">
                        <div class="intraday-hero-empty">正在聚合成交额前 240 核心标的资金净流入、中位数与 30m 形态…</div>
                    </div>
                    <div class="intraday-ecology-grid" style="margin-top: 12px;">
                        <div class="intraday-panel-box aqm-table-scroll" id="intradayCoreInflowTable"></div>
                        <div class="intraday-panel-box aqm-table-scroll" id="intradayCoreOutflowTable"></div>
                    </div>
                </div>
            </section>

            <!-- 5c. 全市场每日龙虎榜「机构专用」席位扫货 / 出逃榜（默认折叠） -->
            <section class="intraday-section aqm-disclosure" id="intradayOrgLeaderboardSection" data-disc-key="intraday:org_lb" data-disc-default="closed">
                <div class="aqm-disc-head">
                    <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                        <span class="aqm-disc-title">🏦 龙虎榜「机构专用」席位扫货 / 出逃榜</span>
                        <span class="aqm-disc-summary" id="intradayOrgSummary">加载中…</span>
                        <span class="aqm-disc-caret">展开 ▾</span>
                    </button>
                </div>
                <div class="aqm-disc-body">
                    <div class="intraday-ecology-grid">
                        <div class="intraday-panel-box aqm-table-scroll" id="intradayOrgBuyTable"></div>
                        <div class="intraday-panel-box aqm-table-scroll" id="intradayOrgSellTable"></div>
                    </div>
                </div>
            </section>

            <!-- 6. 接力生态明细（默认折叠，按需展开查看连板梯队/溢价/涨跌分布） -->
            <section class="intraday-section aqm-disclosure" data-disc-key="intraday:ecology" data-disc-default="closed">
                <div class="aqm-disc-head">
                    <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                        <span class="aqm-disc-title">🧱 连板梯队、隔日溢价与全A涨跌分布（今 vs 昨）</span>
                        <span class="aqm-disc-caret">展开 ▾</span>
                    </button>
                </div>
                <div class="aqm-disc-body">
                    <div class="report-chart intraday-eco-chart" id="intradayEcologyChart"></div>
                    <div class="intraday-ecology-grid">
                        <div class="intraday-panel-box" id="intradayLadderPanel"></div>
                        <div class="intraday-panel-box" id="intradayPremiumPanel"></div>
                    </div>
                    <div class="report-chart" id="intradayDistChart" style="margin-top: 12px;"></div>
                </div>
            </section>

            <footer class="report-footer">
                <p>A股盘中情绪监控 · 客观盘面统计与风控规则评估，不构成未来涨跌概率预测或投资建议</p>
                <small id="intradayDisclaimer">红涨绿跌；涨跌停与昨涨停池实时对比上一交易日，板块资金昨日对比在每日收盘自动存档后次日生效。</small>
            </footer>
        </main>
`;

