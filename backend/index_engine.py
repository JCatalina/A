import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import requests
import pandas as pd
import numpy as np
from datetime import datetime
from core.atomic_io import atomic_write_json
from core.cn_calendar import now_cn
from typing import Dict, List, Any, Optional

from indicator_engine import IndicatorEngine
from cluster_engine import ClusterEngine
from wave_engine import WaveEngine
from core.http_client import ThreadLocalHttpClient, get_request_priority, request_priority, throttled_request
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

INDEX_META_MAP = {
    "sh000001": {"name": "上证指数", "symbol": "sh000001", "desc": "A股核心风向标/大盘主板"},
    "sz399001": {"name": "深证成指", "symbol": "sz399001", "desc": "深市核心主板成长代表"},
    "sz399006": {"name": "创业板指", "symbol": "sz399006", "desc": "新能源/成长科技风向标"},
    "sh000688": {"name": "科创50", "symbol": "sh000688", "desc": "硬科技/芯片半导体核心"}
}

# 状态色使用 hex 而非 CSS 变量：前端需在色值后拼接透明度(如 + '15')，CSS 变量无法参与字符串拼接
IDX_COLOR_GREEN = "#00F5A0"
IDX_COLOR_CYAN = "#00D2FF"
IDX_COLOR_RED = "#FF3366"
IDX_COLOR_GOLD = "#FFAA00"
IDX_COLOR_DIM = "#64748b"

class IndexEngine:
    """
    大盘各大核心指数多周期（30分、60分、日K、周K）深度研判引擎
    """
    # v2.7: 原始行情数据分级 TTL — 数据抓取与指标计算分离, 计算永远在缓存之上实时进行
    KLINE_TTL = {"30": 20, "60": 20, "240": 60, "1200": 300}
    REALTIME_TTL = 10
    # v2.9: 指数元数据与默认标的下沉为类属性, 供跨市场子类(如美股)覆盖而不改动缓存/研判主干
    META_MAP = INDEX_META_MAP
    DEFAULT_SYMBOL = "sh000001"
    # 预热/研判所需的各周期K线根数 (60分130根、周K260根保证 MA120/MA250 为真实窗口)
    PERIOD_COUNTS = {"30": 100, "60": 130, "240": 250, "1200": 260}
    CHANNEL_PREFIX = "macro"

    def __init__(self):
        self._http = ThreadLocalHttpClient(
            pool_size=12,
            default_timeout=6.0,
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Referer": "https://finance.sina.com.cn",
            },
        )
        self._custom_session: Optional[requests.Session] = None
        self._macro_cache: Dict[str, tuple] = {}  # (symbol:scale) -> (ts, result), TTL 分级缓存
        self._disk_snapshots: Dict[str, Dict[str, Any]] = {}  # 冷启动磁盘快照（独立隔离，不污染 _macro_cache）
        self._kline_cache: Dict[tuple, tuple] = {}  # (symbol, scale, count) -> (ts, df), 原始K线 TTL 缓存
        self._rt_cache: Dict[str, tuple] = {}      # symbol -> (ts, 实时快照)
        self._http_lock = threading.RLock()        # 仅用于外部注入自定义 session 时的向后兼容保护
        self._cache_lock = threading.RLock()
        self._recompute_lock = threading.Lock()
        self._recomputing: set = set()             # 后台刷新去重键集合
        self._inflight_lock = threading.Lock()
        self._inflight_events: Dict[str, threading.Event] = {}
        self._snapshot_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "live")
        self._hydrate_macro_snapshots()

    @property
    def session(self) -> requests.Session:
        if self._custom_session is not None:
            return self._custom_session
        return self._http.get_session()

    @session.setter
    def session(self, val: requests.Session) -> None:
        self._custom_session = val

    def _http_get_direct(self, url: str, timeout: float = 6.0):
        """无全局锁并发 HTTP GET（兼容单测手动替换 engine.session）。"""
        if self._custom_session is not None:
            with throttled_request(url):
                with self._http_lock:
                    return self._custom_session.get(url, timeout=timeout)
        sess = self._http.get_session()
        with throttled_request(url) as probe:
            resp = sess.get(url, timeout=timeout)
            sc = getattr(resp, "status_code", None)
            if isinstance(sc, int):
                if sc == 429 or sc >= 500:
                    probe.mark_error(f"HTTP {sc}")
                elif sc >= 400:
                    probe.mark_client_error(f"HTTP {sc}")
            return resp

    def _macro_snapshot_path(self, symbol: str, scale: str) -> str:
        safe_sym = "".join(ch for ch in str(symbol) if ch.isalnum() or ch in ("_", "-"))
        safe_sc = "".join(ch for ch in str(scale) if ch.isalnum() or ch in ("_", "-"))
        return os.path.join(self._snapshot_dir, f"{self.CHANNEL_PREFIX}_{safe_sym}_{safe_sc}.json")

    def _hydrate_macro_snapshots(self) -> None:
        if not os.path.isdir(self._snapshot_dir):
            return
        now_ts = time.time()
        default_scale = "240" if "240" in self.PERIOD_COUNTS else next(iter(self.PERIOD_COUNTS))
        for sym in self.META_MAP:
            path = self._macro_snapshot_path(sym, default_scale)
            if not os.path.exists(path):
                continue
            try:
                if (now_ts - os.path.getmtime(path)) > 7 * 86400:
                    continue
                with open(path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
                if isinstance(payload, dict) and payload.get("symbol") == sym and payload.get("periods"):
                    # 放入独立冷启动快照池：首次实时请求秒返并触发后台刷新，同时不污染 _macro_cache
                    self._disk_snapshots[f"{sym}:{default_scale}"] = payload
            except Exception:
                pass

    def _save_macro_snapshot(self, symbol: str, scale: str, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict) or payload.get("is_replay"):
            return
        default_scale = "240" if "240" in self.PERIOD_COUNTS else next(iter(self.PERIOD_COUNTS))
        if str(scale) != str(default_scale):
            return
        try:
            atomic_write_json(self._macro_snapshot_path(symbol, scale), payload, ensure_ascii=False)
        except Exception as e:
            logger.debug("save macro snapshot failed %s:%s: %s", symbol, scale, e)

    def fetch_index_realtime(self, symbol: str) -> Optional[Dict[str, Any]]:
        """获取指数实时快照 (v2.7: 10s TTL 内存缓存, 避免 K线合并与研判入口重复打点)"""
        cached = self._rt_cache.get(symbol)
        if cached and (time.time() - cached[0]) < self.REALTIME_TTL:
            return cached[1]
        rt = self._fetch_index_realtime_raw(symbol)
        if rt:
            self._rt_cache[symbol] = (time.time(), rt)
        return rt

    def _fetch_index_realtime_raw(self, symbol: str) -> Optional[Dict[str, Any]]:
        """获取指数实时快照（改进：获取完整OHLC数据）"""
        # 使用完整接口而非简化接口，获取完整OHLC
        url = f"http://qt.gtimg.cn/q={symbol}"
        try:
            resp = self._http_get_direct(url, timeout=4)
            resp.encoding = "gbk"
            parts = resp.text.strip().split("~")
            if len(parts) >= 35:
                price = float(parts[3]) if parts[3] else 0.0
                if price <= 0:
                    return None
                open_p = float(parts[5]) if parts[5] else price
                high = float(parts[33]) if parts[33] else price
                low = float(parts[34]) if parts[34] else price
                # 零值防御：未开盘/异常时接口返回 "0.00"
                if open_p <= 0: open_p = price
                if high <= 0: high = max(price, open_p)
                if low <= 0: low = min(price, open_p)
                chg = float(parts[32]) if parts[32] else 0.0
                vol = float(parts[6]) * 100 if parts[6] else 0.0
                amount = float(parts[37]) * 10000 if len(parts) > 37 and parts[37] else 0.0
                date_str = parts[30][:8] if len(parts[30]) >= 8 else now_cn().strftime("%Y%m%d")
                formatted_date = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
                return {
                    "date": formatted_date,
                    "open": open_p,
                    "close": price,
                    "high": high,
                    "low": low,
                    "change_pct": chg,
                    "volume": vol,
                    "amount": amount
                }
            # 完整接口响应段数不足 35 说明报文截断或异常，绝不按 s_ 简化接口错位解析
            logger.warning(f"Index realtime quote malformed for {symbol}: len={len(parts)}")
        except Exception as e:
            logger.warning(f"Fetch index realtime quote error {symbol}: {e}")
        return None

    def fetch_index_kline(
        self,
        symbol: str,
        scale: str,
        count: int = 150,
        include_realtime: bool = True,
        asof_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        获取指定周期的指数K线 (自动合并当日最新实时数据; v2.7 原始K线 TTL 缓存: 分时20s/日K60s/周K300s)
        scale: 30(30分钟), 60(60分钟), 240(日K), 1200(周K)
        asof_date: 非空时禁用实时合并并严格截断至 <= asof_date (YYYY-MM-DD)
        """
        cutoff = str(asof_date).strip()[:10] if asof_date else None
        merge_rt = bool(include_realtime and not cutoff)
        key = (symbol, str(scale), count, merge_rt)
        cached = self._kline_cache.get(key)
        if cached and (time.time() - cached[0]) < self.KLINE_TTL.get(str(scale), 60):
            df_cached = cached[1]
            if cutoff and not df_cached.empty:
                return df_cached[df_cached["date"].astype(str).str[:10] <= cutoff].reset_index(drop=True).copy()
            return df_cached.copy()

        url = f"http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={symbol}&scale={scale}&ma=no&datalen={count}"
        df = pd.DataFrame()
        try:
            resp = self._http_get_direct(url, timeout=6)
            if resp.status_code == 200:
                raw_data = resp.json()
                if raw_data and isinstance(raw_data, list):
                    rows = []
                    prev_c = None
                    for item in raw_data:
                        o = float(item["open"])
                        c = float(item["close"])
                        h = float(item["high"])
                        l = float(item["low"])
                        v = float(item["volume"])
                        d = str(item["day"])
                        # 标准昨收涨跌幅口径
                        if prev_c and prev_c > 0:
                            chg_pct = round((c - prev_c) / prev_c * 100, 2)
                        else:
                            chg_pct = round((c - o) / o * 100, 2)
                        prev_c = c

                        rows.append({
                            "date": d,
                            "open": o,
                            "close": c,
                            "high": h,
                            "low": l,
                            "volume": v,
                            "amount": v * ((o + c) / 2),
                            "change_pct": chg_pct
                        })
                    df = pd.DataFrame(rows)
        except Exception as e:
            logger.error(f"Fetch index klines error {symbol} scale {scale}: {e}")

        # 动态合并当日实时数据 (改进：使用完整OHLC；历史回放或禁用实时时跳过)
        if merge_rt and scale == "240" and not df.empty:
            rt = self.fetch_index_realtime(symbol)
            if rt and rt["close"] > 0:
                last_d = str(df["date"].iloc[-1]).split(" ")[0]
                if rt["date"] > last_d:
                    new_row = {
                        "date": rt["date"],
                        "open": rt.get("open", rt["close"]),
                        "close": rt["close"],
                        "high": rt.get("high", rt["close"]),
                        "low": rt.get("low", rt["close"]),
                        "volume": rt["volume"],
                        "amount": rt.get("amount", 0),
                        "change_pct": rt["change_pct"]
                    }
                    df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
                elif rt["date"] == last_d:
                    df.loc[df.index[-1], "close"] = rt["close"]
                    if "high" in rt and rt["high"] > 0:
                        df.loc[df.index[-1], "high"] = max(df["high"].iloc[-1], rt["high"])
                    if "low" in rt and rt["low"] > 0:
                        df.loc[df.index[-1], "low"] = min(df["low"].iloc[-1], rt["low"])
                    if rt.get("volume", 0) > 0:
                        df.loc[df.index[-1], "volume"] = rt["volume"]
                    if rt.get("amount", 0) > 0:
                        df.loc[df.index[-1], "amount"] = rt["amount"]
                    if "change_pct" in rt and rt["change_pct"] is not None:
                        df.loc[df.index[-1], "change_pct"] = rt["change_pct"]

        if not df.empty:
            self._kline_cache[key] = (time.time(), df.copy())
        if cutoff and not df.empty:
            df = df[df["date"].astype(str).str[:10] <= cutoff].reset_index(drop=True)
        return df.copy()

    def analyze_single_period(self, df: pd.DataFrame, period_name: str) -> Dict[str, Any]:
        """
        对单个周期计算技术特征、斜率、量比与方向分
        """
        if df.empty or len(df) < 15:
            return {
                "period_name": period_name,
                "status_tag": "数据加载中",
                "status_color": IDX_COLOR_DIM,
                "rebound_cond": 0.0,
                "pullback_risk": 0.0,
                "direction_score": "+0.00",
                "slope_text": "+0.00 ATR/根",
                "volume_ratio": "1.00",
                "last_time": "--",
                "status_desc": "暂无足够数据",
                "understanding": "数据采集中..."
            }

        ind = IndicatorEngine.calculate_all_indicators(df)
        df_calc = ind.get("df", df)
        last_row = df_calc.iloc[-1]
        prev_row = df_calc.iloc[-2] if len(df_calc) >= 2 else last_row

        c = float(last_row["close"])
        ma20_raw = last_row.get("ma_20", np.nan)
        ma60_raw = last_row.get("ma_60", np.nan)
        has_ma20 = pd.notna(ma20_raw) and np.isfinite(float(ma20_raw))
        has_ma60 = pd.notna(ma60_raw) and np.isfinite(float(ma60_raw))
        ma20 = float(ma20_raw) if has_ma20 else c
        ma60 = float(ma60_raw) if has_ma60 else ma20
        dif = float(last_row["macd_dif"]) if pd.notna(last_row.get("macd_dif")) else 0.0
        dea = float(last_row["macd_dea"]) if pd.notna(last_row.get("macd_dea")) else 0.0
        hist = float(last_row["macd_hist"]) if pd.notna(last_row.get("macd_hist")) else 0.0
        kdj_j = float(last_row["kdj_j"]) if pd.notna(last_row.get("kdj_j")) else 50.0
        atr_raw = last_row.get("atr", np.nan)
        atr = float(atr_raw) if (pd.notna(atr_raw) and np.isfinite(float(atr_raw)) and float(atr_raw) > 0) else max(c * 0.01, 1e-6)
        vol = float(last_row["volume"])
        # v3.0 口径统一: 量比 = 当根量 / 前5根均量(不含当根), 与 IndicatorEngine.vol_ratio 一致。
        # 原实现分母含当根(vol/vol_ma5), 放量日被自身稀释、缩量日被自身抬高, 且与个股面板口径不同。
        vr = last_row.get("vol_ratio", np.nan)
        if pd.isna(vr):
            vol_ma5_prev = float(last_row.get("vol_ma5_prev", np.nan))
            vr = vol / vol_ma5_prev if np.isfinite(vol_ma5_prev) and vol_ma5_prev > 0 else 1.0
        vol_ratio = round(float(vr), 2)

        # 1. 计算价格斜率 (ATR / 根)
        delta_p = (c - float(df_calc["close"].iloc[-5])) / 4.0 if len(df_calc) >= 5 else 0.0
        slope = round(delta_p / (atr + 1e-9), 2)
        slope_sign = "+" if slope >= 0 else ""
        slope_text = f"{slope_sign}{slope:.2f} ATR/根"

        # 2. 计算方向分 G (-1.0 到 +1.0)
        # v2.2: 将MA20/MA60位置判定从离散阶跃改为ATR标准化的连续平滑函数
        # 消除价格在均线附近窄幅波动时方向分抖动±0.60的问题
        prev_hist_raw = prev_row.get("macd_hist", 0.0)
        prev_hist = float(prev_hist_raw) if pd.notna(prev_hist_raw) else 0.0
        g_score = 0.0
        atr_smooth = max(atr, c * 0.005)  # 防零保护
        # 样本 <60 根时 ma_60 为 NaN；若直接参与 tanh 会将 g_score 污染为 NaN 进而被 min(0.95, nan) 钳位为 +0.95
        if has_ma20 and has_ma60:
            g_score += 0.30 * float(np.tanh((c - ma20) / (0.5 * atr_smooth)))
            g_score += 0.20 * float(np.tanh((ma20 - ma60) / (0.5 * atr_smooth)))
        elif has_ma20:
            g_score += 0.50 * float(np.tanh((c - ma20) / (0.5 * atr_smooth)))
        # MACD 项: hist = 2×(DIF−DEA)，"红柱"与"DIF>DEA"是同一条件，只能计一次。
        # 用红柱/绿柱的方向变化(发散/收敛)区分强弱，正负对称，量程 [-0.35, +0.35]
        if hist > 0:
            g_score += 0.35 if hist >= prev_hist else 0.15   # 红柱发散 / 红柱收敛
        elif hist < 0:
            g_score -= 0.35 if hist <= prev_hist else 0.15   # 绿柱发散 / 绿柱收敛
        if kdj_j < 30: g_score += 0.1 # 超卖酝酿
        elif kdj_j > 90: g_score -= 0.15 # 超买

        if not np.isfinite(g_score):
            g_score = 0.0
        g_score = max(-0.95, min(0.95, g_score))
        g_sign = "+" if g_score >= 0 else ""
        g_text = f"{g_sign}{g_score:.2f}"

        # 3. 反弹条件与回调风险分 (0 - 30，双向钳制)
        rebound_cond = round(min(30.0, max(0.0, (40.0 - kdj_j) * 0.4)), 1)
        pullback_risk = round(min(28.0, max(5.0, (kdj_j - 40.0) * 0.35 + (slope * 5 if slope > 0 else 0))), 1)

        # 4. 状态标签
        if g_score >= 0.3:
            status_tag = "上行延续"
            status_color = IDX_COLOR_GREEN
        elif g_score >= 0.1:
            status_tag = "震荡偏强"
            status_color = IDX_COLOR_CYAN
        elif g_score <= -0.3:
            status_tag = "空头承压"
            status_color = IDX_COLOR_RED
        else:
            status_tag = "震荡结构"
            status_color = IDX_COLOR_GOLD

        # 5. 技术形态描述
        macd_desc = "MACD零轴上·红柱放大" if hist > 0 and dif >= 0 else (
            "MACD零轴下·红柱修复" if hist > 0 and dif < 0 else (
                "MACD零轴下·绿柱发散" if hist <= 0 and dif < 0 else "MACD高位死叉·柱体收缩"
            )
        )
        status_desc = f"{'结构偏多' if c > ma20 else '跌破短均'} · {macd_desc} · 动能分 {g_text}"

        # 6. 本周期专业投研理解
        if period_name == "30分钟":
            understanding = (
                f"30分钟价格结构处于【{status_tag}】，动能分 {g_text}。价格斜率 {slope_text}，"
                f"量比 {vol_ratio:.2f}。30分钟主要用于捕捉日内与超短线的最快入场节拍，"
                f"当前{'处于多头进攻节奏' if g_score > 0.2 else '处于回调整理节奏'}，必须等待60分钟和日线结构共振确认，不宜孤立盲目追高。"
            )
        elif period_name == "60分钟":
            understanding = (
                f"60分钟处于【{status_tag}】，用于确认盘中结构能否延续至收盘。"
                f"当前价格{'站稳MA20之上，支撑较强' if c > ma20 else '处于MA20下方震荡整理'}。"
                f"回调风险评分 {pullback_risk}。60分钟级别企稳是日线形成有效买点的前提，当前{'具备波段反弹动能' if g_score > 0 else '仍需防范波段回落'}。"
            )
        elif period_name == "日线":
            understanding = (
                f"日线处于【{status_tag}】，这是短线与波段交易的核心判断基准。"
                f"当前价格 {c:.2f} 距离日线MA60生命线 {'处于上方支撑区' if c > ma60 else '处于下方承压区'}。"
                f"量比 {vol_ratio:.2f}。日线需重点关注成交量能否有效放大，以及关键支撑位的承接力度。"
            )
        else: # 周线
            understanding = (
                f"周线处于【{status_tag}】，决定大级别中长线战略方向与仓位上限。"
                f"周线大级别方向分 {g_text}，{'均线呈多头排列，主升浪中枢抬升' if c > ma20 and ma20 > ma60 else '处于周线大级别箱体震荡整理阶段'}。"
                f"在周线未出现大级别破位前，小周期的回踩均属良性技术调整。"
            )

        return {
            "period_name": period_name,
            "status_tag": status_tag,
            "status_color": status_color,
            "rebound_cond": rebound_cond,
            "pullback_risk": pullback_risk,
            "direction_score": g_text,
            "slope_text": slope_text,
            "volume_ratio": f"{vol_ratio:.2f}",
            "last_time": str(last_row["date"]),
            "status_desc": status_desc,
            "understanding": understanding
        }

    @staticmethod
    def _direction_label(score: float) -> str:
        if score >= 0.2: return "偏多"
        if score >= 0.1: return "弱偏多"
        if score <= -0.2: return "偏空"
        if score <= -0.1: return "弱偏空"
        return "中性"

    @staticmethod
    def _monthly_trend(df_weekly: pd.DataFrame) -> Dict[str, Any]:
        """
        月线级别方向: 由周K重采样为月K (新浪接口无月线周期)。
        用 收盘 vs 月MA6 / 月MA6 vs 月MA12 / 近3月涨跌幅 给出 [-1, 1] 方向分与标签。
        """
        empty = {"label": "数据不足", "score": 0.0, "detail": "月线样本不足", "bars": 0}
        if df_weekly is None or df_weekly.empty or len(df_weekly) < 30:
            return empty
        try:
            tmp = df_weekly.copy()
            tmp["dt"] = pd.to_datetime(tmp["date"].astype(str).str.split(" ").str[0], errors="coerce")
            tmp = tmp.dropna(subset=["dt"]).set_index("dt")
            monthly = tmp.resample("MS").agg({"open": "first", "high": "max", "low": "min",
                                              "close": "last", "volume": "sum"}).dropna()
        except Exception:
            return empty
        if len(monthly) < 8:
            return empty
        closes = monthly["close"]
        c = float(closes.iloc[-1])
        ma6 = float(closes.rolling(6).mean().iloc[-1])
        # v2.6: 月线样本不足12个月时 ma12 为 NaN, 不再用 expanding 均值冒充月MA12 (§14 审查原则)
        has_ma12 = len(monthly) >= 12
        ma12 = float(closes.rolling(12).mean().iloc[-1]) if has_ma12 else float("nan")
        chg3 = (c - float(closes.iloc[-4])) / float(closes.iloc[-4]) * 100 if len(monthly) >= 4 else 0.0

        score = 0.0
        score += 0.4 if c > ma6 else -0.4
        if has_ma12:
            score += 0.3 if ma6 > ma12 else -0.3
        score += max(-0.3, min(0.3, chg3 / 20.0))   # 近3月涨幅 ±6% 对应 ±0.3 满分
        score = round(max(-1.0, min(1.0, score)), 2)
        label = IndexEngine._direction_label(score)
        detail = (f"月线收盘 {c:.2f} {'站上' if c > ma6 else '跌破'}月MA6 {ma6:.2f}，"
                  + (f"月MA6 {'>' if ma6 > ma12 else '<='} 月MA12 {ma12:.2f}，" if has_ma12 else "月线样本不足12月未评估月MA12，")
                  + f"近3月 {chg3:+.2f}%")
        return {"label": label, "score": score, "detail": detail, "bars": int(len(monthly))}

    @staticmethod
    def _format_kline_chart_data(df: pd.DataFrame, count: int = 90) -> List[Dict[str, Any]]:
        """将K线DataFrame及其指标转换为前端ECharts图表格式（含 BBI 与 7 类副图指标）"""
        if df.empty:
            return []
        chart_df = df.iloc[-count:].copy()

        def _num(val: Any, ndigits: int = 2) -> Optional[float]:
            if pd.notna(val):
                try:
                    return round(float(val), ndigits)
                except (TypeError, ValueError):
                    return None
            return None

        kline_data = []
        for _, r in chart_df.iterrows():
            kline_data.append({
                "date": str(r["date"]),
                "open": round(float(r["open"]), 2),
                "close": round(float(r["close"]), 2),
                "low": round(float(r["low"]), 2),
                "high": round(float(r["high"]), 2),
                "volume": round(float(r["volume"]), 0),
                "ma5": _num(r.get("ma_5"), 2),
                "ma20": _num(r.get("ma_20"), 2),
                "ma60": _num(r.get("ma_60"), 2),
                "bbi": _num(r.get("bbi"), 2),
                "boll_upper": _num(r.get("boll_upper"), 2),
                "boll_lower": _num(r.get("boll_lower"), 2),
                "macd_dif": _num(r.get("macd_dif"), 3) or 0,
                "macd_dea": _num(r.get("macd_dea"), 3) or 0,
                "macd_hist": _num(r.get("macd_hist"), 3) or 0,
                "kdj_k": _num(r.get("kdj_k"), 2),
                "kdj_d": _num(r.get("kdj_d"), 2),
                "kdj_j": _num(r.get("kdj_j"), 2),
                "skdj_k": _num(r.get("skdj_k"), 2),
                "skdj_d": _num(r.get("skdj_d"), 2),
                "dmi_pdi": _num(r.get("dmi_pdi"), 2),
                "dmi_mdi": _num(r.get("dmi_mdi"), 2),
                "dmi_adx": _num(r.get("dmi_adx"), 2),
                "dmi_adxr": _num(r.get("dmi_adxr"), 2),
                "mfi": _num(r.get("mfi"), 2),
                "obv": _num(r.get("obv"), 0),
            })
        return kline_data

    def analyze_index_macro(
        self,
        symbol: str = "sh000001",
        scale: str = "240",
        asof_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        大盘研判总入口 (v2.7 stale-while-revalidate):
        - 结果 TTL 内直接返回; 过期先立即返回旧结果, 后台线程刷新 (切 tab 不阻塞);
        - 原始K线另有分级 TTL 缓存, 指标计算永远在缓存之上实时进行 (数据抓取与计算分离)。
        - asof_date (YYYY-MM-DD) 非空时进行历史交易日点时间回放，单独按键缓存，不污染实时缓存。
        """
        symbol = symbol.strip().lower()
        if symbol not in self.META_MAP:
            symbol = self.DEFAULT_SYMBOL
        scale = str(scale)
        asof = str(asof_date).strip()[:10] if asof_date else None

        if asof:
            cache_key = f"{symbol}:{scale}:asof:{asof}"
            cached = self._macro_cache.get(cache_key)
            if cached and (time.time() - cached[0]) < 3600:
                return cached[1]
            res = self._analyze_sync(symbol, scale, asof_date=asof)
            if res:
                self._macro_cache[cache_key] = (time.time(), res)
            return res

        cache_ttl = self.KLINE_TTL.get(scale, 60)
        cache_key = f"{symbol}:{scale}"

        cached = self._macro_cache.get(cache_key)
        if cached:
            if cached[0] > 0.0 and (time.time() - cached[0]) < cache_ttl:
                return cached[1]
            # 过期: 立即回旧值, 同时后台单飞刷新 (切 tab 毫秒级零阻塞)
            self._refresh_async(cache_key, symbol, scale)
            return cached[1]

        disk_snap = self._disk_snapshots.get(cache_key)
        if disk_snap is not None:
            self._refresh_async(cache_key, symbol, scale)
            return disk_snap

        # 首次无缓存时走 Single-Flight 合并，避免多请求并发重复拉取同一指数
        wait_ev: Optional[threading.Event] = None
        my_ev: Optional[threading.Event] = None
        with self._inflight_lock:
            existing = self._inflight_events.get(cache_key)
            if existing is not None:
                wait_ev = existing
            else:
                my_ev = threading.Event()
                self._inflight_events[cache_key] = my_ev

        if wait_ev is not None:
            wait_ev.wait(timeout=15.0)
            after = self._macro_cache.get(cache_key)
            if after:
                return after[1]

        try:
            res = self._analyze_sync(symbol, scale)
            if res:
                self._macro_cache[cache_key] = (time.time(), res)
                self._save_macro_snapshot(symbol, scale, res)
                realtime_hub.publish(f"{self.CHANNEL_PREFIX}:{symbol}", updated_at=res.get("update_time"))
            return res
        finally:
            if my_ev is not None:
                with self._inflight_lock:
                    if self._inflight_events.get(cache_key) is my_ev:
                        self._inflight_events.pop(cache_key, None)
                my_ev.set()

    def _refresh_async(self, cache_key: str, symbol: str, scale: str) -> None:
        """后台刷新过期缓存 (同键去重, 静默失败不影响已有结果, 完成后通过 SSE 广播)"""
        with self._recompute_lock:
            if cache_key in self._recomputing:
                return
            self._recomputing.add(cache_key)

        def _run():
            try:
                with request_priority("background"):
                    res = self._analyze_sync(symbol, scale)
                if res:
                    self._macro_cache[cache_key] = (time.time(), res)
                    self._save_macro_snapshot(symbol, scale, res)
                    realtime_hub.publish(f"{self.CHANNEL_PREFIX}:{symbol}", updated_at=res.get("update_time"))
            except Exception as e:
                logger.warning(f"Index macro async refresh failed {cache_key}: {e}")
            finally:
                with self._recompute_lock:
                    self._recomputing.discard(cache_key)

        threading.Thread(target=_run, name=f"macro-refresh-{cache_key}", daemon=True).start()

    def _analyze_sync(self, symbol: str, scale: str, asof_date: Optional[str] = None) -> Dict[str, Any]:
        """同步计算大盘研判 (无缓存逻辑): 并发拉取四大周期K线 + 指标/聚类/结论；asof_date 非空时严格截至该日收盘。"""
        meta = self.META_MAP[symbol]
        asof = str(asof_date).strip()[:10] if asof_date else None
        prio = get_request_priority()

        # 1. 并发获取四大周期K线 (v2.6: 60分100→130根、周K120→260根, 保证MA120/MA250为真实窗口而非expanding伪值)
        counts = dict(self.PERIOD_COUNTS)
        if asof:
            counts["30"] = max(counts.get("30", 120), 320)
            counts["60"] = max(counts.get("60", 130), 260)
            counts["240"] = max(counts.get("240", 250), 400)
            counts["1200"] = max(counts.get("1200", 260), 300)

        def _load_scale(sc: str) -> pd.DataFrame:
            with request_priority(prio):
                if asof:
                    return self.fetch_index_kline(symbol, scale=sc, count=counts[sc], include_realtime=False, asof_date=asof)
                return self.fetch_index_kline(symbol, scale=sc, count=counts[sc])

        with ThreadPoolExecutor(max_workers=4) as ex:
            f30 = ex.submit(_load_scale, "30")
            f60 = ex.submit(_load_scale, "60")
            f240 = ex.submit(_load_scale, "240")
            f1200 = ex.submit(_load_scale, "1200")
            df_30m = f30.result()
            df_60m = f60.result()
            df_daily = f240.result()
            df_weekly = f1200.result()

        if df_daily.empty:
            return {}

        if asof:
            current_price = float(df_daily["close"].iloc[-1])
            change_pct = round(float(df_daily["change_pct"].iloc[-1]), 2)
        else:
            rt = self.fetch_index_realtime(symbol)
            if rt and rt["close"] > 0:
                current_price = float(rt["close"])
                change_pct = float(rt["change_pct"])
            else:
                current_price = float(df_daily["close"].iloc[-1])
                change_pct = round(float(df_daily["change_pct"].iloc[-1]), 2)

        # 2. 计算各周期全套指标与支撑/压力价格带 (v2.3: 引入 60分钟分时波段共振)
        ind_daily = IndicatorEngine.calculate_all_indicators(df_daily)
        ind_weekly = IndicatorEngine.calculate_all_indicators(df_weekly) if not df_weekly.empty else None
        ind_60m = IndicatorEngine.calculate_all_indicators(df_60m) if not df_60m.empty else None
        ind_30m = IndicatorEngine.calculate_all_indicators(df_30m) if not df_30m.empty else None

        clustered_levels = ClusterEngine.cluster_support_resistance(
            current_price=current_price,
            indicators_daily=ind_daily,
            indicators_weekly=ind_weekly,
            tolerance_pct=0.012,
            indicators_60m=ind_60m
        )

        # 3. 分析四大周期结构
        period_30m = self.analyze_single_period(df_30m, "30分钟")
        period_60m = self.analyze_single_period(df_60m, "60分钟")
        period_daily = self.analyze_single_period(df_daily, "日线")
        period_weekly = self.analyze_single_period(df_weekly, "周线")

        # 4. 综合研判大盘操作许可与核心结论
        g_daily = float(period_daily["direction_score"])
        g_weekly = float(period_weekly["direction_score"])
        g_60m = float(period_60m["direction_score"])

        supports = clustered_levels.get("supports", [])
        resistances = clustered_levels.get("resistances", [])

        s1_price = supports[0]["center_price"] if len(supports) > 0 else round(current_price * 0.985, 2)
        s2_price = supports[1]["center_price"] if len(supports) > 1 else round(s1_price * 0.98, 2)
        r1_price = resistances[0]["center_price"] if len(resistances) > 0 else round(current_price * 1.025, 2)
        r2_price = resistances[1]["center_price"] if len(resistances) > 1 else round(r1_price * 1.02, 2)

        # 核心操作许可判定
        # 分支顺序: 先判共振(多/空)，再显式判"周日线方向冲突"，最后才允许 60 分钟参与"震荡蓄势"判定，
        # 避免周线弱多 + 日线明显走空 + 60分微正 被误判为可加仓的震荡蓄势
        weekly_daily_conflict = (g_weekly * g_daily < 0) and min(abs(g_weekly), abs(g_daily)) >= 0.1
        if g_weekly >= 0.2 and g_daily >= 0.2:
            op_license = "多头顺势，逢低做多"
            op_license_desc = "周线与日线多周期共振向上，大方向确立，持股待涨或在小级别回踩强支撑时积极低吸。"
            op_color = IDX_COLOR_GREEN
            suggested_pos = "70% ~ 85% (重仓顺势)"
        elif g_weekly < 0 and g_daily < 0:
            op_license = "空头承压，防守观望"
            op_license_desc = "大级别处于空头压制状态，未见明确止跌信号，分时反弹仅视作技术修复，严格控制仓位。"
            op_color = IDX_COLOR_RED
            suggested_pos = "10% ~ 30% (轻仓防守)"
        elif weekly_daily_conflict:
            op_license = "大方向不明，先观望"
            op_license_desc = (f"周线方向分 {g_weekly:+.2f} 与日线方向分 {g_daily:+.2f} 方向相反，多周期信号冲突；"
                               "短周期信号不能代替大方向，建议观望等待周线与日线重新共振。")
            op_color = IDX_COLOR_GOLD
            suggested_pos = "30% ~ 50% (中性防御)"
        elif g_weekly >= 0.1 and g_daily >= 0 and g_60m > 0:
            op_license = "震荡蓄势，区间波段"
            op_license_desc = "大级别方向维持震荡偏强，日线未走空且分时线探底企稳，可在关键支撑位附近分批逢低布局。"
            op_color = IDX_COLOR_CYAN
            suggested_pos = "50% ~ 65% (适度波段)"
        else:
            op_license = "大方向不明，先观望"
            op_license_desc = "完整周线当前方向不明确；短周期信号不能代替大方向，当前建议耐心观望等待大级别确认。"
            op_color = IDX_COLOR_GOLD
            suggested_pos = "30% ~ 50% (中性防御)"

        # 结构化核心结论段落 (v2.3: 联动多级支撑/压力)
        s1_star = supports[0].get("stars", 3) if len(supports) > 0 else 3
        r1_star = resistances[0].get("stars", 3) if len(resistances) > 0 else 3
        conclusion = {
            "op_license": op_license,
            "op_license_desc": op_license_desc,
            "op_color": op_color,
            "suggested_pos": suggested_pos,
            "macro_direction": {
                "title": "中期大级别方向 (周线/月线)",
                "content": f"最近完整周线方向分 {period_weekly['direction_score']}，大级别处于【{period_weekly['status_tag']}】。{'大级别均线多头排列，中长期中枢抬升' if g_weekly > 0 else '大级别面临均线压制，需防范中期震荡'}。"
            },
            "short_term_timing": {
                "title": "当前时点 (日线与30/60分钟)",
                "content": f"30分钟 ({period_30m['direction_score']}) 与 60分钟 ({period_60m['direction_score']}) 当前处于【{period_60m['status_tag']}】。"
                           f"{'短周期动量偏强，但仍需日线级别放量确认升级；' if g_60m > 0 else '短周期动量偏弱，目前没有明显转强信号；'}"
                           f"日线核心第1支撑 S1 位于 {s1_price:.2f} 点 ({s1_star}星)，次级防守底线 S2 位于 {s2_price:.2f} 点。"
            },
            "compare_prev": {
                "title": "相较上一收盘对比",
                "content": f"{f'{asof} 收盘' if asof else '今日收盘'} {current_price:.2f} 点 ({'+' if change_pct >= 0 else ''}{change_pct}%)。"
                           f"日线方向分变化为 {period_daily['direction_score']}，斜率 {period_daily['slope_text']}，短线动能{'有所改善' if change_pct >= 0 else '出现回踩'}。"
            },
            "next_step": {
                "title": "下一步观察与操作等待",
                "content": f"1. 向上观察能否有效放量突破第一阻力带 R1 {r1_price:.2f} 点 ({r1_star}星)，次级压力 R2 位于 {r2_price:.2f} 点；"
                           f"2. 向下紧盯关键支撑带 S1 {s1_price:.2f} 点与极限防守底线 S2 {s2_price:.2f} 点的承接强度，若跌破需下调仓位防守；"
                           f"3. 保持'大周期定仓位、小周期找节拍'的纪律，不盲目追涨杀跌。"
            }
        }

        if asof:
            for pname, df_p, p_dict in (
                ("30分钟", df_30m, period_30m),
                ("60分钟", df_60m, period_60m),
            ):
                if df_p.empty or len(df_p) < 15:
                    p_dict["status_tag"] = "历史分时超窗"
                    p_dict["status_desc"] = f"{pname}超出约30日分时回溯窗口，日线与周线完整有效"

        # 5. 格式化四大周期图表数据
        all_kline_data = {
            "240": self._format_kline_chart_data(ind_daily.get("df", df_daily), 90),
            "1200": self._format_kline_chart_data(ind_weekly.get("df", df_weekly), 80) if ind_weekly else [],
            "60": self._format_kline_chart_data(ind_60m.get("df", df_60m), 90) if ind_60m else [],
            "30": self._format_kline_chart_data(ind_30m.get("df", df_30m), 90) if ind_30m else []
        }

        selected_kline_data = all_kline_data.get(scale, all_kline_data["240"])
        if not selected_kline_data:
            selected_kline_data = all_kline_data["240"]

        # 5b. 各周期艾略特波浪结构与 ABC 点位测算 (纯基于对应图表 K 线窗口，供前端按需开关展示)
        all_wave_data = {
            k: WaveEngine.analyze_waves(rows, price_decimals=2, scale_hint=k)
            for k, rows in all_kline_data.items()
        }
        selected_wave_data = all_wave_data.get(scale) or all_wave_data["240"]

        # 6. 多周期方向摘要 (供前端 MRDI 决策矩阵直接使用，避免前端按错误结构解析 periods 数组)
        df_daily_ind = ind_daily.get("df", df_daily)
        g_30m = float(period_30m["direction_score"])
        timeframes = {
            "monthly": self._monthly_trend(df_weekly),
            "weekly": {"label": self._direction_label(g_weekly), "score": g_weekly,
                       "status_tag": period_weekly["status_tag"], "detail": period_weekly["status_desc"]},
            "daily": {"label": self._direction_label(g_daily), "score": g_daily,
                      "status_tag": period_daily["status_tag"], "detail": period_daily["status_desc"]},
            "60m": {"label": self._direction_label(g_60m), "score": g_60m,
                    "status_tag": period_60m["status_tag"], "detail": period_60m["status_desc"]},
            "30m": {"label": self._direction_label(g_30m), "score": g_30m,
                    "status_tag": period_30m["status_tag"], "detail": period_30m["status_desc"]},
        }

        actual_asof = str(df_daily["date"].iloc[-1])[:10]
        res = {
            # 完整日K (约250根)，供 MRDI 等需要长窗口的指标/分位数计算使用；kline_data 仅为图表截断的90根
            "daily_kline_full": self._format_kline_chart_data(df_daily_ind, len(df_daily_ind)),
            "timeframes": timeframes,
            "symbol": symbol,
            "name": meta["name"],
            "desc": meta["desc"],
            "current_price": current_price,
            "change_pct": change_pct,
            "update_time": f"{actual_asof} 收盘回放" if asof else now_cn().strftime("%Y-%m-%d %H:%M:%S"),
            "asof_date": actual_asof,
            "is_replay": bool(asof),
            "conclusion": conclusion,
            "periods": [period_30m, period_60m, period_daily, period_weekly],
            "clustered_levels": clustered_levels,
            "kline_data": selected_kline_data,
            "all_kline_data": all_kline_data,
            "wave_data": selected_wave_data,
            "all_wave_data": all_wave_data,
            "scale": scale
        }
        return res

    def warm_all(self) -> None:
        """启动预热: 优先拉取默认首屏指数日K与实时快照，再顺序补齐其余周期与指数"""
        counts = self.PERIOD_COUNTS
        default_sym = self.DEFAULT_SYMBOL
        ordered_syms = [default_sym] + [s for s in self.META_MAP if s != default_sym] if default_sym in self.META_MAP else list(self.META_MAP)
        default_scale = "240" if "240" in counts else ("day" if "day" in counts else next(iter(counts)))
        ordered_scales = [default_scale] + [sc for sc in counts if sc != default_scale]

        for idx, sym in enumerate(ordered_syms):
            # 默认首屏指数优先拉实时快照与日K，最快解除首屏等待
            try:
                self.fetch_index_realtime(sym)
            except Exception as e:
                logger.warning(f"Index warm realtime failed {sym}: {e}")
            for scale in ordered_scales:
                count = counts[scale]
                try:
                    self.fetch_index_kline(sym, scale=scale, count=count)
                except Exception as e:
                    logger.warning(f"Index warm kline failed {sym}:{scale}: {e}")
            if idx == 0:
                try:
                    self.analyze_index_macro(sym, scale=default_scale)
                except Exception as e:
                    logger.warning(f"Index warm default analysis failed {sym}:{default_scale}: {e}")
        # 用实际类名, 便于在日志中区分 A股(IndexEngine) 与美股(USIndexEngine) 两路预热
        logger.info(f"{type(self).__name__} warm_all finished")
