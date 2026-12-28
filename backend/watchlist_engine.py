"""
个人自选盯盘与盘中触线预警引擎 (WatchlistEngine)

- 持久化到 backend/cache/watchlist.json，线程锁 + .tmp 原子替换写入；
- 盘中通过腾讯实时行情批量合并现价、涨跌幅、日内最低价与成交额；
- 对每只自选标的实时判定 5 档预警优先级：
  0: broken_defense (跌破防守线)
  1: in_dip_zone (触及分歧低吸区)
  2: hit_target (触及上方目标价)
  3: near_defense (逼近防守线)
  9: normal (正常跟踪)
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from core.atomic_io import atomic_write_json
from core.cn_calendar import now_cn
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.http_client import ThreadLocalHttpClient, request_priority, throttled_request
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_WATCHLIST_PATH = os.path.join(BACKEND_DIR, "cache", "watchlist.json")
DEFAULT_GROUPS: Tuple[str, ...] = ("图谱低吸", "核心持仓", "观察跟踪")

ALERT_META: Dict[str, Tuple[int, str]] = {
    "broken_defense": (0, "🚨 跌破防守线"),
    "in_dip_zone": (1, "🎯 触及分歧低吸区"),
    "hit_target": (2, "📈 触及上方目标价"),
    "near_defense": (3, "⚠️ 逼近防守线"),
    "normal": (9, "正常跟踪"),
}


def _norm_code(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else ""


def _symbol_prefix(code: str) -> str:
    c = _norm_code(code)
    if not c:
        return ""
    if c.startswith(("6", "9")):
        return f"sh{c}"
    if c.startswith(("4", "8")):
        return f"bj{c}"
    return f"sz{c}"


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(x: Any, n: int = 2) -> Optional[float]:
    v = _f(x)
    return None if v is None else round(float(v), n)


def evaluate_watchlist_alert(item: Dict[str, Any], quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    纯函数：根据自选配置（dip_zone / defense_price / target_price）与最新报价计算预警状态与优先级。
    """
    q = quote or {}
    price = _f(q.get("price"))
    low = _f(q.get("low"))
    def_p = _f(item.get("defense_price"))
    tgt_p = _f(item.get("target_price"))
    dip_zone = item.get("dip_zone")
    dip_low: Optional[float] = None
    dip_high: Optional[float] = None
    if isinstance(dip_zone, (list, tuple)) and len(dip_zone) >= 2:
        d0, d1 = _f(dip_zone[0]), _f(dip_zone[1])
        if d0 is not None and d1 is not None and d0 > 0 and d1 > 0:
            dip_low, dip_high = min(d0, d1), max(d0, d1)

    status = "normal"
    if price is not None and price > 0:
        if def_p is not None and def_p > 0 and price < def_p:
            status = "broken_defense"
        elif def_p is not None and def_p > 0 and price <= def_p * 1.015:
            status = "near_defense"
        elif dip_high is not None and dip_high > 0 and (
            price <= dip_high * 1.012 or (low is not None and low > 0 and low <= dip_high * 1.005)
        ):
            status = "in_dip_zone"
        elif tgt_p is not None and tgt_p > 0 and price >= tgt_p:
            status = "hit_target"

    prio, label = ALERT_META[status]
    dist_def = round((price / def_p - 1.0) * 100.0, 2) if (price and def_p and def_p > 0) else None
    dist_dip = round((price / dip_high - 1.0) * 100.0, 2) if (price and dip_high and dip_high > 0) else None

    return {
        "alert_status": status,
        "alert_label": label,
        "alert_priority": prio,
        "dist_to_defense_pct": dist_def,
        "dist_to_dip_pct": dist_dip,
        "dip_low": _r(dip_low, 2),
        "dip_high": _r(dip_high, 2),
    }


class WatchlistEngine:
    """个人自选盯盘池管理与实时预警引擎"""

    MAX_QUOTE_CACHE = 500

    def __init__(self, store_path: str = DEFAULT_WATCHLIST_PATH, smart_money_engine=None) -> None:
        self.store_path = store_path
        self.smart_money_engine = smart_money_engine
        self._lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._http = ThreadLocalHttpClient(
            pool_size=8,
            default_timeout=5.0,
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://gu.qq.com/",
            },
        )
        self._quote_cache: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
        self._quote_refreshing = False

    def _read_store(self) -> Dict[str, Any]:
        with self._lock:
            if not os.path.exists(self.store_path):
                return {"items": [], "groups": list(DEFAULT_GROUPS)}
            try:
                with open(self.store_path, "r", encoding="utf-8") as fh:
                    obj = json.load(fh)
                if not isinstance(obj, dict):
                    return {"items": [], "groups": list(DEFAULT_GROUPS)}
                items = obj.get("items") if isinstance(obj.get("items"), list) else []
                groups = obj.get("groups") if isinstance(obj.get("groups"), list) else list(DEFAULT_GROUPS)
                return {"items": items, "groups": groups or list(DEFAULT_GROUPS)}
            except Exception as e:
                logger.warning("watchlist read error: %s", e)
                return {"items": [], "groups": list(DEFAULT_GROUPS)}

    def _write_store(self, data: Dict[str, Any]) -> None:
        with self._lock:
            atomic_write_json(self.store_path, data, indent=2)

    def _fetch_quotes_batch(self, codes: List[str], allow_swr: bool = True) -> Dict[str, Dict[str, Any]]:
        normed = [_norm_code(c) for c in codes if _norm_code(c)]
        if not normed:
            return {}
        now = time.time()
        out: Dict[str, Dict[str, Any]] = {}
        missing: List[str] = []
        stale_codes: List[str] = []
        with self._cache_lock:
            for c in normed:
                cached = self._quote_cache.get(c)
                if cached and (now - cached[0]) < 15.0:
                    self._quote_cache.move_to_end(c)
                    out[c] = cached[1]
                elif cached and allow_swr:
                    self._quote_cache.move_to_end(c)
                    out[c] = cached[1]
                    stale_codes.append(c)
                else:
                    if cached is not None:
                        self._quote_cache.pop(c, None)
                    missing.append(c)
            need_bg = bool(stale_codes) and not self._quote_refreshing
            if need_bg:
                self._quote_refreshing = True

        if need_bg:
            bg_targets = list(stale_codes)

            def _bg_quotes() -> None:
                try:
                    with request_priority("background"):
                        updated = self._fetch_quotes_live(bg_targets)
                    if updated:
                        realtime_hub.publish("watchlist")
                finally:
                    with self._cache_lock:
                        self._quote_refreshing = False

            threading.Thread(target=_bg_quotes, daemon=True, name="watchlist-quotes-swr").start()

        if missing:
            out.update(self._fetch_quotes_live(missing))
        return out

    def _fetch_quotes_live(self, codes: List[str]) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        out: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(codes), 40):
            chunk = codes[i:i + 40]
            syms = [_symbol_prefix(c) for c in chunk if _symbol_prefix(c)]
            if not syms:
                continue
            url = f"https://qt.gtimg.cn/q={','.join(syms)}"
            try:
                sess = self._http.get_session()
                with throttled_request(url) as probe:
                    resp = sess.get(url, timeout=5)
                    if resp.status_code == 429 or resp.status_code >= 500:
                        probe.mark_error(f"HTTP {resp.status_code}")
                        resp.raise_for_status()
                resp.encoding = "gbk"
                parsed_chunk: Dict[str, Dict[str, Any]] = {}
                for line in resp.text.strip().split(";"):
                    parts = line.split("~")
                    if len(parts) < 38:
                        continue
                    code = _norm_code(parts[2])
                    if not code:
                        continue
                    price = _f(parts[3])
                    prev_close = _f(parts[4]) or price
                    low = _f(parts[34]) or price
                    pct = _f(parts[32])
                    if pct is None and price and prev_close and prev_close > 0:
                        pct = (price / prev_close - 1.0) * 100.0
                    amt_wan = _f(parts[37])
                    amt_yi = round(amt_wan / 10000.0, 2) if amt_wan is not None else None
                    q = {
                        "code": code,
                        "name": str(parts[1] or "").strip(),
                        "price": _r(price, 2),
                        "prev_close": _r(prev_close, 2),
                        "low": _r(low, 2),
                        "pct": _r(pct, 2),
                        "amount_yi": amt_yi,
                    }
                    parsed_chunk[code] = q
                    out[code] = q
                if parsed_chunk:
                    with self._cache_lock:
                        for ck, qv in parsed_chunk.items():
                            self._quote_cache[ck] = (now, qv)
                            self._quote_cache.move_to_end(ck)
                        while len(self._quote_cache) > self.MAX_QUOTE_CACHE:
                            self._quote_cache.popitem(last=False)
            except Exception as e:
                logger.warning("watchlist batch quote error: %s", e)
        return out

    @staticmethod
    def _sanitize_dip_zone(raw_dip: Any) -> Optional[List[float]]:
        if isinstance(raw_dip, (list, tuple)) and len(raw_dip) >= 2:
            a, b = _f(raw_dip[0]), _f(raw_dip[1])
            if a is not None and b is not None and a > 0 and b > 0:
                return [round(min(a, b), 2), round(max(a, b), 2)]
        return None

    def upsert_item(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        code = _norm_code(payload.get("code"))
        if not code:
            raise ValueError("无效的股票代码")
        now_str = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            store = self._read_store()
            items = list(store["items"])
            groups = list(store["groups"])
            idx = next((i for i, it in enumerate(items) if _norm_code(it.get("code")) == code), None)
            existing = dict(items[idx]) if idx is not None else {}

            grp = str(payload.get("group") or existing.get("group") or DEFAULT_GROUPS[0]).strip() or DEFAULT_GROUPS[0]
            if grp not in groups:
                groups.append(grp)

            dip_zone = self._sanitize_dip_zone(payload.get("dip_zone"))
            if dip_zone is None and "dip_zone" not in payload:
                dip_zone = self._sanitize_dip_zone(existing.get("dip_zone"))

            def_p = _r(payload.get("defense_price"), 2) if "defense_price" in payload else _r(existing.get("defense_price"), 2)
            if def_p is not None and def_p <= 0:
                def_p = None
            tgt_p = _r(payload.get("target_price"), 2) if "target_price" in payload else _r(existing.get("target_price"), 2)
            if tgt_p is not None and tgt_p <= 0:
                tgt_p = None

            entry = {
                "code": code,
                "name": str(payload.get("name") or existing.get("name") or f"标的{code}").strip(),
                "group": grp,
                "dip_zone": dip_zone,
                "defense_price": def_p,
                "target_price": tgt_p,
                "pattern": str(payload.get("pattern") or existing.get("pattern") or "").strip(),
                "trigger_date": str(payload.get("trigger_date") or existing.get("trigger_date") or "").strip(),
                "note": str(payload.get("note") if "note" in payload else existing.get("note", "")).strip(),
                "added_at": existing.get("added_at") or now_str,
                "updated_at": now_str,
            }
            if idx is not None:
                items[idx] = entry
            else:
                items.insert(0, entry)
            self._write_store({"items": items, "groups": groups})
            return entry

    def update_item(self, code: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        norm = _norm_code(code)
        if not norm:
            return None
        with self._lock:
            store = self._read_store()
            items = list(store["items"])
            idx = next((i for i, it in enumerate(items) if _norm_code(it.get("code")) == norm), None)
            if idx is None:
                return None
            merged = dict(items[idx])
            for k in ("name", "group", "dip_zone", "defense_price", "target_price", "pattern", "trigger_date", "note"):
                if k in patch:
                    merged[k] = patch[k]
            merged["code"] = norm
            return self.upsert_item(merged)

    def remove_item(self, code: str) -> bool:
        norm = _norm_code(code)
        if not norm:
            return False
        with self._lock:
            store = self._read_store()
            items = [it for it in store["items"] if _norm_code(it.get("code")) != norm]
            if len(items) == len(store["items"]):
                return False
            self._write_store({"items": items, "groups": store["groups"]})
            return True

    def list_items(self, with_quotes: bool = True) -> Dict[str, Any]:
        store = self._read_store()
        raw_items = list(store["items"])
        quotes = self._fetch_quotes_batch([it.get("code", "") for it in raw_items]) if (with_quotes and raw_items) else {}
        sm_map: Dict[str, Optional[Dict[str, Any]]] = {}
        if with_quotes and raw_items and self.smart_money_engine is not None:
            codes_sm = [_norm_code(it.get("code")) for it in raw_items if _norm_code(it.get("code"))]
            for c in codes_sm:
                try:
                    try:
                        sm_map[c] = self.smart_money_engine.get_watchlist_badge(c, non_blocking=True)
                    except TypeError:
                        sm_map[c] = self.smart_money_engine.get_watchlist_badge(c)
                except Exception:
                    sm_map[c] = None

        enriched: List[Dict[str, Any]] = []
        broken = in_dip = hit_target = near_defense = 0
        org_exit_count = org_accum_count = 0
        for it in raw_items:
            code = _norm_code(it.get("code"))
            q = quotes.get(code) or {}
            alert = evaluate_watchlist_alert(it, q)
            st = alert["alert_status"]
            if st == "broken_defense":
                broken += 1
            elif st == "in_dip_zone":
                in_dip += 1
            elif st == "hit_target":
                hit_target += 1
            elif st == "near_defense":
                near_defense += 1

            sm_badge = sm_map.get(code)
            if sm_badge:
                sm_state = sm_badge.get("state")
                if sm_state in ("HEAVY_EXIT", "DISTRIBUTION_WARN"):
                    org_exit_count += 1
                elif sm_state in ("ACCUM_CONFIRMED", "STEALTH_ACCUM"):
                    org_accum_count += 1

            row = dict(it)
            if q.get("name") and (not row.get("name") or str(row["name"]).startswith("标的")):
                row["name"] = q["name"]
            row.update({
                "price": q.get("price"),
                "pct": q.get("pct"),
                "low": q.get("low"),
                "amount_yi": q.get("amount_yi"),
                "smart_money": sm_badge,
            })
            row.update(alert)
            enriched.append(row)

        enriched.sort(key=lambda r: str(r.get("added_at") or ""), reverse=True)
        enriched.sort(key=lambda r: r.get("alert_priority", 9))
        return {
            "items": enriched,
            "groups": store["groups"],
            "alert_summary": {
                "total": len(enriched),
                "alert_count": broken + in_dip + hit_target + near_defense,
                "broken": broken,
                "in_dip": in_dip,
                "hit_target": hit_target,
                "near_defense": near_defense,
                "org_exit_count": org_exit_count,
                "org_accum_count": org_accum_count,
            },
            "updated_at": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        }
