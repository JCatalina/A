import logging
import concurrent.futures
import threading
import time
from collections import OrderedDict
from typing import Dict, List, Any, Optional
import pandas as pd

from core.http_client import get_request_priority, request_priority
from data_fetcher import DataFetcher, is_placeholder_stock_name
from indicator_engine import IndicatorEngine
from cluster_engine import ClusterEngine
from prediction_engine import PredictionEngine
from wave_engine import WaveEngine

logger = logging.getLogger(__name__)

# 无任何扫描结果时的演示标的池（服务启动后的核心池预分析，结果标记 is_demo）
DEMO_CODES = [
    "600519", "300750", "300308", "002594", "300033",
    "601127", "002475", "600900", "002460", "300274",
    "601899", "600028", "002230", "601138"
]


class ScannerEngine:
    """
    全A股盘后规则筛选批量扫描与选股雷达引擎
    """

    def __init__(self, data_fetcher: DataFetcher, factor_engine=None):
        self.fetcher = data_fetcher
        self.factor_engine = factor_engine     # v3.1: 横截面因子模型 (可选, 缺失时输出 available=False)
        self.last_results = {}
        self.is_scanning = False
        self.scan_progress = 0
        self.has_scan_results = False          # 是否已产生过真实扫描结果（防止演示数据反向覆盖）
        self._demo_lock = threading.Lock()     # 演示数据填充互斥锁（避免并发请求重复分析/惊群）
        self._scan_lock = threading.Lock()     # 扫描状态位互斥 (检查-置位原子化, 防并发重复全池扫描)
        self._single_cache_lock = threading.Lock()
        self._single_cache: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._single_refreshing: set = set()

    def analyze_single_stock(
        self,
        code: str,
        stock_info: Optional[Dict[str, Any]] = None,
        period: str = "daily",
        asof_date: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        深度分析单只股票：获取日周K线、计算全套指标、聚类支撑压力位、生成预测与交易计划
        asof_date: 可选历史交易日 YYYY-MM-DD，严格点时间截断至 <= asof_date
        """
        try:
            asof = str(asof_date).strip()[:10] if asof_date else None
            use_cache = stock_info is None
            ck = (str(code).strip(), str(period), asof or "live")
            if use_cache:
                now_ts = time.time()
                ttl = 300.0 if asof else 20.0
                with self._single_cache_lock:
                    hit = self._single_cache.get(ck)
                if hit:
                    if (now_ts - hit[0]) < ttl:
                        cached_res = hit[1]
                        if isinstance(cached_res, dict) and is_placeholder_stock_name(cached_res.get("name"), code):
                            fixed_name = self.fetcher.get_stock_name(code, allow_remote=True)
                            if fixed_name and not is_placeholder_stock_name(fixed_name, code):
                                cached_res = dict(cached_res, name=fixed_name)
                                with self._single_cache_lock:
                                    self._single_cache[ck] = (hit[0], cached_res)
                        return cached_res
                    # 实时分析过期 SWR：先秒返旧值，后台单飞刷新
                    if asof is None:
                        need_bg = False
                        with self._single_cache_lock:
                            if ck not in self._single_refreshing:
                                self._single_refreshing.add(ck)
                                need_bg = True
                        if need_bg:
                            def _bg_single() -> None:
                                try:
                                    with request_priority("background"):
                                        res_bg = self._analyze_single_stock_sync(code, None, period, None)
                                    if res_bg:
                                        with self._single_cache_lock:
                                            self._single_cache[ck] = (time.time(), res_bg)
                                            self._single_cache.move_to_end(ck)
                                            while len(self._single_cache) > 80:
                                                self._single_cache.popitem(last=False)
                                finally:
                                    with self._single_cache_lock:
                                        self._single_refreshing.discard(ck)
                            threading.Thread(target=_bg_single, daemon=True, name=f"stock-swr-{code}").start()
                        return hit[1]

            res = self._analyze_single_stock_sync(code, stock_info, period, asof)
            if res and use_cache:
                with self._single_cache_lock:
                    self._single_cache[ck] = (time.time(), res)
                    self._single_cache.move_to_end(ck)
                    while len(self._single_cache) > 80:
                        self._single_cache.popitem(last=False)
            return res
        except Exception as e:
            logger.error(f"Error analyzing stock {code}: {e}", exc_info=True)
            return None

    def _analyze_single_stock_sync(
        self,
        code: str,
        stock_info: Optional[Dict[str, Any]],
        period: str,
        asof: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        try:
            # 如果未传入 stock_info，自动从股票列表检索补全
            if not stock_info:
                all_stocks = self.fetcher.get_stock_list()
                stock_info = next((s for s in all_stocks if s["code"] == code), None)

            # 1 & 2. 并发获取日K线与周K线（将原本串行双路网络请求耗时砍半）
            daily_count = 500 if asof else 250
            weekly_count = 300 if asof else 260
            prio = get_request_priority()

            def _fetch_k(p_name: str, cnt: int):
                with request_priority(prio):
                    return self.fetcher.get_kline(code, period=p_name, count=cnt)

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f_d = ex.submit(_fetch_k, "daily", daily_count)
                f_w = ex.submit(_fetch_k, "weekly", weekly_count)
                df_daily = f_d.result()
                df_weekly = f_w.result()

            if asof and not df_daily.empty:
                daily_attrs = dict(df_daily.attrs)
                df_daily = df_daily[df_daily["date"].astype(str).str[:10] <= asof].reset_index(drop=True)
                df_daily.attrs.update(daily_attrs)
            if df_daily.empty or len(df_daily) < 60:
                return None

            if asof and not df_weekly.empty:
                weekly_attrs = dict(df_weekly.attrs)
                df_weekly = df_weekly[df_weekly["date"].astype(str).str[:10] <= asof].reset_index(drop=True)
                df_weekly.attrs.update(weekly_attrs)

            data_quality = {"daily": dict(df_daily.attrs), "weekly": dict(df_weekly.attrs), "warnings": []}
            if df_daily.attrs.get("adjustment") != "qfq":
                data_quality["warnings"].append("日线非明确前复权口径，除权可能影响技术指标；不用于严格历史评估")
            if (not df_weekly.empty and
                    df_daily.attrs.get("adjustment", "unknown") != df_weekly.attrs.get("adjustment", "unknown")):
                data_quality["warnings"].append("日周线复权口径不一致，已禁用周线参与评分")
                df_weekly = pd.DataFrame()

            # 3. 计算日K全套指标
            ind_daily = IndicatorEngine.calculate_all_indicators(df_daily)

            # 4. 计算周K全套指标
            ind_weekly = None
            if not df_weekly.empty and len(df_weekly) >= 10:
                ind_weekly = IndicatorEngine.calculate_all_indicators(df_weekly)

            # 日K最后一根已由数据层合并实时快照，直接取最新值，避免重复请求实时接口；回放模式严禁混入今日 stock_info 换手率
            current_price = float(df_daily['close'].iloc[-1])
            change_pct = round(float(df_daily['change_pct'].iloc[-1]), 2)
            volume = float(df_daily['volume'].iloc[-1])
            if 'turnover' in df_daily.columns and pd.notna(df_daily['turnover'].iloc[-1]):
                turnover = float(df_daily['turnover'].iloc[-1])
            elif not asof and stock_info:
                turnover = float(stock_info.get("turnover", 0.0) or 0.0)
            else:
                turnover = 0.0

            # 5. 支撑位与压力位价格带聚类
            clustered_levels = ClusterEngine.cluster_support_resistance(
                current_price=current_price,
                indicators_daily=ind_daily,
                indicators_weekly=ind_weekly
            )

            # 6. 大概率走势预测与量化交易计划
            prediction = PredictionEngine.predict_and_plan(
                df_daily=df_daily,
                df_weekly=df_weekly,
                indicators_daily=ind_daily,
                indicators_weekly=ind_weekly,
                clustered_levels=clustered_levels
            )

            # 6b. 横截面因子分 (走前验证过的量价因子模型; 池内查表, 池外用自身日K映射到池内分位; 回放模式禁用防前视)
            if asof:
                factor_model = {
                    "available": False,
                    "reason": "历史回放模式下横截面因子池仅基于最新截面建立，为防前视偏差已暂停展示",
                }
            else:
                factor_model = {"available": False, "reason": "factor engine not configured"}
                if self.factor_engine is not None:
                    try:
                        df_factor = df_daily
                        if not self.factor_engine.in_universe(code):
                            # 池外标的: 12-1 动量/52 周高点需要 >252 根, 单独多拉一段 (池内直接查表, 无此开销)
                            df_factor = self.fetcher.get_kline(code, period="daily", count=330)
                        factor_model = self.factor_engine.score(code, df_factor)
                    except Exception as e:
                        logger.warning(f"factor score failed {code}: {e}")
                        factor_model = {"available": False, "reason": f"error: {e}"}

            # 7. 提取基础信息 (权威字典 -> 运行时学习缓存 -> 实时列表 -> 本地PIT -> 腾讯简版反查，彻底杜绝 '标的xxxxxx')
            name = self.fetcher.get_stock_name(
                code,
                fallback=(stock_info or {}).get("name"),
                allow_remote=True,
            )
            industry = self.fetcher.get_stock_industry(code)

            # 根据请求的周期选择图表主数据源 (日K 或 周K)
            target_df = ind_weekly["df"] if (period == "weekly" and ind_weekly and not ind_weekly["df"].empty) else ind_daily["df"]
            chart_df = target_df.iloc[-120:].copy()
            kline_chart_data = []
            for _, r in chart_df.iterrows():
                kline_chart_data.append({
                    "date": r["date"],
                    "open": round(float(r["open"]), 2),
                    "close": round(float(r["close"]), 2),
                    "low": round(float(r["low"]), 2),
                    "high": round(float(r["high"]), 2),
                    "volume": round(float(r["volume"]), 0),
                    "ma5": round(float(r.get("ma_5", 0)), 2) if pd.notna(r.get("ma_5")) else None,
                    "ma20": round(float(r.get("ma_20", 0)), 2) if pd.notna(r.get("ma_20")) else None,
                    "ma60": round(float(r.get("ma_60", 0)), 2) if pd.notna(r.get("ma_60")) else None,
                    "boll_upper": round(float(r.get("boll_upper", 0)), 2) if pd.notna(r.get("boll_upper")) else None,
                    "boll_lower": round(float(r.get("boll_lower", 0)), 2) if pd.notna(r.get("boll_lower")) else None,
                    "macd_dif": round(float(r.get("macd_dif", 0)), 3) if pd.notna(r.get("macd_dif")) else 0,
                    "macd_dea": round(float(r.get("macd_dea", 0)), 3) if pd.notna(r.get("macd_dea")) else 0,
                    "macd_hist": round(float(r.get("macd_hist", 0)), 3) if pd.notna(r.get("macd_hist")) else 0,
                    "kdj_k": round(float(r.get("kdj_k", 50)), 1) if pd.notna(r.get("kdj_k")) else 50,
                    "kdj_d": round(float(r.get("kdj_d", 50)), 1) if pd.notna(r.get("kdj_d")) else 50,
                    "kdj_j": round(float(r.get("kdj_j", 50)), 1) if pd.notna(r.get("kdj_j")) else 50,
                    # v4.2.0 新增指标字段 (纯展示层导出, 未参与评分与策略匹配)
                    "bbi": round(float(r.get("bbi", 0)), 2) if pd.notna(r.get("bbi")) else None,
                    "skdj_k": round(float(r.get("skdj_k", 50)), 1) if pd.notna(r.get("skdj_k")) else 50,
                    "skdj_d": round(float(r.get("skdj_d", 50)), 1) if pd.notna(r.get("skdj_d")) else 50,
                    "skdj_j": round(float(r.get("skdj_j", 50)), 1) if pd.notna(r.get("skdj_j")) else 50,
                    "dmi_pdi": round(float(r.get("dmi_pdi", 0)), 1) if pd.notna(r.get("dmi_pdi")) else 0,
                    "dmi_mdi": round(float(r.get("dmi_mdi", 0)), 1) if pd.notna(r.get("dmi_mdi")) else 0,
                    "dmi_adx": round(float(r.get("dmi_adx", 0)), 1) if pd.notna(r.get("dmi_adx")) else 0,
                    "dmi_adxr": round(float(r.get("dmi_adxr", 0)), 1) if pd.notna(r.get("dmi_adxr")) else 0,
                    "obv": round(float(r.get("obv", 0)), 0) if pd.notna(r.get("obv")) else 0,
                    "mfi": round(float(r.get("mfi", 50)), 1) if pd.notna(r.get("mfi")) else 50
                })

            daily_df_ind = ind_daily["df"]
            d_last = daily_df_ind.iloc[-1]
            d_prev = daily_df_ind.iloc[-2] if len(daily_df_ind) >= 2 else d_last
            daily_snapshot = {
                "open": round(float(d_last["open"]), 2),
                "close": round(float(d_last["close"]), 2),
                "high": round(float(d_last["high"]), 2),
                "low": round(float(d_last["low"]), 2),
                "prev_close": round(float(d_prev["close"]), 2),
                "kdj_j": round(float(d_last["kdj_j"]), 1) if pd.notna(d_last.get("kdj_j")) else 50.0,
                "boll_lower": round(float(d_last["boll_lower"]), 2) if pd.notna(d_last.get("boll_lower")) else None,
            }

            wave_data = WaveEngine.analyze_waves(kline_chart_data, price_decimals=2, scale_hint=period)

            return {
                "code": code,
                "name": name,
                "industry": industry,
                "asof_date": str(df_daily["date"].iloc[-1])[:10],
                "is_replay": bool(asof),
                "price": current_price,
                "change_pct": change_pct,
                "volume": volume,
                "turnover": turnover,
                "daily_snapshot": daily_snapshot,
                "chips": ind_daily.get("chips", {}),
                "divergences": ind_daily.get("divergences", {}),
                "structure": ind_daily.get("structure", {}),
                "volume_features": ind_daily.get("volume_features", {}),
                "clustered_levels": clustered_levels,
                "prediction": prediction,
                "factor_model": factor_model,
                "data_quality": data_quality,
                "kline_chart_data": kline_chart_data,
                "wave_data": wave_data,
            }
        except Exception as e:
            logger.error(f"Error analyzing stock {code}: {e}", exc_info=True)
            return None

    @staticmethod
    def match_strategies(res: Dict[str, Any]) -> List[str]:
        """
        统一的四大规则筛选策略匹配器 (盘后扫描与演示数据共用，保证口径一致)
        策略条件与 ALGORITHM_DOC.md 第6节对齐
        """
        pred = res.get("prediction", {}) or {}
        sig_type = pred.get("signal_type", "")
        plan = pred.get("trade_plan", {}) or {}
        rr = plan.get("rr_ratio", 1.0)
        chips = res.get("chips", {}) or {}
        divs = res.get("divergences", {}) or {}
        levels = res.get("clustered_levels", {}) or {}
        vol_features = res.get("volume_features", {}) or {}

        # v2.6: 删除"回测胜率≥70%"硬门槛。点时间评估(§14.2)证明单股样本内胜率无预测力
        # (pooled Rank-IC=0.005, t=0.64), 文档明确要求"不应再作为选股过滤条件或概率融合输入"。

        nearest_s = levels.get("nearest_support")
        nearest_r = levels.get("nearest_resistance")
        s_dist = (res["price"] - nearest_s["center_price"]) / res["price"] * 100 if nearest_s else 999.0
        r_dist = (nearest_r["center_price"] - res["price"]) / res["price"] * 100 if nearest_r else 999.0

        kline_data = res.get("kline_chart_data") or []
        last_kline = kline_data[-1] if kline_data else {}
        # 优先使用日线快照，避免前端按周K分析时 kline_chart_data 混用周线指标
        snap = res.get("daily_snapshot") or last_kline
        kdj_j = snap.get("kdj_j", last_kline.get("kdj_j", 50))
        snap_open = snap.get("open")
        snap_close = snap.get("close", res.get("price"))
        snap_prev_close = snap.get("prev_close")

        matched = []

        # 策略1: 短线·回踩强支撑
        # S1上方≤2.5%, KDJ超卖或回踩信号, 盈亏比≥2.2
        # v2.6: 删除星级≥3与回测胜率≥70%门槛(星级与反弹率反向、胜率无预测力, 见§14.2)
        if (0 <= s_dist <= 2.5
                and (kdj_j < 30 or sig_type == "BUY_SUPPORT_PULLBACK")
                and rr >= 2.2):
            matched.append("SUPPORT_PULLBACK")

        # 策略2: 短线·放量突破
        # 放量≥1.6×前5日均量(vol_ratio口径已排除当日), 逼近R1≤2.5% 或 刚放量阳线站上原阻力(转为S1且0≤s_dist≤1.5%), 获利盘≥70%
        vol_ratio = vol_features.get("vol_ratio", 1.0)
        just_broke_to_support = (
            nearest_s is not None
            and 0 <= s_dist <= 1.5
            and snap_open is not None
            and snap_close is not None
            and snap_close > snap_open
            and snap_prev_close is not None
            and snap_prev_close <= nearest_s["center_price"] * 1.005
        )
        if (vol_ratio >= 1.6
                and (-1.5 <= r_dist <= 2.5 or just_broke_to_support)
                and chips.get("profit_ratio", 0) >= 70):
            matched.append("BREAKOUT_PRESSURE")

        # 策略3: 中线·主升浪起爆
        # 周K主升多头排列 + 90%筹码集中度≤10%(单峰控盘) + 现价高于POC≥2%
        # v2.6: 删除回测胜率≥70%门槛(无预测力, 见§14.2)
        is_weekly_bull = "主升多头" in pred.get("weekly_trend_text", "")
        is_single_peak = chips.get("concentration_90", 99) <= 10
        is_above_poc = res["price"] > chips.get("poc", 0) * 1.02 if chips.get("poc") else False
        if is_weekly_bull and is_single_peak and is_above_poc:
            matched.append("MAIN_WAVE_TREND")

        # 策略4: 超跌·多重底背离
        # 触及布林下轨(≤下轨×1.01) 或 日线MACD底背离, 且KDJ J<15 极度超卖
        # v2.6: 加缩量收敛条件(vol_ratio≤1.2)。评估显示超跌抄底类条件普遍负lift(-2~-3.2pp),
        # 均值回归在该池不成立; 缩小口径至"卖压衰竭"场景, 待扩池复测后再校准阈值
        boll_lower = snap.get("boll_lower") or last_kline.get("boll_lower") or 0
        near_boll_lower = boll_lower > 0 and res["price"] <= boll_lower * 1.01
        has_bullish_div = divs.get("bullish_divergence", False)
        if (near_boll_lower or has_bullish_div) and kdj_j < 15 and vol_ratio <= 1.2:
            matched.append("OVERSOLD_DIVERGENCE")

        # 策略5: 异常放量激增 (v4.10.0)
        # 放量≥2.0×前5日均量(vol_ratio口径已排除当日), 当日上涨收阳且收盘实体位置>=45%(过滤长上影墓碑线与放量巨阴)
        snap_high = snap.get("high")
        snap_low = snap.get("low")
        close_pos_ok = True
        if snap_high is not None and snap_low is not None and snap_high > snap_low and snap_close is not None:
            close_pos_ok = ((snap_close - snap_low) / (snap_high - snap_low)) >= 0.45
        if (
            vol_ratio >= 2.0
            and res.get("change_pct", 0) > 0
            and snap_open is not None
            and snap_close is not None
            and snap_close >= snap_open
            and close_pos_ok
        ):
            matched.append("VOLUME_SURGE")

        return matched

    def scan_market(self, strategy: str = "ALL", limit_stocks: int = 150, max_workers: int = 8) -> List[Dict[str, Any]]:
        """
        批量扫描股票池并按规则筛选策略筛选
        strategy: 'ALL', 'SUPPORT_PULLBACK', 'BREAKOUT_PRESSURE', 'MAIN_WAVE_TREND', 'OVERSOLD_DIVERGENCE'
        结果统一以全量命中列表写入 last_results["ALL"]，读取路径按策略实时过滤，
        保证"全部/单策略"各视图与最新一次扫描严格一致（不再按 strategy 分键存储产生新旧错位）。
        """
        with self._scan_lock:
            if self.is_scanning:
                logger.info("scan_market: 已有扫描进行中, 返回最近一次结果")
                return self.last_results.get("ALL", [])
            self.is_scanning = True
        self.scan_progress = 0
        results: List[Dict[str, Any]] = []
        scan_completed_ok = False
        try:
            # 获取全A股活跃池（新浪按成交额降序，过滤占位/低价/低流动性）
            stock_list = self.fetcher.get_stock_list()
            if not stock_list:
                self.scan_progress = 100
                return []

            valid_stocks = [
                s for s in stock_list
                if not s.get("is_demo")
                and not str(s.get("name", "")).startswith(("ST", "*ST", "退"))
                and s["price"] > 2.0 and s["amount"] > 10000000
            ]
            if not valid_stocks:
                self.scan_progress = 100
                return []
            valid_stocks.sort(key=lambda x: x["amount"], reverse=True)
            target_stocks = valid_stocks[:limit_stocks]

            total = max(len(target_stocks), 1)
            completed = 0

            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_to_stock = {
                    executor.submit(self.analyze_single_stock, s["code"], s): s
                    for s in target_stocks
                }
                for future in concurrent.futures.as_completed(future_to_stock):
                    completed += 1
                    self.scan_progress = int((completed / total) * 100)
                    try:
                        res = future.result()
                        if res and res.get("prediction"):
                            matched = ScannerEngine.match_strategies(res)
                            if matched:
                                res["matched_strategies"] = matched
                                results.append(res)
                    except Exception as e:
                        logger.warning(f"Scan stock error: {e}")

            # 排序：多头评分从高到低，盈亏比从大到小
            results.sort(
                key=lambda x: (
                    x["prediction"].get("bullish_score", x["prediction"].get("bullish_probability", 0)),
                    x["prediction"].get("trade_plan", {}).get("rr_ratio", 0)
                ),
                reverse=True
            )
            scan_completed_ok = True

            if strategy != "ALL":
                return [r for r in results if strategy in r.get("matched_strategies", [])]
            return results
        finally:
            # 扫描正常结束(即使0命中也刷新，避免旧结果残留)或中途异常但已有部分结果时落盘
            if scan_completed_ok or results:
                # 整体替换：清除所有旧键(含演示数据)，全部视图统一以最新一次扫描为准
                self.last_results = {"ALL": results}
                self.has_scan_results = True
            # 无论正常结束还是异常中断，务必复位扫描状态，避免前端无限轮询、后续扫描被锁死
            with self._scan_lock:
                self.scan_progress = 100
                self.is_scanning = False

    def ensure_demo_results(self) -> List[Dict[str, Any]]:
        """
        无任何扫描结果时填充演示数据（核心池预分析，标记 is_demo）。
        线程安全 + 双重检查：
        - 真实扫描进行中/已完成时直接返回现有结果，绝不触发演示分析；
        - 并发请求共用一次演示分析（互斥锁），杜绝惊群；
        - 提交前再次校验，保证演示数据永远不会覆盖等待期间完成的真实扫描结果。
        """
        if self.has_scan_results or self.is_scanning or "ALL" in self.last_results:
            return self.last_results.get("ALL", [])

        with self._demo_lock:
            # 双检：等锁期间真实扫描可能已经启动/完成
            if self.has_scan_results or self.is_scanning or "ALL" in self.last_results:
                return self.last_results.get("ALL", [])

            demo_results = []
            for c in DEMO_CODES:
                stk_res = self.analyze_single_stock(c)
                if stk_res:
                    # 与正式扫描完全一致的严格策略匹配，不放水
                    stk_res["matched_strategies"] = ScannerEngine.match_strategies(stk_res)
                    stk_res["is_demo"] = True  # 前端展示"演示"角标
                    demo_results.append(stk_res)

            demo_results.sort(key=lambda x: x["prediction"].get("bullish_score", x["prediction"].get("bullish_probability", 0)), reverse=True)

            # 提交前终检：若等待期间真实扫描已完成/启动，丢弃演示数据
            if not self.has_scan_results and not self.is_scanning:
                self.last_results = {"ALL": demo_results}
            return self.last_results.get("ALL", [])
