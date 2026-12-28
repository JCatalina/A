export const atlasTemplate = `
        <main class="atlas-workspace" id="atlasWorkspace">
            <div class="atlas-replay-banner" id="atlasReplayBanner" style="display: none;">
                <span class="atlas-rb-tag">⏪ 历史交易日回放</span>
                <span class="atlas-rb-text" id="atlasReplayText">当前基于历史收盘面板零前视重算当日 1-1 / 2-2 攻击图谱。</span>
            </div>

            <section class="atlas-hero-card">
                <div class="atlas-hero-head">
                    <div class="atlas-hero-title-wrap">
                        <span class="atlas-eyebrow">ATLAS RESONANCE · 指数 × 板块 × 中大盘 1-1/2-2 × 五维指标</span>
                        <h1 class="atlas-title">大盘转折共振 · 中大盘中军攻击图谱选股</h1>
                        <p class="atlas-subtitle">在大盘回调后的反弹第 1～2 天，聚焦高辨识度主攻方向里的中大盘核心中军，捕捉 <strong>1-1 破冰首阳</strong>、<strong>2-2 双阳接力</strong> 及深跌吸筹阶段的 <strong>🧲 聪明资金潜伏</strong>，配合 BBI/SKDJ/DMI/OBV/MFI 过滤伪突破，给出分歧低吸观察区与结构防守位。</p>
                    </div>
                    <div class="atlas-hero-actions">
                        <span class="atlas-meta-time" id="atlasUpdateTime">同步中...</span>
                        <button type="button" class="atlas-refresh-btn" id="atlasRefreshBtn" title="跳过短缓存强制重算">
                            <i class="fa-solid fa-rotate"></i> 刷新图谱
                        </button>
                    </div>
                </div>

                <div class="atlas-window-grid">
                    <div class="atlas-window-main">
                        <div class="atlas-window-badge" id="atlasWindowLabel">大盘窗口诊断中...</div>
                        <p class="atlas-window-desc" id="atlasWindowDesc">正在同步四大指数回撤与反弹节拍及六指数小周期共振状态...</p>
                        <div class="atlas-window-chips">
                            <span class="atlas-info-pill"><strong>参考仓位纪律：</strong><span id="atlasPosHint">--</span></span>
                            <span class="atlas-info-pill"><strong>小周期共振：</strong><span id="atlasResonanceLabel">--</span></span>
                            <span class="atlas-info-pill" id="atlasTurnTimeWrap"><strong>今日拐点基准：</strong><span id="atlasTurnTime">--</span></span>
                        </div>
                    </div>
                    <div class="atlas-indices-mini" id="atlasIndicesGrid">
                        <div class="atlas-empty-mini">指数行情加载中...</div>
                    </div>
                </div>
            </section>

            <section class="atlas-search-card" id="atlasSearchCard">
                <div class="atlas-search-bar">
                    <span class="atlas-search-label">🔍 池内查股</span>
                    <div class="atlas-search-input-wrap">
                        <input type="text" id="atlasSearchInput" class="atlas-search-input" placeholder="输入股票代码或简称（如 600406 / 比亚迪 / 国电南瑞），实时查询是否在当日图谱池或近3日低吸池中..." autocomplete="off">
                        <button type="button" id="atlasSearchClearBtn" class="atlas-search-clear" style="display: none;" title="清空搜索">✕</button>
                    </div>
                </div>
                <div class="atlas-search-result" id="atlasSearchResult" style="display: none;"></div>
            </section>

            <section class="atlas-graph-card aqm-disclosure" data-disc-key="atlas:topology" data-disc-default="closed">
                <div class="aqm-disc-head">
                    <button type="button" class="aqm-disc-toggle" aria-expanded="false">
                        <span class="aqm-disc-title">🧭 三层资金共振拓扑图谱（大盘转折 → 主攻板块 → 核心中军）</span>
                        <span class="aqm-disc-caret">展开 ▾</span>
                    </button>
                </div>
                <div class="aqm-disc-body">
                    <div class="atlas-graph-legend" style="margin-bottom: 10px;">
                        <span class="agl-item"><i class="dot pat22"></i>2-2 双阳接力</span>
                        <span class="agl-item"><i class="dot pat11"></i>1-1 破冰首阳</span>
                        <span class="agl-item"><i class="dot patrev"></i>强反包 / 平台突破</span>
                        <span class="agl-item"><i class="dot patacc"></i>聪明资金潜伏</span>
                        <span class="agl-item"><i class="dot sec"></i>主攻板块</span>
                    </div>
                    <div class="atlas-graph-box" id="atlasTopologyChart"></div>
                </div>
            </section>

            <section class="atlas-watchlist-card" id="atlasWatchlistCard">
                <div class="atlas-section-head">
                    <div>
                        <h2>🎯 起爆后分歧低吸监控池（近 3 日 4 类起爆 · 未破结构防守）</h2>
                        <span class="atlas-sec-tip">自动盯住近 1~3 日起爆确认的中大盘标的，已严格剔除跌破结构防守线个股；点击股票名可跳转量化看板</span>
                    </div>
                    <span class="awl-broken-hint" id="atlasWatchlistBrokenHint"></span>
                </div>
                <div class="awl-tabs" id="atlasWatchZoneTabs">
                    <button type="button" class="atlas-chip active" data-watch-zone="ALL">全部有效</button>
                    <button type="button" class="atlas-chip" data-watch-zone="in_dip_zone">🎯 正处低吸区</button>
                    <button type="button" class="atlas-chip" data-watch-zone="near_dip_zone">👀 临近分歧区</button>
                    <button type="button" class="atlas-chip" data-watch-zone="strong_run">🚀 强势延续</button>
                    <button type="button" class="atlas-chip" data-watch-zone="near_defense">⚠️ 逼近防守线</button>
                </div>
                <div class="awl-body aqm-table-scroll" id="atlasWatchlistBody">
                    <div class="atlas-empty-mini">正在扫描近 3 日起爆且未破结构防守的观察标的...</div>
                </div>
            </section>

            <section class="atlas-controls-card">
                <div class="atlas-filter-group">
                    <span class="afg-label">攻击图谱</span>
                    <div class="atlas-chip-row" id="atlasPatternFilters">
                        <button type="button" class="atlas-chip active" data-atlas-pattern="ALL">全部形态</button>
                        <button type="button" class="atlas-chip" data-atlas-pattern="1-1">🔥 1-1 破冰首阳</button>
                        <button type="button" class="atlas-chip" data-atlas-pattern="2-2">🚀 2-2 双阳接力</button>
                        <button type="button" class="atlas-chip" data-atlas-pattern="REVERSAL">⚔️ 强阳反包</button>
                        <button type="button" class="atlas-chip" data-atlas-pattern="BREAKOUT">📈 平台突破</button>
                        <button type="button" class="atlas-chip" data-atlas-pattern="ACCUM">🧲 聪明资金潜伏</button>
                    </div>
                </div>
                <div class="atlas-filter-split">
                    <div class="atlas-filter-group">
                        <span class="afg-label">流通市值</span>
                        <div class="atlas-chip-row" id="atlasFloatFilters">
                            <button type="button" class="atlas-chip active" data-atlas-float="50">≥ 50亿 (默认)</button>
                            <button type="button" class="atlas-chip" data-atlas-float="100">≥ 100亿</button>
                            <button type="button" class="atlas-chip" data-atlas-float="200">≥ 200亿</button>
                            <button type="button" class="atlas-chip" data-atlas-float="500">≥ 500亿</button>
                        </div>
                    </div>
                    <div class="atlas-filter-group">
                        <span class="afg-label">成交额</span>
                        <div class="atlas-chip-row" id="atlasAmountFilters">
                            <button type="button" class="atlas-chip active" data-atlas-amt="5">≥ 5亿 (默认)</button>
                            <button type="button" class="atlas-chip" data-atlas-amt="8">≥ 8亿</button>
                            <button type="button" class="atlas-chip" data-atlas-amt="15">≥ 15亿</button>
                        </div>
                    </div>
                    <label class="atlas-buyable-toggle">
                        <input type="checkbox" id="atlasOnlyBuyable">
                        <span>仅看未涨停标的（等分歧低吸）</span>
                    </label>
                </div>
                <div class="atlas-status-bar">
                    <span id="atlasCountSummary">正在构建中大盘共振图谱池...</span>
                    <button type="button" class="atlas-sector-clear" id="atlasSectorClearBtn" style="display: none;">清除板块筛选 ✕</button>
                </div>
            </section>

            <section class="atlas-cards-grid" id="atlasCardsGrid">
                <div class="atlas-loading-box">正在并发计算中大盘 1-1 / 2-2 攻击图谱与五维技术指标...</div>
            </section>

            <section class="atlas-bt-card" id="atlasBacktestCard">
                <div class="atlas-section-head">
                    <div>
                        <h2>📊 点时间（Point-in-Time）双口径历史统计体检</h2>
                        <span class="atlas-sec-tip" id="atlasBtMeta">基于活跃股长历史日 K 严格因果回测，对比「次日直追」与「3日内分歧低吸」历史分布</span>
                    </div>
                    <button type="button" class="atlas-bt-toggle" id="atlasBtToggleBtn">展开体检详情 ▾</button>
                </div>
                <div class="atlas-bt-detail-body" id="atlasBtDetailBody" style="display: none;">
                    <div class="atlas-bt-regime-tabs" id="atlasBtRegimeTabs">
                        <button type="button" class="atlas-chip active" data-bt-regime="all">全部样本窗口</button>
                        <button type="button" class="atlas-chip" data-bt-regime="rebound_window">大盘回调反弹窗口</button>
                        <button type="button" class="atlas-chip" data-bt-regime="normal_window">震荡趋势常态</button>
                    </div>
                    <div class="atlas-bt-table-wrap" id="atlasBtTableWrap"></div>
                    <div class="atlas-bt-caveats" id="atlasBtCaveats"></div>
                </div>
            </section>

            <footer class="atlas-footer">
                <p id="atlasDisclaimer">共振攻击图谱为多维客观规则筛选与形态结构描述，不构成未来涨跌承诺或投资建议；请结合分歧承接与结构防守严格风控。</p>
            </footer>
        </main>
`;

