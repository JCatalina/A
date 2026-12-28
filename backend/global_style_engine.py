"""
外围情绪联动（韩国KOSPI / 纳指期货白天实时 / 纳斯达克）与
A股成长 vs 防守红利风格对比（中证红利 / 红利低波 / 中证银行 / 中证消费）轻量聚合引擎。

纯行情展示与风格剪刀差描述层，不介入核心量化评分与交易策略。
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.http_client import ThreadLocalHttpClient, get_request_priority, request_priority
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

SHANGHAI_TZ = timezone(timedelta(hours=8))

# 腾讯行情批量拉取清单：成长锚（创业板+科创50）+ 防守红利 4 标的 + 美股纳斯达克综合
QQ_GROWTH_SPECS = [
    {"symbol": "sz399006", "name": "创业板指"},
    {"symbol": "sh000688", "name": "科创50"},
]

QQ_DEFENSE_SPECS = [
    {"symbol": "sh000922", "name": "中证红利", "role": "红利主锚", "decimals": 2},
    {"symbol": "sh512890", "name": "红利低波", "role": "红利低波ETF(512890)", "decimals": 3},
    {"symbol": "sz399986", "name": "中证银行", "role": "高息权重", "decimals": 2},
    {"symbol": "sh000932", "name": "中证消费", "role": "防御消费", "decimals": 2},
]

QQ_NASDAQ_CODE = "us.IXIC"


def _safe_float(val: Any) -> Optional[float]:
    try:
        v = float(val)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def parse_qq_quotes(text: str) -> Dict[str, Dict[str, Any]]:
    """解析腾讯 qt.gtimg.cn 批量快照文本，返回 {symbol: {name, price, change_pct, quote_time}}。"""
    out: Dict[str, Dict[str, Any]] = {}
    if not text:
        return out
    for line in text.strip().splitlines():
        if "=" not in line or "~" not in line or "pv_none_match" in line:
            continue
        var, body = line.split("=", 1)
        sym = var.strip()
        if sym.startswith("v_"):
            sym = sym[2:]
        parts = body.strip('"; ').split("~")
        if len(parts) < 33:
            continue
        price = _safe_float(parts[3])
        prev_close = _safe_float(parts[4])
        pct = _safe_float(parts[32])
        if pct is None and price is not None and prev_close and prev_close > 0:
            pct = round((price - prev_close) / prev_close * 100.0, 2)
        if price is None or price <= 0:
            continue
        out[sym] = {
            "symbol": sym,
            "name": parts[1].strip(),
            "price": price,
            "change_pct": round(pct, 2) if pct is not None else 0.0,
            "quote_time": parts[30].strip() if len(parts) > 30 else "",
        }
    return out


def parse_sina_global(text: str) -> Dict[str, Dict[str, Any]]:
    """解析新浪外盘快照（znb_KOSPI 韩国综合、hf_NQ 纳指100期货、gb_ixic 纳斯达克兜底）。"""
    out: Dict[str, Dict[str, Any]] = {}
    if not text:
        return out
    for line in text.strip().splitlines():
        if "hq_str_" not in line or "=" not in line:
            continue
        left, right = line.split("=", 1)
        code = left.split("hq_str_", 1)[1].strip()
        body = right.strip().strip(";").strip('"')
        if not body:
            continue
        parts = body.split(",")
        if code == "znb_KOSPI" and len(parts) >= 8:
            price = _safe_float(parts[1])
            pct = _safe_float(parts[3])
            if price is not None and price > 0:
                out[code] = {
                    "symbol": code,
                    "name": "韩国KOSPI",
                    "price": round(price, 2),
                    "change_pct": round(pct, 2) if pct is not None else 0.0,
                    "tag": "盘中",
                    "quote_time": parts[7].strip(),
                }
        elif code == "hf_NQ" and len(parts) >= 9:
            price = _safe_float(parts[0])
            prev_settle = _safe_float(parts[7])
            if price is not None and price > 0 and prev_settle and prev_settle > 0:
                pct = (price - prev_settle) / prev_settle * 100.0
                out[code] = {
                    "symbol": code,
                    "name": "纳指期货",
                    "price": round(price, 2),
                    "change_pct": round(pct, 2),
                    "tag": "实时",
                    "quote_time": parts[6].strip(),
                }
        elif code == "gb_ixic" and len(parts) >= 4:
            price = _safe_float(parts[1])
            pct = _safe_float(parts[2])
            if price is not None and price > 0:
                out[code] = {
                    "symbol": "us.IXIC",
                    "name": "纳斯达克",
                    "price": round(price, 2),
                    "change_pct": round(pct, 2) if pct is not None else 0.0,
                    "tag": "美股",
                    "quote_time": parts[3].strip(),
                    "nav_market": "us",
                    "nav_symbol": "usixic",
                }
    return out


def compute_style_spread(
    growth_pcts: List[float],
    defense_anchor_pct: Optional[float],
) -> Dict[str, Any]:
    """计算 A 股成长（创业板+科创50均值）vs 防守（中证红利）实时剪刀差。"""
    if not growth_pcts or defense_anchor_pct is None:
        return {
            "available": False,
            "growth_avg_pct": None,
            "defense_anchor_pct": defense_anchor_pct,
            "spread_pct": None,
            "label": "风格同步中",
            "tone": "neutral",
            "detail": "成长与防守基准数据采集中",
        }
    growth_avg = round(sum(growth_pcts) / len(growth_pcts), 2)
    def_val = round(float(defense_anchor_pct), 2)
    spread = round(growth_avg - def_val, 2)
    if spread >= 0.8:
        label, tone = "成长进攻", "growth"
    elif spread <= -0.8:
        label, tone = "防守避险", "defense"
    else:
        label, tone = "风格均衡", "neutral"
    return {
        "available": True,
        "growth_avg_pct": growth_avg,
        "defense_anchor_pct": def_val,
        "spread_pct": spread,
        "label": label,
        "tone": tone,
        "detail": f"双创成长均值 {growth_avg:+.2f}% vs 中证红利 {def_val:+.2f}%（剪刀差 {spread:+.2f}%）",
    }


class GlobalStyleEngine:
    """并发抓取外围三指数与 A 股红利防守四标的，25s TTL 内存缓存 + 陈旧缓存兜底。"""

    CACHE_TTL = 25.0

    def __init__(self, timeout: float = 6.0):
        self.timeout = timeout
        self._http = ThreadLocalHttpClient(pool_size=6)
        self._lock = threading.RLock()
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_ts: float = 0.0
        self._stale_cache: Optional[Dict[str, Any]] = None
        self._refreshing: bool = False

    def _fetch_qq_batch(self) -> Dict[str, Dict[str, Any]]:
        codes = [x["symbol"] for x in QQ_GROWTH_SPECS] + [x["symbol"] for x in QQ_DEFENSE_SPECS] + [QQ_NASDAQ_CODE]
        url = "https://qt.gtimg.cn/q=" + ",".join(codes)
        txt = self._http.get_text(url, timeout=self.timeout, encoding="gbk")
        return parse_qq_quotes(txt or "")

    def _fetch_sina_global_batch(self) -> Dict[str, Dict[str, Any]]:
        url = "https://hq.sinajs.cn/list=znb_KOSPI,hf_NQ,gb_ixic"
        txt = self._http.get_text(
            url,
            timeout=self.timeout,
            encoding="gbk",
            headers={"Referer": "https://finance.sina.com.cn/"},
        )
        return parse_sina_global(txt or "")

    def get_snapshot(self, force: bool = False) -> Dict[str, Any]:
        now_ts = time.time()
        stale_snap: Optional[Dict[str, Any]] = None
        need_bg = False
        with self._lock:
            if not force and self._cache is not None:
                if (now_ts - self._cache_ts) < self.CACHE_TTL:
                    return self._cache
                stale_snap = self._cache
                if not self._refreshing:
                    self._refreshing = True
                    need_bg = True

        if stale_snap is not None:
            if need_bg:
                def _bg() -> None:
                    try:
                        with request_priority("background"):
                            self._compute_snapshot()
                    finally:
                        with self._lock:
                            self._refreshing = False
                threading.Thread(target=_bg, daemon=True, name="global-style-swr").start()
            return stale_snap

        return self._compute_snapshot()

    def _compute_snapshot(self) -> Dict[str, Any]:
        prio = get_request_priority()

        def _qq():
            with request_priority(prio):
                return self._fetch_qq_batch()

        def _sina():
            with request_priority(prio):
                return self._fetch_sina_global_batch()

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_qq = ex.submit(_qq)
            f_sina = ex.submit(_sina)
            qq_map = f_qq.result()
            sina_map = f_sina.result()

        global_indices: List[Dict[str, Any]] = []
        if "znb_KOSPI" in sina_map:
            global_indices.append(sina_map["znb_KOSPI"])
        if "hf_NQ" in sina_map:
            global_indices.append(sina_map["hf_NQ"])
        if QQ_NASDAQ_CODE in qq_map:
            q_nas = qq_map[QQ_NASDAQ_CODE]
            global_indices.append({
                "symbol": QQ_NASDAQ_CODE,
                "name": "纳斯达克",
                "price": round(float(q_nas["price"]), 2),
                "change_pct": q_nas["change_pct"],
                "tag": "美股",
                "quote_time": q_nas.get("quote_time", ""),
                "nav_market": "us",
                "nav_symbol": "usixic",
            })
        elif "gb_ixic" in sina_map:
            global_indices.append(sina_map["gb_ixic"])

        defense_indices: List[Dict[str, Any]] = []
        defense_anchor_pct: Optional[float] = None
        for spec in QQ_DEFENSE_SPECS:
            sym = spec["symbol"]
            item = qq_map.get(sym)
            if not item:
                continue
            dec = int(spec.get("decimals", 2))
            entry = {
                "symbol": sym,
                "name": spec["name"],
                "role": spec["role"],
                "price": round(float(item["price"]), dec),
                "decimals": dec,
                "change_pct": item["change_pct"],
            }
            defense_indices.append(entry)
            if sym == "sh000922":
                defense_anchor_pct = item["change_pct"]

        growth_pcts = [
            float(qq_map[s["symbol"]]["change_pct"])
            for s in QQ_GROWTH_SPECS
            if s["symbol"] in qq_map
        ]
        style_compare = compute_style_spread(growth_pcts, defense_anchor_pct)

        if not global_indices and not defense_indices and self._stale_cache is not None:
            fallback = dict(self._stale_cache)
            fallback["stale"] = True
            return fallback

        payload: Dict[str, Any] = {
            "updated_at": datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "stale": False,
            "global_indices": global_indices,
            "defense_indices": defense_indices,
            "style_compare": style_compare,
        }
        with self._lock:
            if global_indices or defense_indices:
                self._cache = payload
                self._cache_ts = time.time()
                self._stale_cache = payload
        if global_indices or defense_indices:
            realtime_hub.publish("global_style", updated_at=payload.get("updated_at"))
        return payload
