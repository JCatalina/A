export const macroTemplate = `
        <main class="index-macro-workspace" id="indexWorkspace">
            <!-- 顶部二级子视图切换条 (v3.8.0: 单指数深度研判 / 六指数小周期共振雷达 / 五指数量价脉搏) -->
            <div class="macro-subview-bar" id="macroSubviewBar">
                <button type="button" class="macro-subview-btn active" id="subTabSingleMacro" data-macro-subview="single">
                    📊 单指数多周期研判
                </button>
                <button type="button" class="macro-subview-btn" id="subTabResonance" data-macro-subview="resonance">
                    ⚡ 六指数小周期共振雷达
                    <span class="subview-phase-pill" id="subTabResonanceBadge">待加载</span>
                </button>
                <button type="button" class="macro-subview-btn" id="subTabVolumePulse" data-macro-subview="volume_pulse">
                    🫀 五指数分时量价脉搏
                    <span class="subview-phase-pill" id="subTabVolumePulseBadge">待加载</span>
                </button>
                <button type="button" class="macro-subview-btn" id="subTabBottomSignal" data-macro-subview="bottom">
                    🧭 周期底部与点火雷达
                    <span class="subview-phase-pill" id="subTabBottomBadge">待加载</span>
                </button>
            </div>

            <div id="macroSingleView" class="macro-single-view">
                <!-- 顶部指数选择胶囊栏 -->
                <div class="macro-index-nav">
                    <div class="index-capsule-tabs" id="indexCapsuleTabs">
                        <button class="index-capsule-btn active" data-symbol="sh000001">📊 上证指数</button>
                        <button class="index-capsule-btn" data-symbol="sz399006">🚀 创业板指</button>
                        <button class="index-capsule-btn" data-symbol="sh000688">⚙️ 科创50</button>
                        <button class="index-capsule-btn" data-symbol="sz399001">📈 深证成指</button>
                    </div>
                    <div class="index-status-summary-tag" id="macroIndexStatusTag">
                        <span class="idx-name" id="macroIndexName">上证指数</span>
                        <span class="idx-price" id="macroIndexPrice">--</span>
                        <span class="idx-chg" id="macroIndexChg">--%</span>
                        <span class="idx-sub" id="macroIndexDesc">A股核心风向标/大盘主板</span>
                    </div>
                </div>

                <!-- 核心结论大卡片（L0 首屏置顶：一眼看清操作许可与仓位） -->
                <div class="macro-conclusion-card">
                    <div class="card-header-row">
                        <div class="header-left-title">
                            <span class="dot-indicator"></span>
                            <h2>◎ 核心研判结论</h2>
                        </div>
                        <div class="header-right-meta" id="macroUpdateMeta">当前数据实时多周期同步</div>
                    </div>

                    <!-- 正式操作许可大文字框 -->
                    <div class="op-license-box">
                        <div class="op-license-sub">正式操作许可</div>
                        <div class="op-license-main" id="opLicenseMain">大方向不明，先观望</div>
                        <div class="op-license-desc" id="opLicenseDesc">完整周线当前方向不明确；短周期信号不能代替大方向，当前建议先观望。</div>
                        <div class="op-license-pos" id="opLicensePos">
                            <span>建议总体仓位:</span>
                            <strong class="highlight-gold" id="opPosText">30% ~ 50%</strong>
                        </div>
                        <div class="resonance-inline-link" id="macroResonanceLink" style="display: none;"></div>
                        <div class="resonance-inline-link bottom-inline-link" id="macroBottomSignalLink" style="display: none;"></div>
                    </div>

                    <!-- 结论四维度解析条目 (卡片矩阵) -->
                    <div class="conclusion-points-grid">
                        <div class="point-card">
                            <div class="point-header">
                                <span class="point-badge">大级别方向 · 已完成周期</span>
                                <h3 id="macroPoint1Title">中期方向暂不明确</h3>
                            </div>
                            <p class="point-text" id="macroPoint1Content">
                                最近完整周线处于中枢震荡阶段，周线均线未见大级别极端发散。大周期位置辅助判断为周线中性，不单独触发激进买卖。</p>
                        </div>

                        <div class="point-card">
                            <div class="point-header">
                                <span class="point-badge">当前时点 · 日线与30/60分钟</span>
                                <h3 id="macroPoint2Title">30分钟和60分钟仍偏强，关注日线确认</h3>
                            </div>
                            <p class="point-text" id="macroPoint2Content">短周期分时偏强但尚未完全升级为日线大级别反弹确认，当前不把分时脉冲解释为大级别反转。</p>
                        </div>

                        <div class="point-card">
                            <div class="point-header">
                                <span class="point-badge">相较上一收盘</span>
                                <h3 id="macroPoint3Title">方向分较上一交易日微幅改善</h3>
                            </div>
                            <p class="point-text" id="macroPoint3Content">短线价格斜率与动能略有企稳迹象，形成中线未突破前不改变正式操作许可。</p>
                        </div>

                        <div class="point-card highlight-card">
                            <div class="point-header">
                                <span class="point-badge green">下一步等待与防守底线</span>
                                <h3 id="macroPoint4Title">等待大级别放量突破或回踩企稳</h3>
                            </div>
                            <p class="point-text" id="macroPoint4Content">完整周线重新转为偏上之前，即使分钟线反弹也只按弱势修复对待；严格防守下方关键支撑带。</p>
                        </div>
                    </div>
                </div>

                <!-- 大盘10日波动穿越概率（紧凑横条 + 四因子详情按需折叠，对称下跌概率常显） -->
                <div class="glass-card ice-prob-card ice-compact-card" id="iceProbCard">
                    <div class="ice-compact-top">
                        <div class="ice-compact-left">
                            <span class="header-badge cyan">ICE</span>
                            <span class="ice-compact-title">10日波动概率 (<span id="iceIndexName">上证指数</span>)</span>
                            <span class="ice-prob-inline">
                                <strong class="ice-prob-big" id="iceProbNum">--</strong><span class="ice-prob-unit">%</span>
                            </span>
                            <span class="ice-prob-lab">涨≥+2.5%</span>
                            <span class="ice-ci ice-sym-inline" id="iceSymmetry"></span>
                        </div>
                        <div class="ice-compact-right">
                            <div class="ice-score-row ice-score-mini">
                                <span class="ice-lbl">冰点分</span>
                                <div class="ice-score-track">
                                    <div class="ice-score-fill" id="iceScoreFill" style="width:0%"></div>
                                </div>
                                <span class="ice-score-val" id="iceScoreVal">--</span>
                            </div>
                            <span class="ice-update-mini">更新 <span id="iceUpdateTime">--</span></span>
                        </div>
                    </div>
                    <div class="ice-compact-meta">
                        <span class="ice-ci" id="iceCI"></span>
                        <span class="ice-lift" id="iceLift"></span>
                    </div>
                    <section class="aqm-disclosure is-subtle ice-detail-disc" data-disc-key="macro:ice_details" data-disc-default="closed">
                        <div class="aqm-disc-head">
                            <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                                <span class="aqm-disc-title">波动率四因子明细、经验区间与模型校验说明</span>
                                <span class="aqm-disc-caret">展开 ▾</span>
                            </button>
                        </div>
                        <div class="aqm-disc-body">
                            <div class="ice-ci" id="iceBand"></div>
                            <div class="ice-factors" id="iceFactors"></div>
                            <div class="ice-sentiment" id="iceSentiment"></div>
                            <div class="ice-ci" id="iceValidation" role="status"></div>
                            <div class="ice-ci" id="iceDisclaimer"></div>
                        </div>
                    </section>
                </div>

                <!-- 大盘多维支撑位与压力位矩阵 -->
                <div class="macro-levels-banner">
                    <div class="macro-levels-col support">
                        <div class="macro-level-title">🟢 大盘核心支撑价格带 (下探低吸/防守线)</div>
                        <div class="macro-level-items" id="macroSupportItems"></div>
                    </div>
                    <div class="macro-levels-col resistance">
                        <div class="macro-level-title">🔴 大盘核心压力价格带 (冲高止盈/遇阻区)</div>
                        <div class="macro-level-items" id="macroResistanceItems"></div>
                    </div>
                </div>

                <!-- 多周期研判对比四联卡片（默认折叠，按需展开查看 30/60/日/周 详细解读） -->
                <section class="aqm-disclosure periods-quad-container" data-disc-key="macro:periods_quad" data-disc-default="closed">
                    <div class="aqm-disc-head">
                        <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                            <span class="aqm-disc-title">📊 指数多周期结构剖析与理解矩阵（30m / 60m / 日线 / 周线）</span>
                            <span class="aqm-disc-caret">展开 ▾</span>
                        </button>
                    </div>
                    <div class="aqm-disc-body">
                        <div class="periods-quad-grid" id="periodsQuadGrid"></div>
                    </div>
                </section>

                <!-- 大盘K线图表视窗 -->
                <div class="macro-chart-box">
                    <div class="macro-chart-toolbar">
                        <span class="m-chart-title">大盘指数多周期走势图</span>
                        <div class="m-period-btns">
                            <button class="m-btn active" data-scale="240">日K线</button>
                            <button class="m-btn" data-scale="1200">周K线</button>
                            <button class="m-btn" data-scale="60">60分钟</button>
                            <button class="m-btn" data-scale="30">30分钟</button>
                        </div>
                        <button type="button" class="aqm-adv-toggle-btn" id="macroAdvToggleBtn" aria-expanded="false">⚙️ 指标与图层 ▾</button>
                    </div>
                    <div class="aqm-adv-panel macro-indicator-bar" id="macroAdvPanel">
                        <div class="m-layer-group">
                            <span class="aqm-adv-label">叠加:</span>
                            <label class="layer-checkbox"><input type="checkbox" data-mlayer="levels" checked> <span>支撑/压力带</span></label>
                            <label class="layer-checkbox"><input type="checkbox" data-mlayer="boll" checked> <span>布林通道</span></label>
                            <label class="layer-checkbox"><input type="checkbox" data-mlayer="bbi" checked> <span>BBI多空线</span></label>
                            <label class="layer-checkbox wave-layer-toggle"><input type="checkbox" data-mlayer="wave"> <span>🌊 波浪ABC</span></label>
                        </div>
                        <div class="m-subchart-btns">
                            <span class="m-sub-lbl">副图:</span>
                            <button type="button" class="m-sub-btn active" data-msub="MACD">MACD</button>
                            <button type="button" class="m-sub-btn" data-msub="VOL">成交量</button>
                            <button type="button" class="m-sub-btn" data-msub="SKDJ">SKDJ</button>
                            <button type="button" class="m-sub-btn" data-msub="KDJ">KDJ</button>
                            <button type="button" class="m-sub-btn" data-msub="DMI">DMI</button>
                            <button type="button" class="m-sub-btn" data-msub="MFI">MFI</button>
                            <button type="button" class="m-sub-btn" data-msub="OBV">OBV</button>
                        </div>
                    </div>
                    <div class="macro-kline-container" id="macroKlineChart"
                        style="width: 100%; height: 480px; min-height: 480px;"></div>
                    <div class="wave-detail-banner" id="macroWaveBanner" style="display: none;"></div>
                </div>
            </div>

            <!-- 二级子视图 2: 六指数小周期共振低点博弈雷达 (v3.8.0) -->
            <div id="macroResonanceView" class="resonance-view" style="display: none;">
                <div class="resonance-head-bar">
                    <div>
                        <h2 class="resonance-title">⚡ 六指数小周期共振低点博弈雷达</h2>
                        <p class="resonance-sub">两阶段递进（左侧冰点预警 → 右侧拐头确认）· 中小盘硬约束 · 权重护盘假底过滤 · 跌停扩散情绪否决</p>
                    </div>
                    <div class="resonance-head-right">
                        <span class="resonance-time" id="resonanceUpdateTime">同步中…</span>
                        <button type="button" class="report-refresh-btn" id="resonanceRefreshBtn">↻ 刷新共振</button>
                    </div>
                </div>
                <div class="resonance-alert-bar" id="resonanceAlertBar" style="display: none;"></div>
                <div class="resonance-hero-grid" id="resonanceHero">
                    <div class="screener-loading">正在扫描六指数 15m/30m/60m 小周期共振结构…</div>
                </div>
                <section class="resonance-panel-card">
                    <div class="resonance-panel-head">
                        <h3>📐 六指数 × 三级小周期热力矩阵（15m / 30m / 60m）</h3>
                        <span class="resonance-panel-sub">拐头确认 = 超跌/底背离后右侧拐头且守 MA5；超跌预警 = 左侧区域不接飞刀</span>
                    </div>
                    <div class="report-table-wrap" id="resonanceMatrix"></div>
                </section>

                <!-- 🎯 反抽主攻题材与核心标的池 (v3.8.2) -->
                <section class="resonance-panel-card" id="reboundPicksSection">
                    <div class="resonance-panel-head">
                        <div>
                            <h3>🎯 反抽主攻题材与核心标的池（买什么 · 对照指数共振点捕捉先手资金）</h3>
                            <span class="resonance-panel-sub">申万二级真实主攻行业 × 1 分钟分时拉升启动时间点，过滤 ST/僵尸股与同族重复概念</span>
                        </div>
                    </div>
                    <div class="rebound-style-banner" id="reboundStyleBanner" style="display: none;"></div>
                    <div class="rebound-themes-grid" id="reboundThemesGrid">
                        <div class="screener-loading">正在聚合申万二级主攻方向与成分股…</div>
                    </div>
                    <div class="rebound-picks-table-box">
                        <div class="rebound-picks-head">
                            <h4 class="rebound-sub-title" id="reboundTopPicksTitle">📌 跨主攻题材核心观察标的池（按角色独立精选 ≥20 只 · 点击标的看交易计划）</h4>
                            <div class="rebound-role-tabs" id="reboundRoleTabs">
                                <button type="button" class="rebound-role-btn active" data-pick-role="all">全部精选</button>
                                <button type="button" class="rebound-role-btn" data-pick-role="first_mover">🚀 先手共振首攻</button>
                                <button type="button" class="rebound-role-btn" data-pick-role="trend_pullback">🏛️ 强趋势低吸</button>
                                <button type="button" class="rebound-role-btn" data-pick-role="capacity_leader">🔥 容量趋势中军</button>
                                <button type="button" class="rebound-role-btn" data-pick-role="oversold_bounce">⚡ 超跌弹性反弹</button>
                            </div>
                        </div>
                        <div class="rebound-scroll-hint">← 左右滑动查看完整指标 · 上下滚动浏览全部标的 →</div>
                        <div class="report-table-wrap rebound-picks-scroll" id="reboundTopPicks"></div>
                    </div>
                </section>

                <!-- 📊 10 年历史反抽选股点时间回测验证 (v3.8.1) -->
                <section class="resonance-panel-card">
                    <div class="resonance-panel-head">
                        <h3>📊 10 年活跃股点时间（Point-in-Time）反抽选股历史回测对照</h3>
                        <span class="resonance-panel-sub">基于活跃股历史面板实证检验（扣 0.25% 双边成本 · 剔除涨停买不进与停牌），对比哪类打法更有超额</span>
                    </div>
                    <div class="rebound-bt-grid" id="reboundPicksBacktest"></div>
                </section>

                <section class="resonance-panel-card">
                    <div class="resonance-panel-head">
                        <h3>🧪 点时间（Point-in-Time）历史回测统计（无前视泄漏）</h3>
                        <span class="resonance-panel-sub">六指数等权篮子 · 信号后冷却 2 个交易日 · 样本 &lt; 5 诚实标「样本不足」</span>
                    </div>
                    <div class="resonance-backtest-grid" id="resonanceBacktest"></div>
                </section>
                <p class="resonance-disclaimer" id="resonanceDisclaimer"></p>
            </div>

            <!-- 子视图 3: 五指数分时量价脉搏 (去U型同时段量比诊断, v3.9.0) -->
            <div id="macroPulseView" class="macro-pulse-view" style="display: none;">
                <!-- 1. 五指数横向量价强弱雷达 -->
                <section class="pulse-cross-card">
                    <div class="pulse-cross-head">
                        <span class="pulse-cross-title">🌐 五指数分时量价强弱总览（点击卡片切换下方详图）</span>
                        <span class="pulse-cross-headline" id="pulseCrossHeadline">正在并发拉取五指数 5 分钟分时数据…</span>
                    </div>
                    <div class="pulse-overview-grid" id="pulseIndexOverview"></div>
                </section>

                <!-- 2. 主体分时量价脉搏诊断大卡 -->
                <section class="pulse-main-card">
                    <div class="pulse-main-header">
                        <div class="pulse-title-group">
                            <h3>分时量价脉搏 · 拉升与下跌带量诊断</h3>
                            <span class="pulse-live-chip" id="pulseLiveChip">
                                <span class="pulse-live-dot"></span>
                                <span id="pulseLiveText">5m分时 · --</span>
                            </span>
                        </div>
                        <div class="pulse-index-pills" id="pulseIndexTabs">
                            <button type="button" class="pulse-idx-btn active" data-pulse-sym="sh000001">上证指数</button>
                            <button type="button" class="pulse-idx-btn" data-pulse-sym="sz399001">深证成指</button>
                            <button type="button" class="pulse-idx-btn" data-pulse-sym="sz399006">创业板指</button>
                            <button type="button" class="pulse-idx-btn" data-pulse-sym="sh000688">科创50</button>
                            <button type="button" class="pulse-idx-btn" data-pulse-sym="sh000852">中证1000</button>
                        </div>
                        <div class="pulse-meta-group">
                            <span id="pulseMetaInfo">基准近6日同时段中位量</span>
                            <button type="button" class="pulse-refresh-btn" id="pulseRefreshBtn">↻ 刷新</button>
                        </div>
                    </div>

                    <div class="pulse-diag-banner tone-neutral" id="pulseDiagnosisBanner">
                        <div class="pulse-diag-top">
                            <span class="pulse-verdict-pill tone-neutral">正在诊断…</span>
                        </div>
                        <p class="pulse-diag-desc">正在对齐最近 6 个完整交易日同时段成交量中位数…</p>
                    </div>

                    <div class="pulse-chart-bar">
                        <span>上轨：5分钟价格走势（虚线为昨收） · 下轨：去U型同时段量比柱（1.0x为近6日同时段中位量）</span>
                        <span class="pulse-hover-readout" id="pulseHoverReadout">--</span>
                    </div>
                    <div class="pulse-chart-box" id="volumePulseChart"></div>

                    <div class="pulse-legend-row">
                        <span class="pulse-lg-item"><i class="pulse-lg-dot" style="background:#e11d48"></i>放量拉升 (≥1.15x)</span>
                        <span class="pulse-lg-item"><i class="pulse-lg-dot" style="background:#fda4af"></i>平/缩量上涨</span>
                        <span class="pulse-lg-item"><i class="pulse-lg-dot" style="background:#059669"></i>放量下杀 (≥1.15x)</span>
                        <span class="pulse-lg-item"><i class="pulse-lg-dot" style="background:#86efac"></i>缩量回调</span>
                        <span class="pulse-lg-item"><i class="pulse-lg-dot" style="background:#94a3b8"></i>平盘整固</span>
                        <span class="pulse-lg-item">--- 1.0x 同时段基准线（柱高封顶 3.5x防压缩，悬停见真实值）</span>
                    </div>

                    <div class="pulse-segments-head">
                        <span><strong>连续波段拆解</strong>（自动平滑单根微幅毛刺，点击任意波段卡片可在上图高亮锁定对应区间）</span>
                        <span id="pulseSegmentCountMeta">--</span>
                    </div>
                    <div class="pulse-segments-grid" id="pulseSegmentsGrid"></div>

                    <p class="pulse-method-note" id="pulseMethodNote">
                        口径说明：对每个 5 分钟时间槽（09:35~15:00 共 48 槽）独立计算最近 6 个完整交易日同槽位成交量中位数，剔除日内天然“开盘高、盘中低、尾盘高”的 U 型量能干扰；盘中未收盘最后 1 根按已走秒数等比推算（不足 60 秒样本过短不放大）。
                    </p>
                </section>
            </div>

            <!-- 子视图 4: 周期底部蛛丝马迹与突发点火阶梯建仓雷达 -->
            <div id="macroBottomView" class="resonance-view bottom-signal-view" style="display: none;">
                <div class="resonance-head-bar">
                    <div>
                        <h2 class="resonance-title">🧭 政策底 → 市场底前夜(T-1) → 突发标志性点火(T+0) 阶梯雷达</h2>
                        <p class="resonance-sub">跨周政策底记忆锚 · 地量窒息/底背离/止跌星线/旗手抗跌 6大前夜蛛丝马迹 · 去U爆量与普涨冲量当日右侧加仓</p>
                    </div>
                    <div class="resonance-head-right">
                        <span class="resonance-time" id="bottomUpdateTime">同步中…</span>
                        <button type="button" class="report-refresh-btn" id="bottomRefreshBtn">↻ 刷新底部信号</button>
                    </div>
                </div>

                <div id="bottomHeroBox">
                    <div class="screener-loading">正在评估跨周政策底锚、左侧蛛丝马迹与右侧点火信号…</div>
                </div>

                <div class="bottom-dual-grid">
                    <section class="resonance-panel-card">
                        <div class="resonance-panel-head">
                            <div>
                                <h3>🕯️ 提前 1 天发现 · 市场底前夜 6 大左侧蛛丝马迹</h3>
                                <span class="resonance-panel-sub">低位地量窒息 + 底背离/C浪到位 + 止跌星线 + 旗手先抗跌（命中≥3项进入 T-1 试仓区）</span>
                            </div>
                            <span class="subview-phase-pill" id="bottomLeftCountBadge">0 / 6</span>
                        </div>
                        <div class="bottom-clues-list" id="bottomLeftCluesGrid"></div>
                    </section>

                    <section class="resonance-panel-card">
                        <div class="resonance-panel-head">
                            <div>
                                <h3>🔥 当天果断出击 · 突发标志性反转 5 大点火信号</h3>
                                <span class="resonance-panel-sub">低位大阳吞没/破底翻 + 去U爆量 + 全A普涨宽度 + 旗手/共振催化（当日右侧加仓至 50%~70%）</span>
                            </div>
                            <span class="subview-phase-pill" id="bottomIgnitionCountBadge">0 / 5</span>
                        </div>
                        <div class="bottom-clues-list" id="bottomIgnitionGrid"></div>
                    </section>
                </div>

                <section class="resonance-panel-card">
                    <div class="resonance-panel-head">
                        <h3>🪜 周期底部四阶梯建仓作战表</h3>
                        <span class="resonance-panel-sub">解决「等周线转强踏空第一波」与「盲目重仓接飞刀」的双重矛盾</span>
                    </div>
                    <div class="report-table-wrap" id="bottomLadderTable"></div>
                </section>

                <section class="resonance-panel-card">
                    <div class="resonance-panel-head">
                        <h3>🧪 点时间（Point-in-Time）历史底部信号回溯检验</h3>
                        <span class="resonance-panel-sub">严格因果滚动计算（剔除未到期样本 · 同类信号冷却12日）· 点击日期按钮可全站历史回放验证</span>
                    </div>
                    <div id="bottomBacktestBox"></div>
                </section>
                <p class="resonance-disclaimer" id="bottomDisclaimer"></p>
            </div>

        </main>
`;

