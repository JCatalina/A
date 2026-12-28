export const volumeSurgeTemplate = `
        <main class="vs-workspace" id="volumeSurgeWorkspace">
            <div class="vs-replay-banner" id="vsReplayBanner" style="display: none;">
                <span class="vs-rb-tag">⏪ 历史交易日回放</span>
                <span class="vs-rb-text" id="vsReplayText">当前基于历史收盘面板零前视重算当日异常放量突击与量价阶段判定。</span>
            </div>

            <section class="vs-hero-card">
                <div class="vs-hero-head">
                    <div class="vs-hero-title-wrap">
                        <span class="vs-eyebrow">VOLUME SURGE RADAR · 异常放量突击 × 堆量周期定位</span>
                        <h1 class="vs-title">💥 异常放量突击选股 · 量价阶段判定</h1>
                        <p class="vs-subtitle">自由组合<strong>观察窗口（今日 / 近 M 日均量）</strong>、<strong>历史对比基准（严格不含近期窗口）</strong>与<strong>放量倍数</strong>，结合连续放量天数、60 日价格分位与 MA20 乖离率，白盒拆解标的处于 <strong>🌱 起涨点 / 🚀 中期接力 / 🔥 后期警戒</strong>，避免高位盲目追高接盘。</p>
                    </div>
                    <div class="vs-hero-actions">
                        <span class="vs-mode-pill" id="vsModeBadge">口径同步中...</span>
                        <button type="button" class="vs-refresh-btn" id="vsRefreshBtn" title="跳过短缓存重新扫描">
                            <i class="fa-solid fa-rotate"></i> 刷新扫描
                        </button>
                    </div>
                </div>

                <div class="vs-kpi-strip" id="vsKpiStrip">
                    <div class="vs-kpi-card">
                        <span class="vs-kpi-lbl">观察池 / 命中</span>
                        <span class="vs-kpi-val" id="vsKpiMatched">-- / --</span>
                    </div>
                    <div class="vs-kpi-card tone-early" data-vs-kpi-stage="early" title="点击快速筛选起涨点标的">
                        <span class="vs-kpi-lbl">🌱 起涨点（点火启动）</span>
                        <span class="vs-kpi-val" id="vsKpiEarly">--</span>
                    </div>
                    <div class="vs-kpi-card tone-mid" data-vs-kpi-stage="mid" title="点击快速筛选中期接力标的">
                        <span class="vs-kpi-lbl">🚀 中期（换手接力）</span>
                        <span class="vs-kpi-val" id="vsKpiMid">--</span>
                    </div>
                    <div class="vs-kpi-card tone-late" data-vs-kpi-stage="late" title="点击快速筛选后期警戒标的">
                        <span class="vs-kpi-lbl">🔥 后期（加速/滞涨警戒）</span>
                        <span class="vs-kpi-val" id="vsKpiLate">--</span>
                    </div>
                    <div class="vs-kpi-card tone-divergence" data-vs-kpi-stage="divergence" title="点击快速筛选放量分歧标的">
                        <span class="vs-kpi-lbl">⚡ 分歧（放量收阴/撬板）</span>
                        <span class="vs-kpi-val" id="vsKpiDivergence">--</span>
                    </div>
                </div>
            </section>

            <section class="vs-controls-card">
                <div class="vs-ctrl-row">
                    <span class="vs-ctrl-lbl">观察窗口 (M日)</span>
                    <div class="vs-chip-row" id="vsRecentFilters">
                        <button type="button" class="vs-chip active" data-vs-recent="1">今日单日(1日)</button>
                        <button type="button" class="vs-chip" data-vs-recent="2">近2日均量</button>
                        <button type="button" class="vs-chip" data-vs-recent="3">近3日均量(堆量)</button>
                        <button type="button" class="vs-chip" data-vs-recent="5">近5日均量</button>
                        <button type="button" class="vs-chip" data-vs-recent="10">近10日均量</button>
                    </div>
                </div>

                <div class="vs-ctrl-row">
                    <span class="vs-ctrl-lbl">对比基准 (不含M日)</span>
                    <div class="vs-chip-row" id="vsBaselineFilters">
                        <button type="button" class="vs-chip" data-vs-base="prev_1d">对比前1日(倍量)</button>
                        <button type="button" class="vs-chip active" data-vs-base="ma5">前5日均量 (默认)</button>
                        <button type="button" class="vs-chip" data-vs-base="ma10">前10日均量</button>
                        <button type="button" class="vs-chip" data-vs-base="ma20">前20日均量</button>
                        <button type="button" class="vs-chip" data-vs-base="ma60">前60日均量</button>
                        <button type="button" class="vs-chip" data-vs-base="max20">创前20日天量</button>
                    </div>
                </div>

                <div class="vs-ctrl-row">
                    <span class="vs-ctrl-lbl">放量倍数 ≥</span>
                    <div class="vs-chip-row" id="vsMultFilters">
                        <button type="button" class="vs-chip" data-vs-mult="1.5">1.5x</button>
                        <button type="button" class="vs-chip active" data-vs-mult="2.0">2.0x (默认)</button>
                        <button type="button" class="vs-chip" data-vs-mult="2.5">2.5x</button>
                        <button type="button" class="vs-chip" data-vs-mult="3.0">3.0x</button>
                        <button type="button" class="vs-chip" data-vs-mult="5.0">5.0x</button>
                        <label class="vs-custom-mult-wrap" title="输入 1.1 ~ 20.0 之间的任意自定义倍数">
                            <span>自定义</span>
                            <input type="number" id="vsMultiplierInput" class="vs-num-input" min="1.1" max="20" step="0.1" value="2.0">
                            <span>倍</span>
                        </label>
                    </div>
                </div>

                <div class="vs-ctrl-split">
                    <div class="vs-ctrl-row compact">
                        <span class="vs-ctrl-lbl">量价阶段</span>
                        <div class="vs-chip-row" id="vsStageFilters">
                            <button type="button" class="vs-chip active" data-vs-stage="ALL">全部阶段</button>
                            <button type="button" class="vs-chip" data-vs-stage="early">🌱 起涨点</button>
                            <button type="button" class="vs-chip" data-vs-stage="mid">🚀 中期接力</button>
                            <button type="button" class="vs-chip" data-vs-stage="late">🔥 后期警戒</button>
                            <button type="button" class="vs-chip" data-vs-stage="divergence">⚡ 放量分歧</button>
                        </div>
                    </div>

                    <div class="vs-ctrl-row compact">
                        <span class="vs-ctrl-lbl">形态模式</span>
                        <div class="vs-chip-row" id="vsModeFilters">
                            <button type="button" class="vs-chip active" data-vs-mode="bullish_surge">🔥 有效放量进攻</button>
                            <button type="button" class="vs-chip" data-vs-mode="low_accum">🧲 低位倍量潜伏</button>
                            <button type="button" class="vs-chip" data-vs-mode="breakout_surge">🚀 放量平台突破</button>
                            <button type="button" class="vs-chip" data-vs-mode="all_anomaly">📡 全量异动(含下跌)</button>
                        </div>
                    </div>
                </div>

                <div class="vs-ctrl-bottom">
                    <div class="vs-ctrl-row compact">
                        <span class="vs-ctrl-lbl">成交额门槛</span>
                        <div class="vs-chip-row" id="vsAmountFilters">
                            <button type="button" class="vs-chip" data-vs-amt="0">不限</button>
                            <button type="button" class="vs-chip" data-vs-amt="1">≥ 1亿</button>
                            <button type="button" class="vs-chip active" data-vs-amt="3">≥ 3亿 (默认)</button>
                            <button type="button" class="vs-chip" data-vs-amt="5">≥ 5亿</button>
                            <button type="button" class="vs-chip" data-vs-amt="10">≥ 10亿</button>
                        </div>
                    </div>

                    <div class="vs-toggles-group">
                        <label class="vs-toggle-lbl" title="盘中按A股去U型交易时段占比自动折算全天预计成交量，避免早盘漏检">
                            <input type="checkbox" id="vsProjectedCheck" checked>
                            <span>盘中进度折算全日量</span>
                        </label>
                        <label class="vs-toggle-lbl" title="过滤一字涨停或收盘涨停封死买不进标的">
                            <input type="checkbox" id="vsExcludeLimitUpCheck" checked>
                            <span>排除已涨停封死</span>
                        </label>
                        <select id="vsSortSelect" class="vs-select" title="结果排序字段">
                            <option value="surge_ratio">按放量倍数降序</option>
                            <option value="score">按客观结构分降序</option>
                            <option value="streak_days">按持续放量天数降序</option>
                            <option value="amount_yi">按成交额降序</option>
                            <option value="change_pct">按涨跌幅降序</option>
                        </select>
                        <input type="text" id="vsLocalFilterInput" class="vs-search-input" placeholder="结果内搜代码/简称/行业..." autocomplete="off">
                    </div>
                </div>
            </section>

            <section class="vs-results-card">
                <div class="vs-section-head">
                    <div>
                        <h2>🎯 异常放量突击命中池</h2>
                        <span class="vs-sec-tip" id="vsResultSummary">正在加载放量突击标的...</span>
                    </div>
                    <div class="vs-legend-inline">
                        <span><i class="vs-dot early"></i>起涨点：刚破沉寂(1~2天/低位≤4天)</span>
                        <span><i class="vs-dot mid"></i>中期：连续堆量推升(3~6天)</span>
                        <span><i class="vs-dot late"></i>后期：连放≥7天/高乖离/长上影滞涨</span>
                        <span><i class="vs-dot divergence"></i>分歧：低中位放量收阴/撬板</span>
                    </div>
                </div>

                <div class="vs-table-wrap aqm-table-scroll" id="vsResultBody">
                    <div class="vs-loading">正在计算全市场异常放量倍数与量价阶段...</div>
                </div>
            </section>

            <section class="vs-bt-card" id="vsBacktestCard">
                <div class="vs-section-head">
                    <div>
                        <h2>📊 当前参数 · 点时间（Point-in-Time）历史统计体检</h2>
                        <span class="vs-sec-tip" id="vsBtMeta">按当前选定的倍数、观察窗口、对比基准与形态模式，检验历史次日开盘买入后的扣费表现与阶段差异</span>
                    </div>
                    <button type="button" class="vs-bt-toggle" id="vsBtToggleBtn">展开体检详情 ▾</button>
                </div>
                <div class="vs-bt-body" id="vsBtBody" style="display: none;">
                    <div class="vs-bt-content" id="vsBtContent">
                        <div class="vs-loading">点击「展开体检详情」开始参数化历史回测...</div>
                    </div>
                </div>
            </section>

            <footer class="vs-footer">
                <p id="vsDisclaimer">异常放量突击选股基于客观量价规则与位置分位筛选，0~100结构分非未来涨跌概率，不构成投资建议；请结合倍量柱底线防守位严控回撤。</p>
            </footer>
        </main>
`;

