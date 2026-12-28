import json
import logging
import os
import re
import threading
import time
import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Any
from datetime import datetime
from core.atomic_io import atomic_write_json
from core.cn_calendar import is_cn_trading_day, latest_completed_cn_trade_date, now_cn
from core.http_client import CircuitOpenError, ThreadLocalHttpClient, _normalize_timeout, get_request_priority, request_priority, throttled_request
from core.market_rules import get_limit_pct, normalize_a_share_code
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

CACHE_DIR = os.path.join(os.path.dirname(__file__), "cache")
os.makedirs(CACHE_DIR, exist_ok=True)
STOCK_NAMES_CACHE_PATH = os.path.join(CACHE_DIR, "stock_names.json")
_PLACEHOLDER_NAME_RE = re.compile(r"^(?:标的\s*)?\d{6}$|^(?:未知|暂无|加载中.*|--|—)$")


def is_placeholder_stock_name(name: Any, code: str = "") -> bool:
    """判断股票名称是否为空或占位符（如 '标的600584'、纯6位代码）。"""
    s = str(name or "").strip()
    if not s:
        return True
    norm_code = normalize_a_share_code(code) if code else ""
    if norm_code and s in (norm_code, f"标的{norm_code}", f"标的 {norm_code}"):
        return True
    return bool(_PLACEHOLDER_NAME_RE.match(s))

# 权威全A股核心股票字典（代码 -> (中文名称, 所属行业)），用于元数据补全与行情源整体失效时的回退
STOCK_META_MAP = {
    "600519": ("贵州茅台", "白酒消费"),
    "300750": ("宁德时代", "新能源/动力电池"),
    "300308": ("中际旭创", "CPO/光模块"),
    "002594": ("比亚迪", "新能源汽车"),
    "300033": ("同花顺", "金融科技"),
    "601127": ("赛力斯", "智能汽车"),
    "002475": ("立讯精密", "消费电子"),
    "600900": ("长江电力", "高股息公用"),
    "601318": ("中国平安", "多元金融"),
    "000858": ("五粮液", "白酒消费"),
    "300059": ("东方财富", "券商/金融科技"),
    "002230": ("科大讯飞", "人工智能/大模型"),
    "601899": ("紫金矿业", "有色金属"),
    "600036": ("招商银行", "银行"),
    "603259": ("药明康德", "创新药/CXO"),
    "002415": ("海康威视", "安防/AI"),
    "300274": ("阳光电源", "光伏储能"),
    "002460": ("赣锋锂业", "锂电池资源"),
    "600418": ("江淮汽车", "智能驾驶"),
    "300418": ("昆仑万维", "AI应用/游戏"),
    "601138": ("工业富联", "算力服务器"),
    "600111": ("北方稀土", "稀土资源"),
    "000333": ("美的集团", "家用电器"),
    "600030": ("中信证券", "券商"),
    "002241": ("歌尔股份", "消费电子/VR"),
    "603993": ("洛阳钼业", "能源金属"),
    "300124": ("汇川技术", "工控自动化"),
    "601988": ("中国银行", "国有大行"),
    "600050": ("中国联通", "通信运营商"),
    "000001": ("平安银行", "股份制银行"),
    "601857": ("中国石油", "石油石化"),
    "601288": ("农业银行", "国有大行"),
    "600028": ("中国石化", "石油石化"),
    "000002": ("万科A", "房地产开发"),
    "600276": ("恒瑞医药", "创新药"),
    "601012": ("隆基绿能", "光伏设备"),
    "300760": ("迈瑞医疗", "医疗器械"),
    "601668": ("中国建筑", "基建工程"),
    "601398": ("工商银行", "国有大行"),
    "600019": ("宝钢股份", "钢铁制造")
}


class DataFetcher:
    """
    免Token高效A股数据获取引擎
    - K线主通道: 腾讯前复权K线(qfq, 成交量单位手) + 新浪K线(不复权, 成交量单位股)回退
    - 实时快照: 腾讯完整行情(成交量单位手, 流通市值单位亿元)
    - 股票列表: 新浪 Market_Center 全A股按成交额降序 + 内置字典回退
    """
    # 腾讯/新浪各字段单位换算常量
    TENCENT_VOL_HAND_TO_SHARE = 100.0        # 手 -> 股
    TENCENT_AMOUNT_WAN_TO_YUAN = 10000.0     # 万元 -> 元
    TENCENT_FLOATCAP_YI_TO_YUAN = 1e8        # 亿元 -> 元
    DEFAULT_FLOAT_SHARES_FALLBACK = 500_000_000.0
    FLOAT_SHARES_CACHE_TTL = 86400  # 流通股本缓存 24h (解禁/增发会改变流通盘)
    INDICES_SNAPSHOT_TTL = 15       # 大盘指数条快照缓存 15s (前端 30s 轮询, 秒回且不打爆数据源)

    def __init__(self):
        default_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://finance.sina.com.cn"
        }
        self._http = ThreadLocalHttpClient(
            pool_size=12,
            default_timeout=6.0,
            default_headers=default_headers,
        )
        self._cache_lock = threading.RLock()
        self._stock_list_cache = None
        self._stock_list_cache_time = 0
        self._float_shares_cache: Dict[str, tuple] = {}  # 流通股本缓存 (code -> (ts, 股), TTL 24h)
        self._indices_cache: Optional[List[Dict[str, Any]]] = None
        self._indices_cache_time = 0.0
        self._indices_refreshing = False
        self._stock_list_refreshing = False
        self._name_cache_lock = threading.RLock()
        self._stock_name_cache: Dict[str, str] = {}
        self._stock_name_miss_ts: Dict[str, float] = {}
        self._name_cache_dirty = False
        self._name_cache_last_save = 0.0
        self._load_stock_name_cache()

    @property
    def session(self) -> requests.Session:
        """向后兼容旧调用方与单测对 fetcher.session 的访问。"""
        return self._http.get_session()

    def _http_get(self, url: str, timeout: int = 6, retries: int = 1):
        """线程局部连接池 + 限流熔断 HTTP GET（断连/超时自动重建 Session 重试，上报 429/5xx 至熔断器）"""
        eff_timeout = _normalize_timeout(timeout)
        attempts = max(1, int(retries) + 1)
        last_exc: Optional[Exception] = None
        for i in range(attempts):
            sess = self._http.get_session()
            try:
                with throttled_request(url) as probe:
                    if i > 0:
                        resp = sess.get(url, timeout=eff_timeout, headers={"Connection": "close"})
                    else:
                        resp = sess.get(url, timeout=eff_timeout)
                    sc = getattr(resp, "status_code", None)
                    if isinstance(sc, int):
                        if sc == 429 or sc >= 500:
                            probe.mark_error(f"HTTP {sc}")
                            resp.raise_for_status()
                        elif sc >= 400:
                            probe.mark_client_error(f"HTTP {sc}")
                    return resp
            except requests.RequestException as exc:
                last_exc = exc
                self._http.reset_session()
                if i < attempts - 1:
                    time.sleep(0.2 * (i + 1))
                else:
                    raise
        if last_exc is not None:
            raise last_exc
        raise requests.RequestException("HTTP request failed")

    @staticmethod
    def _limit_pct_for_code(code: str, name: str = "") -> float:
        return get_limit_pct(code, name)

    # ------------------------------------------------------------
    # 基础元数据（权威字典 -> 运行时学习缓存 -> 活跃列表 -> 本地 PIT -> 腾讯简版快照）
    # ------------------------------------------------------------
    def _load_stock_name_cache(self) -> None:
        if not os.path.exists(STOCK_NAMES_CACHE_PATH):
            return
        try:
            with open(STOCK_NAMES_CACHE_PATH, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                cleaned: Dict[str, str] = {}
                for k, v in raw.items():
                    nc = normalize_a_share_code(k)
                    nv = str(v or "").strip()
                    if re.fullmatch(r"\d{6}", nc) and not is_placeholder_stock_name(nv, nc):
                        cleaned[nc] = nv
                with self._name_cache_lock:
                    self._stock_name_cache.update(cleaned)
        except Exception as e:
            logger.debug("Load stock_names cache skipped: %s", e)

    def _flush_stock_name_cache(self, force: bool = False) -> None:
        now = time.time()
        with self._name_cache_lock:
            if not self._name_cache_dirty:
                return
            if not force and (now - self._name_cache_last_save) < 10.0:
                return
            snapshot = dict(self._stock_name_cache)
            self._name_cache_dirty = False
            self._name_cache_last_save = now
        try:
            atomic_write_json(STOCK_NAMES_CACHE_PATH, snapshot)
        except Exception as e:
            logger.debug("Flush stock_names cache failed: %s", e)

    def remember_stock_name(self, code: str, name: Any, flush: bool = False) -> str:
        """学习并持久化真实股票中文名称（严格拒收空串/纯代码/'标的xxxxxx' 占位符）。"""
        norm = normalize_a_share_code(code)
        nv = str(name or "").strip()
        if not re.fullmatch(r"\d{6}", norm) or is_placeholder_stock_name(nv, norm):
            return ""
        changed = False
        with self._name_cache_lock:
            if self._stock_name_cache.get(norm) != nv:
                self._stock_name_cache[norm] = nv
                self._name_cache_dirty = True
                changed = True
            self._stock_name_miss_ts.pop(norm, None)
        if changed:
            self._flush_stock_name_cache(force=flush)
        return nv

    def _lookup_stock_name_from_pit(self, norm: str) -> str:
        """从本地 PITStore SQLite 读取股票中文名（<2ms，零网络开销）。"""
        try:
            from core.pit_store import get_default_pit_store
            ps = get_default_pit_store()
            if not ps.exists():
                return ""
            conn = ps._connect()
            try:
                row = conn.execute(
                    "SELECT name FROM security_master WHERE code = ? AND name != '' LIMIT 1",
                    (norm,),
                ).fetchone()
                if row and not is_placeholder_stock_name(row[0], norm):
                    return str(row[0]).strip()
                row = conn.execute(
                    "SELECT name FROM daily_universe_pit WHERE code = ? AND name != '' ORDER BY trade_date DESC LIMIT 1",
                    (norm,),
                ).fetchone()
                if row and not is_placeholder_stock_name(row[0], norm):
                    return str(row[0]).strip()
            finally:
                conn.close()
        except Exception as e:
            logger.debug("PIT stock name lookup skipped %s: %s", norm, e)
        return ""

    def _fetch_stock_name_remote(self, norm: str) -> str:
        """通过腾讯极简行情接口（~50ms）反查任意 A 股官方中文简称。"""
        with self._name_cache_lock:
            last_miss = self._stock_name_miss_ts.get(norm, 0.0)
            if last_miss and (time.time() - last_miss) < 300.0:
                return ""
        try:
            sym = self._get_symbol_prefix(norm)
            resp = self._http_get(f"https://qt.gtimg.cn/q=s_{sym}", timeout=3, retries=0)
            resp.encoding = "gbk"
            parts = resp.text.strip().split("~")
            if len(parts) > 2:
                live_name = str(parts[1] or "").strip()
                if not is_placeholder_stock_name(live_name, norm):
                    return self.remember_stock_name(norm, live_name)
        except Exception as e:
            logger.debug("Remote stock name lookup failed %s: %s", norm, e)
        with self._name_cache_lock:
            self._stock_name_miss_ts[norm] = time.time()
        return ""

    def get_stock_name(self, code: str, fallback: Optional[str] = None, allow_remote: bool = False) -> str:
        """获取股票标准中文名称：静态权威字典 -> 有效回退名 -> 持久化缓存 -> 活跃列表 -> PIT库 -> 可选腾讯简版反查"""
        norm = normalize_a_share_code(code)
        if not norm:
            return str(fallback or "").strip()
        if norm in STOCK_META_MAP:
            return STOCK_META_MAP[norm][0]
        if fallback and not is_placeholder_stock_name(fallback, norm):
            return self.remember_stock_name(norm, fallback)
        with self._name_cache_lock:
            cached = self._stock_name_cache.get(norm)
        if cached and not is_placeholder_stock_name(cached, norm):
            return cached
        with self._cache_lock:
            sl = self._stock_list_cache
        if sl:
            for item in sl:
                if normalize_a_share_code(item.get("code", "")) == norm:
                    nm = item.get("name", "")
                    if not is_placeholder_stock_name(nm, norm):
                        return self.remember_stock_name(norm, nm)
        if re.fullmatch(r"\d{6}", norm):
            pit_nm = self._lookup_stock_name_from_pit(norm)
            if pit_nm:
                return self.remember_stock_name(norm, pit_nm)
            if allow_remote:
                remote_nm = self._fetch_stock_name_remote(norm)
                if remote_nm:
                    return remote_nm
        return f"标的{norm}"

    def resolve_stock_name(self, code: str, fallback: Optional[str] = None) -> str:
        """允许轻量远程反查的权威名称解析快捷方法。"""
        return self.get_stock_name(code, fallback=fallback, allow_remote=True)

    def get_stock_industry(self, code: str) -> str:
        """获取股票所属行业"""
        norm = normalize_a_share_code(code)
        if norm in STOCK_META_MAP:
            return STOCK_META_MAP[norm][1]
        return "主板"

    def _get_symbol_prefix(self, code: str) -> str:
        """获取证券代码格式 (sh/sz/bj)。校验 6 位数字防参数注入，北交所(92/4/8开头)先于沪市9xx判断"""
        norm = normalize_a_share_code(code)
        if not re.fullmatch(r"\d{6}", norm):
            raise ValueError(f"Invalid A-share stock code: {code!r}")
        if norm.startswith(('92', '4', '8')):
            return f"bj{norm}"
        if norm.startswith(('60', '68', '90', '11', '51')):
            return f"sh{norm}"
        return f"sz{norm}"

    # ------------------------------------------------------------
    # 股票列表
    # ------------------------------------------------------------
    def get_stock_list(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        """获取股票池最新行情列表（全A股按成交额降序前240只；SWR 非阻塞刷新 + 内置字典回退）"""
        now = time.time()
        stale_list = None
        need_bg = False
        with self._cache_lock:
            if not force_refresh and self._stock_list_cache:
                if (now - self._stock_list_cache_time) < 600:
                    return self._stock_list_cache
                stale_list = self._stock_list_cache
                if not self._stock_list_refreshing:
                    self._stock_list_refreshing = True
                    need_bg = True

        if stale_list is not None:
            if need_bg:
                def _bg_stock_list() -> None:
                    try:
                        with request_priority("background"):
                            self._refresh_stock_list_sync()
                    finally:
                        with self._cache_lock:
                            self._stock_list_refreshing = False
                threading.Thread(target=_bg_stock_list, daemon=True, name="stock-list-swr").start()
            return stale_list

        return self._refresh_stock_list_sync()

    def _refresh_stock_list_sync(self) -> List[Dict[str, Any]]:
        now = time.time()
        stocks = self._fetch_full_a_list()
        if not stocks:
            stocks = self._fetch_core_list_with_quotes()

        # 全为 is_demo 占位行情时不写入 600s 长期缓存，避免行情恢复后长时间卡在假数据
        has_real = any(not s.get("is_demo") for s in stocks)
        if has_real:
            with self._cache_lock:
                self._stock_list_cache = stocks
                self._stock_list_cache_time = now
        return stocks

    def _fetch_full_a_list(self) -> List[Dict[str, Any]]:
        """新浪 Market_Center: 全A股(hs_a)按成交额降序分页抓取，取前240只活跃标的"""
        stocks: List[Dict[str, Any]] = []
        try:
            for page in range(1, 4):
                url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                       f"Market_Center.getHQNodeData?page={page}&num=80&sort=amount&asc=0&node=hs_a")
                resp = self._http_get(url, timeout=6)
                data = resp.json()
                if not isinstance(data, list):
                    break
                for item in data:
                    try:
                        code = str(item.get("code", "")).strip()
                        price = float(item.get("trade") or 0)
                        if not code or price <= 0:
                            continue
                        nm = str(item.get("name", "") or "").strip()
                        if nm and not is_placeholder_stock_name(nm, code):
                            self.remember_stock_name(code, nm)
                        stocks.append({
                            "code": code,
                            "name": nm,
                            "price": price,
                            "change_pct": float(item.get("changepercent") or 0),
                            "volume": float(item.get("volume") or 0),          # 股
                            "amount": float(item.get("amount") or 0),          # 元
                            "turnover": float(item.get("turnoverratio") or 0),  # %
                            "industry": self.get_stock_industry(code)
                        })
                    except (ValueError, TypeError):
                        continue
        except Exception as e:
            logger.warning(f"Fetch full A-share list error: {e}")
            return []
        self._flush_stock_name_cache()
        return stocks

    def _fetch_core_list_with_quotes(self) -> List[Dict[str, Any]]:
        """回退：内置字典构建列表，并用腾讯简化接口批量更新价格/量能/成交额。
        price/amount 等为占位值; 批量行情也不可得时保留 is_demo 标记 (与指数回退口径一致,
        不把伪造行情当真实数据混入展示/前置过滤)。"""
        stocks = []
        for code, (name, ind) in STOCK_META_MAP.items():
            stocks.append({
                "code": code,
                "name": name,
                "price": 100.0,
                "change_pct": 0.0,
                "volume": 50000.0,
                "amount": 50000000.0,
                "turnover": 1.5,
                "is_demo": True,   # 占位行情标记, 真实报价写入后解除
                "industry": ind
            })
        try:
            symbols = [f"s_{self._get_symbol_prefix(s['code'])}" for s in stocks]
            url = f"https://qt.gtimg.cn/q={','.join(symbols)}"
            resp = self._http_get(url, timeout=5)
            lines = resp.text.strip().split(";")
            price_map = {}
            for line in lines:
                if not line.strip():
                    continue
                parts = line.split("~")
                if len(parts) >= 8:
                    price_map[parts[2]] = {
                        "price": float(parts[3]) if parts[3] else 100.0,
                        "change_pct": float(parts[5]) if parts[5] else 0.0,
                        "volume": float(parts[6]) * self.TENCENT_VOL_HAND_TO_SHARE if parts[6] else 50000.0,
                        "amount": float(parts[7]) * self.TENCENT_AMOUNT_WAN_TO_YUAN if parts[7] else 50000000.0
                    }
            for s in stocks:
                if s["code"] in price_map:
                    s.update(price_map[s["code"]])
                    s["is_demo"] = False   # 已替换为真实行情, 解除演示标记
        except Exception as e:
            logger.warning(f"Batch fetch quote error: {e}")
        return stocks

    # ------------------------------------------------------------
    # 流通股本与实时快照
    # ------------------------------------------------------------
    def get_float_shares(self, code: str) -> float:
        """
        获取流通股本（单位：股）
        腾讯 parts[44] 为流通市值，单位【亿元】：FloatShares = 亿元 × 1e8 / Price
        结果缓存，避免重复请求
        """
        with self._cache_lock:
            if code in self._float_shares_cache:
                ts, cached = self._float_shares_cache[code]
                if cached > 0 and (time.time() - ts) < self.FLOAT_SHARES_CACHE_TTL:
                    return cached

        sym = self._get_symbol_prefix(code)
        url = f"https://qt.gtimg.cn/q={sym}"
        try:
            resp = self._http_get(url, timeout=4)
            resp.encoding = "gbk"
            parts = resp.text.strip().split("~")
            if len(parts) > 44:
                price = float(parts[3]) if parts[3] else 0.0
                float_cap_yi = float(parts[44]) if parts[44] else 0.0
                if price > 0 and float_cap_yi > 0:
                    float_shares = float_cap_yi * self.TENCENT_FLOATCAP_YI_TO_YUAN / price
                    if 1e6 < float_shares < 5e11:  # 合理流通盘范围校验
                        with self._cache_lock:
                            self._float_shares_cache[code] = (time.time(), float_shares)
                            if len(self._float_shares_cache) > 2000:
                                oldest_fs = min(self._float_shares_cache, key=lambda k: self._float_shares_cache[k][0])
                                self._float_shares_cache.pop(oldest_fs, None)
                        return float_shares
                    logger.warning(f"Float shares out of sane range for {code}: {float_shares}")
        except Exception as e:
            logger.debug(f"Fetch float shares error {code}: {e}")

        # 回退估算：默认5亿流通股本（对大多数主板标的合理）
        return self.DEFAULT_FLOAT_SHARES_FALLBACK

    def get_realtime_quote(self, code: str) -> Optional[Dict[str, Any]]:
        """获取个股当天最新实时行情快照（优先可插拔高速源 QMT/MooTDX，默认回退腾讯 qt.gtimg.cn）"""
        try:
            from core.providers import get_provider_registry
            prov_q = get_provider_registry().fetch_realtime_quote(code)
            if prov_q and float(prov_q.get("close") or 0) > 0:
                if not prov_q.get("turnover") and prov_q.get("volume", 0) > 0:
                    fs = self.get_float_shares(code)
                    if fs > 0:
                        prov_q["turnover"] = round(float(prov_q["volume"]) / fs * 100.0, 4)
                        prov_q["turnover_provenance"] = {"status": "estimated", "basis": "current_float_shares"}
                return prov_q
        except Exception as e:
            logger.debug("Provider realtime quote skipped %s: %s", code, e)
        sym = self._get_symbol_prefix(code)
        url = f"https://qt.gtimg.cn/q={sym}"
        try:
            resp = self._http_get(url, timeout=4)
            resp.encoding = "gbk"
            text = resp.text.strip()
            parts = text.split("~")
            if len(parts) > 38:
                price = float(parts[3]) if parts[3] else 0.0
                if price <= 0:
                    return None
                prev_close = float(parts[4]) if parts[4] else price
                open_p = float(parts[5]) if parts[5] else price
                high = float(parts[33]) if parts[33] else price
                low = float(parts[34]) if parts[34] else price
                # 腾讯成交量单位为手，统一换算为股
                vol = float(parts[6]) * self.TENCENT_VOL_HAND_TO_SHARE if parts[6] else 0.0
                amount = float(parts[37]) * self.TENCENT_AMOUNT_WAN_TO_YUAN if parts[37] else 0.0
                official_turnover = float(parts[38]) if parts[38] else None  # 官方换手率(%)
                date_str = parts[30][:8] if len(parts[30]) >= 8 else now_cn().strftime("%Y%m%d")
                formatted_date = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"

                # 零值防御：未开盘/停牌时接口返回 "0.00"（truthy字符串），需显式归一
                if open_p <= 0:
                    open_p = price
                if high <= 0:
                    high = max(price, open_p)
                if low <= 0:
                    low = min(price, open_p)

                # 换手率：优先官方字段，缺失时按 流通股本 反算（vol已为股）
                if official_turnover is not None and official_turnover >= 0:
                    real_turnover = official_turnover
                    turnover_provenance = {"status": "reliable", "basis": "realtime_official"}
                else:
                    float_shares = self.get_float_shares(code)
                    real_turnover = round(vol / float_shares * 100, 4) if float_shares > 0 and vol > 0 else 0.0
                    turnover_provenance = {"status": "estimated", "basis": "current_float_shares"}

                # 涨跌停检测 (主板10%, 创业板/科创板20%, 北交所30%, ST/*ST 5%)
                raw_live_name = parts[1].strip() if len(parts) > 1 and parts[1] else ""
                if raw_live_name and not is_placeholder_stock_name(raw_live_name, code):
                    self.remember_stock_name(code, raw_live_name)
                live_name = raw_live_name or self.get_stock_name(code, fallback="")
                limit_pct = self._limit_pct_for_code(code, live_name)
                change_pct_val = float(parts[32]) if parts[32] else 0.0
                is_limit_up = change_pct_val >= (limit_pct - 0.5) and price >= prev_close * (1 + limit_pct / 100 - 0.001)
                is_limit_down = change_pct_val <= -(limit_pct - 0.5) and price <= prev_close * (1 - limit_pct / 100 + 0.001)

                return {
                    "name": live_name if not is_placeholder_stock_name(live_name, code) else "",
                    "date": formatted_date,
                    "open": open_p,
                    "close": price,
                    "high": high,
                    "low": low,
                    "volume": vol,
                    "amount": amount,
                    "change_pct": change_pct_val,
                    "turnover": real_turnover,
                    "turnover_provenance": turnover_provenance,
                    "prev_close": prev_close,
                    "is_limit_up": is_limit_up,
                    "is_limit_down": is_limit_down
                }
        except Exception as e:
            logger.warning(f"Fetch realtime quote error {code}: {e}")
        return None

    # ------------------------------------------------------------
    # K线
    # ------------------------------------------------------------
    def _fetch_pit_local_records(self, code: str, period: str, count: int) -> List[Dict[str, Any]]:
        """优先从本地 PITStore 读取历史日/周K（<5ms、零公网请求），仅在本地库已初始化且新鲜时生效。"""
        if str(os.getenv("QUANT_DISABLE_PIT_LOCAL_KLINE", "")).strip().lower() in ("1", "true", "yes"):
            return []
        try:
            from core.pit_store import get_default_pit_store
            store = get_default_pit_store()
            if not store.exists():
                return []
            norm = normalize_a_share_code(code)
            latest_arch = store.get_latest_archived_date()
            if not latest_arch:
                return []
            expected = str(latest_completed_cn_trade_date())
            # 检查本地 PIT 库是否严重滞后（>2 个交易日）
            try:
                d0 = datetime.strptime(str(latest_arch)[:10], "%Y-%m-%d").date()
                d1 = datetime.strptime(expected[:10], "%Y-%m-%d").date()
                if d1 > d0:
                    missed = 0
                    cur = d0 + pd.Timedelta(days=1)
                    while cur <= d1:
                        if is_cn_trading_day(cur):
                            missed += 1
                        cur += pd.Timedelta(days=1)
                    if missed > 2:
                        return []
            except Exception:
                return []
            bars = store.read_bars(
                codes=[norm],
                columns=("trade_date", "open", "high", "low", "close", "volume", "hfq_factor"),
            )
            if bars.empty or len(bars) < min(20, max(5, int(count) // 4)):
                return []
            bars = bars.sort_values("trade_date").reset_index(drop=True)
            fac = bars["hfq_factor"].fillna(1.0).astype(float)
            latest_fac = float(fac.iloc[-1]) if len(fac) > 0 and float(fac.iloc[-1]) > 0 else 1.0
            scale = fac / latest_fac
            adj_label = "qfq" if (fac != 1.0).any() else "raw"

            df_loc = pd.DataFrame({
                "date": pd.to_datetime(bars["trade_date"]),
                "d": bars["trade_date"].astype(str).str.slice(0, 10),
                "o": bars["open"].astype(float) * scale,
                "h": bars["high"].astype(float) * scale,
                "l": bars["low"].astype(float) * scale,
                "c": bars["close"].astype(float) * scale,
                "v": bars["volume"].astype(float),
            })
            if period == "weekly":
                wk = (
                    df_loc.set_index("date")
                    .resample("W-FRI")
                    .agg({"d": "last", "o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"})
                    .dropna(subset=["d", "o", "c"])
                )
                df_use = wk.tail(int(count))
            else:
                df_use = df_loc.tail(int(count))
            records: List[Dict[str, Any]] = []
            for _, r in df_use.iterrows():
                if float(r["c"]) <= 0:
                    continue
                records.append({
                    "d": str(r["d"])[:10],
                    "o": round(float(r["o"]), 4),
                    "c": round(float(r["c"]), 4),
                    "h": round(float(r["h"]), 4),
                    "l": round(float(r["l"]), 4),
                    "v": float(r["v"]),
                    "_source": "pit_store",
                    "_adjustment": adj_label,
                })
            return records
        except Exception as e:
            logger.debug("PITStore local kline read skipped %s: %s", code, e)
            return []

    def get_kline(self, code: str, period: str = "daily", count: int = 250) -> pd.DataFrame:
        """
        获取K线数据（本地 PITStore 历史优先 -> 可插拔源 QMT/MooTDX/Tushare -> 腾讯主/备镜像 -> 新浪回退，
        日K自动合并当日实时快照）
        period: 'daily' (日K) 或 'weekly' (周K)
        """
        sym = self._get_symbol_prefix(code)
        float_shares = self.get_float_shares(code)

        records: List[Dict[str, Any]] = []
        vol_unit = 1.0

        # 1) 本地 PITStore 历史优先（0 公网请求）
        pit_recs = self._fetch_pit_local_records(code, period, count)
        if pit_recs:
            records = pit_recs
            vol_unit = 1.0

        # 2) 可插拔外部通道（QMT / MooTDX TCP / Tushare Pro）
        if not records:
            try:
                from core.providers import get_provider_registry
                prov_recs = get_provider_registry().fetch_kline_records(code, period=period, count=count)
                if prov_recs:
                    records = prov_recs
                    vol_unit = 1.0
            except Exception as e:
                logger.debug("Provider kline skipped %s (%s): %s", code, period, e)

        # 3) 腾讯前复权主通道 + 备用镜像
        if not records:
            try:
                records = self._fetch_tencent_qfq_records(sym, period, count)
                vol_unit = self.TENCENT_VOL_HAND_TO_SHARE  # 腾讯K线成交量单位: 手
            except Exception as e:
                logger.warning(f"Fetch tencent qfq kline failed {code} ({period}): {e}")

        if not records:
            try:
                records = self._fetch_sina_records(sym, period, count)
                vol_unit = 1.0  # 新浪K线成交量单位: 股
            except Exception as e:
                logger.error(f"Failed to fetch klines for {code} ({period}) from Sina: {e}")

        if not records:
            return pd.DataFrame()

        df = self._build_kline_df(records, vol_unit, float_shares, code, period=period)

        # 动态合并当日最新实时快照，保证为当天最新数据 (仅日K)
        if period == "daily" and not df.empty:
            df = self._merge_realtime_bar(code, df)
        return df

    def _fetch_tencent_qfq_records(self, sym: str, period: str, count: int) -> List[Dict[str, Any]]:
        """腾讯前复权K线 (web.ifzq.gtimg.cn 主节点 + proxy.finance.qq.com 备用镜像)，行序: date,open,close,high,low,volume(手)"""
        kind = "day" if period == "daily" else "week"
        urls = [
            f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},{kind},,,{count},qfq",
            f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},{kind},,,{count},qfq",
        ]
        js = None
        last_err: Optional[Exception] = None
        for idx, url in enumerate(urls):
            try:
                for attempt in range(2):
                    resp = self._http_get(url, timeout=6)
                    try:
                        js = resp.json()
                        break
                    except json.JSONDecodeError:
                        if attempt == 0:
                            time.sleep(0.25)
                        else:
                            raise
                if isinstance(js, dict) and ((js.get("data") or {}).get(sym) or {}):
                    break
            except (requests.RequestException, CircuitOpenError, json.JSONDecodeError) as exc:
                last_err = exc
                if idx == len(urls) - 1:
                    raise
                logger.debug("Tencent primary kline node failed (%s), failing over to mirror: %s", url[:48], exc)
        if js is None and last_err is not None:
            raise last_err
        js = js or {}
        node = (js.get("data") or {}).get(sym, {}) or {}
        # v2.6: 键名随周期变化(日K=qfqday/day, 周K=qfqweek/week)。
        # 此前只读 qfqday/day → 周K恒为空并静默回退新浪不复权数据, 日/周价格基准不一致。
        adjustment = "qfq" if node.get(f"qfq{kind}") else "raw"
        raw = node.get(f"qfq{kind}") or node.get(kind) or []
        records = []
        for item in raw:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            records.append({
                "d": str(item[0]).split(" ")[0],
                "o": float(item[1]),
                "c": float(item[2]),
                "h": float(item[3]),
                "l": float(item[4]),
                "v": float(item[5]),
                "_source": "tencent",
                "_adjustment": adjustment
            })
        return records

    def _fetch_sina_records(self, sym: str, period: str, count: int) -> List[Dict[str, Any]]:
        """新浪K线 (不复权回退源)，行序: day,open,high,low,close,volume(股)"""
        scale = "240" if period == "daily" else "1200"
        url = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"CN_MarketData.getKLineData?symbol={sym}&scale={scale}&ma=no&datalen={count}")
        resp = self._http_get(url, timeout=6)
        if resp.status_code != 200:
            return []
        raw_data = resp.json()
        records = []
        if raw_data and isinstance(raw_data, list):
            for item in raw_data:
                records.append({
                    "d": str(item["day"]).split(" ")[0],
                    "o": float(item["open"]),
                    "c": float(item["close"]),
                    "h": float(item["high"]),
                    "l": float(item["low"]),
                    "v": float(item["volume"]),
                    "_source": "sina",
                    "_adjustment": "raw"
                })
        return records

    def _build_kline_df(self, records: List[Dict[str, Any]], vol_unit: float,
                        float_shares: float, code: str, period: str = "daily") -> pd.DataFrame:
        """由原始行情记录构建标准K线DataFrame (成交量统一为股, 日线含涨跌停标记与估算换手率)"""
        rows = []
        prev_c = None
        limit_pct = self._limit_pct_for_code(code, self.get_stock_name(code, fallback=""))
        is_daily = (period == "daily")
        for r in records:
            o, c, h, l = r["o"], r["c"], r["h"], r["l"]
            v = r["v"] * vol_unit  # 统一为股
            # 标准昨收涨跌幅口径 (Close - PrevClose) / PrevClose * 100
            if prev_c and prev_c > 0:
                chg_pct = round((c - prev_c) / prev_c * 100, 2)
            else:
                chg_pct = round((c - o) / o * 100, 2) if o > 0 else 0.0

            # 兼容估算列：历史成交量 / 当前流通股本（可能为默认回退股本），非历史真实换手率
            real_turnover = round(v / float_shares * 100, 4) if float_shares > 0 and v > 0 else 0.0

            is_limit_up = False
            is_limit_down = False
            if is_daily and prev_c and prev_c > 0:
                is_limit_up = chg_pct >= (limit_pct - 0.5) and c >= prev_c * (1 + limit_pct / 100 - 0.001)
                is_limit_down = chg_pct <= -(limit_pct - 0.5) and c <= prev_c * (1 - limit_pct / 100 + 0.001)

            prev_c = c
            rows.append({
                "date": r["d"],
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": v,
                "amount": v * ((o + c) / 2),  # 成交额估算 (两源K线均无真实成交额)
                "change_pct": chg_pct,
                "turnover": real_turnover,
                "is_limit_up": is_limit_up,
                "is_limit_down": is_limit_down
            })
        df = pd.DataFrame(rows)
        sources = {r.get("_source", "unknown") for r in records}
        adjustments = {r.get("_adjustment", "unknown") for r in records}
        source = next(iter(sources)) if len(sources) == 1 else "unknown"
        adjustment = next(iter(adjustments)) if len(adjustments) == 1 else "unknown"
        # v3.1: 前复权退化检测。腾讯 qfq 按"减去分红"向前调整, 高分红股的早期价格会被压到 0 附近
        # 甚至为负 (实测 2000 根里 601225/600188 等出现 close<=0 与 -6666% 的单日收益), 以其计算的
        # 任何收益率/指标都是垃圾。这里只标注不修正, 由严格评估路径 (eval_engine) 拒收。
        price_sanity = {"status": "ok", "min_close": float(df["close"].min()) if not df.empty else None}
        if not df.empty:
            rets = df["close"].pct_change().abs()
            if (df["close"] <= 0.01).any() or (df["low"] <= 0).any():
                price_sanity = {"status": "degenerate_adjusted_prices", "min_close": float(df["close"].min()),
                                "note": "前复权价格<=0.01 或最低价<=0, 历史收益率不可信"}
            elif (rets > 0.6).any():
                price_sanity = {"status": "implausible_daily_move", "min_close": float(df["close"].min()),
                                "max_abs_daily_ret": float(rets.max()),
                                "note": "出现 >60% 的单日涨跌幅 (A股涨跌停上限 30%), 疑似复权/数据异常"}
        df.attrs.update({
            "source": source,
            "adjustment": adjustment,
            "price_sanity": price_sanity,
            "adjustment_note": (
                "腾讯请求qfq但返回raw，不复权回退。" if source == "tencent" and adjustment == "raw"
                else "新浪raw不复权回退。" if source == "sina"
                else "数据源返回qfq，复权因子随查询时点变化。" if adjustment == "qfq"
                else "复权口径未知。"
            ) + "仅记录来源与返回口径，未解决历史点时间复权或跨周期价格基准一致性。",
            "turnover_provenance": {
                "status": "estimated", "basis": "current_float_shares",
                "denominator_shares": float_shares,
                "note": "历史成交量除以当前流通股本（可能为默认回退估值），非历史可靠换手；仅保留兼容展示。"
            }
        })
        return df

    def _merge_realtime_bar(self, code: str, df: pd.DataFrame) -> pd.DataFrame:
        """
        将当日实时快照合并进日K:
        - 最后一根非当日 -> 追加(停牌/零量则不追加)
        - 最后一根已是当日 -> 刷新收盘/高低/量能/换手/涨跌幅
        """
        rt = self.get_realtime_quote(code)
        # 零值防御: 快照四价无效时不合并，避免 0 值K线污染指标
        if not rt or rt["close"] <= 0 or rt["high"] <= 0 or rt["low"] <= 0:
            return df

        metadata = dict(df.attrs)
        rt_provenance = rt.get("turnover_provenance", {"status": "unknown", "basis": "unknown"})
        metadata["realtime_merge"] = {
            "source": "tencent", "adjustment": "raw", "date": rt["date"],
            "turnover_provenance": rt_provenance,
            "note": "实时未复权报价合并，未验证其与历史复权价格基准一致性。"
        }
        # 单日官方快照不构成整段历史可靠换手证明。
        if metadata.get("turnover_provenance", {}).get("status") == "reliable":
            metadata["turnover_provenance"] = {
                "status": "unknown", "basis": "mixed",
                "note": "历史序列合并了实时快照，整段历史换手口径未重新验证。"
            }
        last_k_date = str(df["date"].iloc[-1])[:10]
        rt_date = str(rt["date"])[:10]
        if rt_date < last_k_date:
            # 滞后/旧日期快照禁止追加或回写最新交易日
            return df
        if rt_date > last_k_date:
            if rt["volume"] <= 0:
                return df  # 未成交(停牌/集合竞价前)，不追加零量K线
            new_row = {
                "date": rt_date,
                "open": rt["open"],
                "close": rt["close"],
                "high": max(rt["high"], rt["close"]),
                "low": min(rt["low"], rt["close"]),
                "volume": rt["volume"],
                "amount": rt.get("amount", 0) or rt["volume"] * rt["close"],
                "change_pct": rt["change_pct"],
                "turnover": rt.get("turnover", 0.0),
                "is_limit_up": rt.get("is_limit_up", False),
                "is_limit_down": rt.get("is_limit_down", False)
            }
            merged = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
            merged.attrs = metadata
            return merged

        # 最后一根已是当日: 动态刷新最新价、高低点、量能与涨跌停标记
        i = df.index[-1]
        df.loc[i, "close"] = rt["close"]
        df.loc[i, "high"] = max(df["high"].iloc[-1], rt["high"])
        df.loc[i, "low"] = min(df["low"].iloc[-1], rt["low"])
        if rt["volume"] > 0:
            df.loc[i, "volume"] = rt["volume"]
        df.loc[i, "turnover"] = rt.get("turnover", df["turnover"].iloc[-1])
        df.loc[i, "change_pct"] = rt["change_pct"]
        df.loc[i, "is_limit_up"] = bool(rt.get("is_limit_up", False))
        df.loc[i, "is_limit_down"] = bool(rt.get("is_limit_down", False))
        if rt.get("amount", 0) > 0:
            df.loc[i, "amount"] = rt["amount"]
        df.attrs = metadata
        return df

    # ------------------------------------------------------------
    # 大盘指数（腾讯四大核心指数 + 东财中证2000小微盘股指数）
    # ------------------------------------------------------------
    def get_market_indices(self, force: bool = False) -> List[Dict[str, Any]]:
        """获取大盘核心指数（上证指数、深证成指、创业板指、科创50、中证2000）; 15s SWR 非阻塞快照缓存"""
        now = time.time()
        stale_indices = None
        need_bg = False
        with self._cache_lock:
            if not force and self._indices_cache:
                if (now - self._indices_cache_time) < self.INDICES_SNAPSHOT_TTL:
                    return self._indices_cache
                stale_indices = self._indices_cache
                if not self._indices_refreshing:
                    self._indices_refreshing = True
                    need_bg = True

        if stale_indices is not None:
            if need_bg:
                def _bg_indices() -> None:
                    try:
                        with request_priority("background"):
                            self._fetch_market_indices_sync()
                    finally:
                        with self._cache_lock:
                            self._indices_refreshing = False
                threading.Thread(target=_bg_indices, daemon=True, name="indices-swr").start()
            return stale_indices

        return self._fetch_market_indices_sync()

    def _fetch_tencent_core_indices(self) -> List[Dict[str, Any]]:
        url = "https://qt.gtimg.cn/q=s_sh000001,s_sz399001,s_sz399006,s_sh000688"
        resp = self._http_get(url, timeout=5)
        lines = resp.text.strip().split(";")
        indices: List[Dict[str, Any]] = []
        name_map = {
            "s_sh000001": ("000001", "上证指数"),
            "s_sz399001": ("399001", "深证成指"),
            "s_sz399006": ("399006", "创业板指"),
            "s_sh000688": ("000688", "科创50"),
        }
        for line in lines:
            if not line.strip():
                continue
            var_name = line.split("=")[0].replace("v_", "").strip()
            parts = line.split("~")
            if len(parts) >= 6:
                meta = name_map.get(var_name, (parts[2], parts[1]))
                indices.append({
                    "code": meta[0],
                    "name": meta[1],
                    "price": float(parts[3]) if parts[3] else 0.0,
                    "change_pct": float(parts[5]) if parts[5] else 0.0,
                    "change_amt": float(parts[4]) if parts[4] else 0.0,
                    "volume": float(parts[6]) * self.TENCENT_VOL_HAND_TO_SHARE if len(parts) > 6 and parts[6] else 0.0,
                    "amount": float(parts[7]) * self.TENCENT_AMOUNT_WAN_TO_YUAN if len(parts) > 7 and parts[7] else 0.0,
                })
        return indices

    def _fetch_csi2000_index(self) -> Optional[Dict[str, Any]]:
        """拉取东财中证2000（2.932000）实时指数；成交量 f5 为手（×100→股），成交额 f6 已为元。"""
        url = (
            "https://push2.eastmoney.com/api/qt/ulist.np/get"
            "?fltt=2&invt=2&fields=f2,f3,f4,f5,f6,f12,f14&secids=2.932000"
        )
        try:
            resp = self._http_get(url, timeout=3.5, retries=0)
            payload = resp.json() if resp is not None else None
            diff = (payload or {}).get("data", {}).get("diff") or []
            for item in diff:
                if str(item.get("f12") or "") != "932000":
                    continue
                price = float(item.get("f2") or 0.0)
                if price <= 0:
                    continue
                return {
                    "code": "932000",
                    "name": "中证2000",
                    "tag": "小微盘",
                    "price": price,
                    "change_pct": float(item.get("f3") or 0.0),
                    "change_amt": float(item.get("f4") or 0.0),
                    "volume": float(item.get("f5") or 0.0) * self.TENCENT_VOL_HAND_TO_SHARE,
                    "amount": float(item.get("f6") or 0.0),
                }
        except Exception as e:
            logger.warning(f"Fetch CSI2000 index error: {e}")
        return None

    def _fetch_market_indices_sync(self) -> List[Dict[str, Any]]:
        now = time.time()
        indices: List[Dict[str, Any]] = []
        csi2000: Optional[Dict[str, Any]] = None
        prio = get_request_priority()

        def _run_with_prio(fn):
            with request_priority(prio):
                return fn()

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_core = pool.submit(_run_with_prio, self._fetch_tencent_core_indices)
            fut_csi = pool.submit(_run_with_prio, self._fetch_csi2000_index)
            try:
                indices = fut_core.result() or []
            except Exception as e:
                logger.warning(f"Fetch indices error: {e}")
            try:
                csi2000 = fut_csi.result()
            except Exception as e:
                logger.warning(f"Fetch CSI2000 future error: {e}")

        if indices:
            if csi2000 is not None:
                indices.append(csi2000)
            else:
                with self._cache_lock:
                    prev_csi = next(
                        (x for x in (self._indices_cache or []) if x.get("code") == "932000" and not x.get("is_demo")),
                        None,
                    )
                if prev_csi is not None:
                    indices.append(dict(prev_csi, stale=True))
            with self._cache_lock:
                self._indices_cache = indices
                self._indices_cache_time = now
            realtime_hub.publish("indices")
            return indices

        # 断网或上游瞬断时优先降级复用最近一份真实缓存，避免直接覆写假指数
        with self._cache_lock:
            if self._indices_cache:
                return [dict(item, stale=True) for item in self._indices_cache]

        # 仅当从未成功获取过真实行情时才回退静态演示数据
        return [
            {"code": "000001", "name": "上证指数", "price": 3285.6, "change_pct": 0.58, "is_demo": True},
            {"code": "399001", "name": "深证成指", "price": 10588.3, "change_pct": 0.92, "is_demo": True},
            {"code": "399006", "name": "创业板指", "price": 2195.8, "change_pct": 1.46, "is_demo": True},
            {"code": "000688", "name": "科创50", "price": 986.2, "change_pct": 1.72, "is_demo": True},
            {"code": "932000", "name": "中证2000", "tag": "小微盘", "price": 2479.32, "change_pct": -0.01, "is_demo": True},
        ]
