export const stockTemplate = `
        <main class="main-workspace" id="stockWorkspace">

            <!-- 左侧核心分析看板 (占 70% 宽) -->
            <section class="left-chart-panel">
                <!-- 返回来源工作区导航条 -->
                <div class="stock-origin-bar" id="stockOriginBar" style="display: none;">
                    <button type="button" class="stock-back-btn" id="stockBackOriginBtn">← 返回来源页</button>
                    <span class="stock-origin-tip" id="stockOriginTip">浏览器后退键可逐级返回</span>
                </div>
                <!-- 个股主状态卡片 -->
                <div class="stock-summary-bar" id="stockSummaryBar">
                    <div class="stock-name-tag">
                        <h1 class="stock-title" id="stockTitle">--</h1>
                        <span class="stock-code-badge" id="stockCodeBadge">--</span>
                        <span class="stock-industry-badge" id="stockIndustryBadge">--</span>
                        <span class="stock-atlas-badge" id="stockAtlasBadge" style="display: none;"></span>
                        <button type="button" class="wl-star-btn" id="stockWatchlistBtn" title="加入或移出个人自选盯盘">⭐ 加自选</button>
                    </div>
                    <div class="stock-price-box">
                        <span class="current-price" id="currentPrice">--</span>
                        <span class="change-pct-badge" id="changePct">--%</span>
                    </div>
                    <div class="stock-metrics-group">
                        <div class="metric-item">
                            <span class="m-label">换手率</span>
                            <span class="m-val" id="metricTurnover">--%</span>
                        </div>
                        <div class="metric-item">
                            <span class="m-label">获利盘比例</span>
                            <span class="m-val" id="metricProfitRatio">--%</span>
                        </div>
                        <div class="metric-item">
                            <span class="m-label">90%筹码集中度</span>
                            <span class="m-val" id="metricConc90">--%</span>
                        </div>
                        <div class="metric-item is-wide-mobile">
                            <span class="m-label">周K大趋势</span>
                            <span class="m-val highlight" id="metricWeeklyTrend">--</span>
                        </div>
                    </div>
                </div>

                <!-- 图表控制与副图切换栏（默认精简主行，进阶副图与叠加层按需展开） -->
                <div class="chart-toolbar">
                    <div class="period-toggle-group">
                        <button class="tab-btn active" data-period="daily">日K</button>
                        <button class="tab-btn" data-period="weekly">周K</button>
                        <button class="tab-btn" data-period="intraday_t">⚡ 分时做T</button>
                    </div>
                    <div class="subchart-toggle-group" id="stockSubchartGroup">
                        <span class="sub-label">副图:</span>
                        <button class="sub-btn active" data-sub="MACD">MACD</button>
                        <button class="sub-btn" data-sub="KDJ">KDJ</button>
                        <button class="sub-btn" data-sub="VOL">成交量</button>
                    </div>
                    <button type="button" class="aqm-adv-toggle-btn" id="stockAdvToggleBtn" aria-expanded="false">⚙️ 指标与图层 ▾</button>

                    <!-- 可折叠进阶副图与主图叠加层面板 -->
                    <div class="aqm-adv-panel" id="stockAdvPanel">
                        <div class="aqm-adv-row subchart-toggle-group" id="stockSubchartAdvGroup">
                            <span class="aqm-adv-label">进阶副图:</span>
                            <button class="sub-btn" data-sub="SKDJ">SKDJ慢速</button>
                            <button class="sub-btn" data-sub="DMI">DMI趋势</button>
                            <button class="sub-btn" data-sub="MFI">MFI资金</button>
                            <button class="sub-btn" data-sub="OBV">OBV能量</button>
                            <button class="sub-btn" data-sub="FLOW">🏦 机构资金</button>
                        </div>
                        <div class="aqm-adv-row indicator-layers-group" id="stockKlineLayersGroup">
                            <span class="aqm-adv-label">主图叠加:</span>
                            <label class="layer-checkbox"><input type="checkbox" id="layerSupport" checked> <span>🟢 支撑带(S1-S5)</span></label>
                            <label class="layer-checkbox"><input type="checkbox" id="layerResistance" checked> <span>🔴 压力带(R1-R5)</span></label>
                            <label class="layer-checkbox"><input type="checkbox" id="layerBoll" checked> <span>布林通道</span></label>
                            <label class="layer-checkbox"><input type="checkbox" id="layerBbi" checked> <span>BBI多空线</span></label>
                            <label class="layer-checkbox" id="layerAtlasWrap" style="display: none;"><input type="checkbox" id="layerAtlas" checked> <span>🧭 图谱低吸/防守</span></label>
                            <label class="layer-checkbox wave-layer-toggle"><input type="checkbox" id="layerWave"> <span>🌊 波浪ABC</span></label>
                            <label class="layer-checkbox"><input type="checkbox" id="layerChips" checked> <span>右侧筹码图</span></label>
                        </div>
                    </div>
                </div>

                <!-- 内联加载/异常提示条（替代阻塞弹窗 alert） -->
                <div class="stock-status-banner" id="stockStatusBanner" style="display: none;"></div>

                <!-- 分时做T环境诊断条（仅 ⚡ 分时做T 模式显示） -->
                <div class="intraday-t-env-bar" id="intradayTEnvBar" style="display: none;"></div>

                <!-- K线与筹码分布图表容器 -->
                <div class="charts-master-container" id="stockChartsContainer" style="position: relative;">
                    <div class="stock-chart-loading" id="stockChartLoadingMask" style="display: none;">正在同步个股 K 线与多维结构位...</div>
                    <div class="kline-viewport" id="klineChart"></div>
                    <!-- 筹码分布横向侧挂图 -->
                    <div class="chips-viewport" id="chipsChart"></div>
                </div>
                <div class="wave-detail-banner" id="stockWaveBanner" style="display: none;"></div>

                <!-- 分时做T因果信号流水（仅 ⚡ 分时做T 模式显示） -->
                <div class="intraday-t-signals-card" id="intradayTSignalsCard" style="display: none;"></div>

                <!-- 机构资金建仓 / 出逃分析警示卡 -->
                <div class="smart-money-card" id="stockSmartMoneyCard" style="display: none;"></div>

                <!-- 关键支撑/压力带共振明细表（默认折叠，摘要显示核心 S1/R1） -->
                <section class="aqm-disclosure levels-detail-card-wrap" data-disc-key="stock:levels_matrix" data-disc-default="closed">
                    <div class="aqm-disc-head">
                        <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                            <span class="aqm-disc-title">🎯 多维支撑位与压力位共振解析矩阵</span>
                            <span class="aqm-disc-summary" id="stockLevelsSummary">主图仅标注近端核心位，点此展开全部 5 级明细</span>
                            <span class="aqm-disc-caret">展开 ▾</span>
                        </button>
                    </div>
                    <div class="aqm-disc-body">
                        <div class="levels-grid" id="levelsGrid">
                            <!-- 动态填充支撑与压力条目 -->
                        </div>
                    </div>
                </section>
            </section>

            <!-- 右侧决策与智能选股面板 (占 30% 宽) -->
            <aside class="right-decision-panel">

                <!-- 1. AI与量化走势概率预测罗盘 -->
                <div class="glass-card prediction-compass-card">
                    <div class="card-header">
                        <span class="header-badge">SCORE</span>
                        <h2>多头综合评分与交易信号</h2>
                    </div>

                    <!-- 评分主展示 -->
                    <div class="probability-hero-box">
                        <div class="prob-dial-wrap">
                            <div class="prob-gauge" id="probGaugeChart"></div>
                            <div class="prob-score-center">
                                <span class="prob-number" id="bullishProbNum">--</span>
                                <span class="prob-unit">分</span>
                                <span class="prob-subtext"
                                    title="0–100分技术规则评分，尚未校准为概率；旧字段仅作评分兼容，不代表未来收益">多头评分（未校准）</span>
                            </div>
                        </div>

                        <!-- 交易信号胶囊 -->
                        <div class="signal-capsule" id="signalCapsule">
                            <div class="signal-icon" id="signalIcon">⭐</div>
                            <div class="signal-info">
                                <div class="signal-title" id="signalTitle">正在计算中...</div>
                                <div class="signal-desc" id="signalDesc">综合多维技术特征计算中</div>
                            </div>
                        </div>
                    </div>

                    <!-- 历史相似形态对比栏 -->
                    <div class="historical-backtest-box">
                        <div class="ht-title" title="单股样本内价格路径描述，未完整建模交易执行；旧报告不适用于新版评分，不代表未来胜率">📊 历史相似形态命中率（样本内 ·
                            非可交易回测）：</div>
                        <div class="ht-grid">
                            <div class="ht-col">
                                <span class="ht-lbl">5日历史命中率</span>
                                <span class="ht-val" id="htWin5d">--%</span>
                            </div>
                            <div class="ht-col">
                                <span class="ht-lbl">10日历史命中率</span>
                                <span class="ht-val highlight" id="htWin10d">--%</span>
                            </div>
                            <div class="ht-col">
                                <span class="ht-lbl">20日历史命中率</span>
                                <span class="ht-val" id="htWin20d">--%</span>
                            </div>
                        </div>
                    </div>

                    <!-- 横截面因子分 (走前验证的量价因子模型, 仅为相对强弱的统计倾向) -->
                    <div class="historical-backtest-box factor-model-box" id="factorModelBox">
                        <div class="ht-title" id="factorTitle">🧮 横截面因子分位（走前验证 · 相对强弱倾向，非方向判断）</div>
                        <div class="ht-grid">
                            <div class="ht-col">
                                <span class="ht-lbl">池内综合分位</span>
                                <span class="ht-val highlight" id="factorPct">--</span>
                            </div>
                            <div class="ht-col">
                                <span class="ht-lbl">样本外 Rank-IC / t</span>
                                <span class="ht-val" id="factorIc">--</span>
                            </div>
                            <div class="ht-col">
                                <span class="ht-lbl">Q5 vs Q1 跑赢中位数概率</span>
                                <span class="ht-val" id="factorBeat">--</span>
                            </div>
                        </div>
                        <div class="ht-note" id="factorDrivers"></div>
                    </div>

                    <!-- 四维量化评分雷达图 -->
                    <div class="radar-chart-container" id="radarChart"></div>
                </div>

                <!-- 2. 结构化量化交易计划卡 (Trade Plan) -->
                <div class="glass-card trade-plan-card">
                    <div class="card-header">
                        <span class="header-badge cyan">PLAN</span>
                        <h2>结构化量化交易计划</h2>
                    </div>
                    <div class="plan-content" id="planContent">
                        <div class="plan-row">
                            <span class="plan-label">🎯 建议建仓区间:</span>
                            <span class="plan-val font-mono green" id="planEntry">-- ~ --</span>
                        </div>
                        <div class="plan-row">
                            <span class="plan-label">🚀 目标止盈位 (R1):</span>
                            <span class="plan-val font-mono cyan" id="planTp1">-- (<span
                                    id="planTp1Gain">--%</span>)</span>
                        </div>
                        <div class="plan-row">
                            <span class="plan-label">🛡️ 极限防守止损 (S1):</span>
                            <span class="plan-val font-mono red" id="planSl">-- (<span
                                    id="planSlRisk">--%</span>)</span>
                        </div>
                        <div class="plan-row divider">
                            <span class="plan-label">⚖️ 期望盈亏比 (R:R):</span>
                            <span class="plan-val highlight-gold" id="planRr">-- : 1 (<span
                                    id="planRrQuality">--</span>)</span>
                        </div>
                        <div class="plan-row">
                            <span class="plan-label">⏱️ 建议持仓周期:</span>
                            <span class="plan-val" id="planPeriod">--</span>
                        </div>
                    </div>
                </div>

                <!-- 3. 规则筛选选股雷达池（桌面展开，可通过折叠条按需收起） -->
                <section class="aqm-disclosure glass-card screener-card-wrap" data-disc-key="stock:screener_pool" data-disc-default="open">
                    <div class="aqm-disc-head" style="padding: 12px 16px;">
                        <button type="button" class="aqm-disc-toggle" aria-expanded="true">
                            <span class="aqm-disc-title"><span class="header-badge gold">SCREENER</span> 规则筛选选股雷达池</span>
                            <span class="aqm-disc-caret">收起 ▴</span>
                        </button>
                        <button type="button" class="sc-vs-goto-btn" id="screenerGotoVsBtn" title="前往放量选股工作区自由调节倍数、观察周期与阶段">调参 →</button>
                    </div>
                    <div class="aqm-disc-body" style="padding: 12px 16px;">
                        <!-- 全局环境联动提示条 (v3.8.0: 同步大周期 + 小周期共振 + 情绪闸门) -->
                        <div class="screener-env-bar" id="screenerEnvBar" style="display: none;"></div>

                        <!-- 策略切换标签 -->
                        <div class="screener-tabs">
                            <button class="sc-tab active" data-strategy="ALL">全部</button>
                            <button class="sc-tab" data-strategy="SUPPORT_PULLBACK">回踩支撑</button>
                            <button class="sc-tab" data-strategy="BREAKOUT_PRESSURE">放量突破</button>
                            <button class="sc-tab" data-strategy="MAIN_WAVE_TREND">主升浪</button>
                            <button class="sc-tab" data-strategy="OVERSOLD_DIVERGENCE">超跌背离</button>
                            <button class="sc-tab" data-strategy="VOLUME_SURGE">💥 放量</button>
                        </div>

                        <!-- 选股列表 -->
                        <div class="screener-list" id="screenerList">
                            <div class="screener-loading">正在载入规则筛选标的...</div>
                        </div>
                    </div>
                </section>

            </aside>
        </main>
`;

