"""
统一可插拔行情数据源注册中心（Phase 2 & Phase 3）：
- MooTDXProvider：开源通达信 TCP 多节点自动测速/重连（盘中实时快照、日/周/分钟 K 线，零成本绕开东财 HTTP WAF）
- TushareProProvider：官方 Tushare Pro HTTP API（配置 TUSHARE_TOKEN 即启用，零额外依赖，官方复权与日线口径）
- MiniQMTProvider：券商 QMT / MiniQMT（支持本机 xtquant 或局域网桥接 QUANT_QMT_BRIDGE_URL）
- ProviderRegistry：按 QUANT_PRIMARY_PROVIDER（auto | qmt | mootdx | tushare | http）动态路由，任一源不可用时平滑回退。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence

import requests

from core.cn_calendar import now_cn
from core.http_client import _normalize_timeout, throttled_request
from core.market_rules import get_limit_pct, normalize_a_share_code

logger = logging.getLogger(__name__)


class BaseMarketProvider:
    name: str = "base"

    def is_available(self) -> bool:
        return False

    def get_realtime_quote(self, code: str) -> Optional[Dict[str, Any]]:
        return None

    def get_kline_records(self, code: str, period: str = "daily", count: int = 250) -> List[Dict[str, Any]]:
        """返回标准原始记录列表：[{d, o, c, h, l, v(股), _source, _adjustment}]。"""
        return []

    def status_snapshot(self) -> Dict[str, Any]:
        return {"name": self.name, "available": self.is_available()}


class MooTDXProvider(BaseMarketProvider):
    """通达信 TCP 开源行情通道（pip install mootdx 后自动启用，不安装时静默降级）。"""

    name = "mootdx"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._client: Any = None
        self._import_checked = False
        self._has_pkg = False
        self._last_error: Optional[str] = None
        self._disabled_until = 0.0

    def _check_pkg(self) -> bool:
        if not self._import_checked:
            try:
                import mootdx.quotes  # type: ignore  # noqa: F401
                self._has_pkg = True
            except Exception:
                self._has_pkg = False
            self._import_checked = True
        return self._has_pkg

    def is_available(self) -> bool:
        if str(os.getenv("QUANT_DISABLE_MOOTDX", "")).strip().lower() in ("1", "true", "yes"):
            return False
        if time.monotonic() < self._disabled_until:
            return False
        return self._check_pkg()

    def _get_client(self) -> Any:
        if not self.is_available():
            return None
        with self._lock:
            if self._client is None:
                try:
                    from mootdx.quotes import Quotes  # type: ignore
                    self._client = Quotes.factory(market="std", bestip=True, multithread=True, heartbeat=True)
                except Exception as exc:
                    self._last_error = str(exc)[:160]
                    self._disabled_until = time.monotonic() + 60.0
                    logger.warning("MooTDX init failed (cooldown 60s): %s", exc)
                    return None
            return self._client

    def _reset_client(self, err: Exception) -> None:
        with self._lock:
            self._client = None
            self._last_error = str(err)[:160]
            self._disabled_until = time.monotonic() + 30.0

    def get_realtime_quote(self, code: str) -> Optional[Dict[str, Any]]:
        cli = self._get_client()
        if cli is None:
            return None
        norm = normalize_a_share_code(code)
        try:
            df = cli.quotes(symbol=[norm])
            if df is None or getattr(df, "empty", True):
                return None
            row = df.iloc[0]
            price = float(row.get("price") or 0.0)
            if price <= 0:
                return None
            prev_close = float(row.get("last_close") or price)
            open_p = float(row.get("open") or price) or price
            high = float(row.get("high") or price) or max(price, open_p)
            low = float(row.get("low") or price) or min(price, open_p)
            # 通达信 vol 单位为手 -> 转为股
            vol = float(row.get("vol") or 0.0) * 100.0
            amount = float(row.get("amount") or 0.0)
            chg_pct = round((price - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
            limit_pct = get_limit_pct(norm, "")
            is_lu = prev_close > 0 and chg_pct >= (limit_pct - 0.5) and price >= prev_close * (1 + limit_pct / 100.0 - 0.001)
            is_ld = prev_close > 0 and chg_pct <= -(limit_pct - 0.5) and price <= prev_close * (1 - limit_pct / 100.0 + 0.001)
            return {
                "date": now_cn().strftime("%Y-%m-%d"),
                "open": open_p,
                "close": price,
                "high": max(high, price),
                "low": min(low, price),
                "volume": vol,
                "amount": amount,
                "change_pct": chg_pct,
                "turnover": 0.0,
                "turnover_provenance": {"status": "unknown", "basis": "mootdx_tcp"},
                "prev_close": prev_close,
                "is_limit_up": is_lu,
                "is_limit_down": is_ld,
                "source": "mootdx",
            }
        except Exception as exc:
            self._reset_client(exc)
            logger.debug("MooTDX realtime quote failed %s: %s", norm, exc)
            return None

    def get_kline_records(self, code: str, period: str = "daily", count: int = 250) -> List[Dict[str, Any]]:
        cli = self._get_client()
        if cli is None:
            return []
        norm = normalize_a_share_code(code)
        freq = 9 if period == "daily" else (5 if period == "weekly" else None)
        if freq is None:
            return []
        try:
            df = cli.bars(symbol=norm, frequency=freq, offset=min(800, max(10, int(count))), adjust="qfq")
            if df is None or getattr(df, "empty", True):
                return []
            records: List[Dict[str, Any]] = []
            for idx, row in df.iterrows():
                dt = str(row.get("datetime") or idx)[:10]
                if len(dt) < 10:
                    continue
                records.append({
                    "d": dt,
                    "o": float(row.get("open") or 0.0),
                    "c": float(row.get("close") or 0.0),
                    "h": float(row.get("high") or 0.0),
                    "l": float(row.get("low") or 0.0),
                    "v": float(row.get("vol") or 0.0) * 100.0,  # 手 -> 股
                    "_source": "mootdx",
                    "_adjustment": "qfq",
                })
            return records[-int(count):] if records else []
        except Exception as exc:
            self._reset_client(exc)
            logger.debug("MooTDX kline failed %s (%s): %s", norm, period, exc)
            return []

    def status_snapshot(self) -> Dict[str, Any]:
        installed = self._check_pkg()
        return {
            "name": self.name,
            "installed": installed,
            "available": self.is_available(),
            "last_error": self._last_error,
            "hint": None if installed else "pip install mootdx 即可零成本启用通达信 TCP 双轨行情",
        }


class TushareProProvider(BaseMarketProvider):
    """官方 Tushare Pro REST API 适配器（配置 TUSHARE_TOKEN 环境变量即可启用，零额外依赖）。"""

    name = "tushare"
    API_URL = "https://api.tushare.pro"

    def __init__(self) -> None:
        self._last_error: Optional[str] = None

    @staticmethod
    def _token() -> str:
        return str(os.getenv("TUSHARE_TOKEN", "")).strip()

    def is_available(self) -> bool:
        return bool(self._token())

    @staticmethod
    def _ts_code(code: str) -> str:
        norm = normalize_a_share_code(code)
        if norm.startswith(("92", "4", "8")):
            return f"{norm}.BJ"
        if norm.startswith(("60", "68", "90")):
            return f"{norm}.SH"
        return f"{norm}.SZ"

    def _call(self, api_name: str, params: Dict[str, Any], fields: str = "") -> Optional[List[Dict[str, Any]]]:
        token = self._token()
        if not token:
            return None
        payload = {"api_name": api_name, "token": token, "params": params, "fields": fields}
        try:
            with throttled_request(self.API_URL) as probe:
                resp = requests.post(self.API_URL, json=payload, timeout=_normalize_timeout(8.0))
                if resp.status_code == 429 or resp.status_code >= 500:
                    probe.mark_error(f"HTTP {resp.status_code}")
                    return None
                if resp.status_code >= 400:
                    probe.mark_client_error(f"HTTP {resp.status_code}")
                    return None
                js = resp.json()
            if not isinstance(js, dict) or int(js.get("code", -1)) != 0:
                self._last_error = str((js or {}).get("msg") or "tushare api error")[:160]
                return None
            data = js.get("data") or {}
            cols = data.get("fields") or []
            items = data.get("items") or []
            return [dict(zip(cols, row)) for row in items]
        except Exception as exc:
            self._last_error = str(exc)[:160]
            logger.debug("TusharePro %s failed: %s", api_name, exc)
            return None

    def get_kline_records(self, code: str, period: str = "daily", count: int = 250) -> List[Dict[str, Any]]:
        if not self.is_available() or period not in ("daily", "weekly"):
            return []
        ts_code = self._ts_code(code)
        end_dt = now_cn().date()
        lookback_days = int(count * (10 if period == "weekly" else 2.0)) + 30
        start_dt = end_dt - timedelta(days=lookback_days)
        api_name = "daily" if period == "daily" else "weekly"
        rows = self._call(
            api_name,
            {"ts_code": ts_code, "start_date": start_dt.strftime("%Y%m%d"), "end_date": end_dt.strftime("%Y%m%d")},
            "trade_date,open,high,low,close,vol",
        )
        if not rows:
            return []
        adj_map: Dict[str, float] = {}
        if period == "daily":
            adj_rows = self._call(
                "adj_factor",
                {"ts_code": ts_code, "start_date": start_dt.strftime("%Y%m%d"), "end_date": end_dt.strftime("%Y%m%d")},
                "trade_date,adj_factor",
            )
            if adj_rows:
                for r in adj_rows:
                    td = str(r.get("trade_date") or "")
                    af = float(r.get("adj_factor") or 0.0)
                    if td and af > 0:
                        adj_map[td] = af

        rows.sort(key=lambda r: str(r.get("trade_date") or ""))
        latest_adj = 0.0
        if adj_map:
            latest_td = max(adj_map.keys())
            latest_adj = adj_map[latest_td]

        records: List[Dict[str, Any]] = []
        for r in rows[-int(count):]:
            td = str(r.get("trade_date") or "")
            if len(td) != 8:
                continue
            scale = (adj_map[td] / latest_adj) if (latest_adj > 0 and td in adj_map) else 1.0
            adj_label = "qfq" if (latest_adj > 0 and td in adj_map) else "raw"
            records.append({
                "d": f"{td[:4]}-{td[4:6]}-{td[6:8]}",
                "o": round(float(r["open"]) * scale, 4),
                "c": round(float(r["close"]) * scale, 4),
                "h": round(float(r["high"]) * scale, 4),
                "l": round(float(r["low"]) * scale, 4),
                "v": float(r["vol"]) * 100.0,  # Tushare vol 单位为手 -> 转为股
                "_source": "tushare",
                "_adjustment": adj_label,
            })
        return records

    def status_snapshot(self) -> Dict[str, Any]:
        configured = self.is_available()
        return {
            "name": self.name,
            "configured": configured,
            "available": configured,
            "last_error": self._last_error,
            "hint": None if configured else "设置环境变量 TUSHARE_TOKEN 即可启用官方 Tushare Pro 通道",
        }


class MiniQMTProvider(BaseMarketProvider):
    """券商 QMT / MiniQMT 通道（支持本机 xtquant 或跨机局域网桥接 QUANT_QMT_BRIDGE_URL）。"""

    name = "qmt"

    def __init__(self) -> None:
        self._import_checked = False
        self._has_xtquant = False
        self._last_error: Optional[str] = None

    @staticmethod
    def _bridge_url() -> str:
        return str(os.getenv("QUANT_QMT_BRIDGE_URL", "")).strip().rstrip("/")

    def _check_xtquant(self) -> bool:
        if not self._import_checked:
            try:
                import xtquant.xtdata  # type: ignore  # noqa: F401
                self._has_xtquant = True
            except Exception:
                self._has_xtquant = False
            self._import_checked = True
        return self._has_xtquant

    def is_available(self) -> bool:
        return bool(self._bridge_url()) or self._check_xtquant()

    def get_realtime_quote(self, code: str) -> Optional[Dict[str, Any]]:
        bridge = self._bridge_url()
        norm = normalize_a_share_code(code)
        if bridge:
            url = f"{bridge}/quote/{norm}"
            try:
                with throttled_request(url):
                    r = requests.get(url, timeout=_normalize_timeout(3.0))
                    if r.status_code == 200:
                        data = r.json()
                        if isinstance(data, dict) and float(data.get("close") or 0) > 0:
                            data.setdefault("source", "qmt_bridge")
                            return data
            except Exception as exc:
                self._last_error = str(exc)[:160]
                return None
        if not self._check_xtquant():
            return None
        try:
            from xtquant import xtdata  # type: ignore
            xt_code = f"{norm}.SH" if norm.startswith(("60", "68", "90")) else (f"{norm}.BJ" if norm.startswith(("92", "4", "8")) else f"{norm}.SZ")
            tick = (xtdata.get_full_tick([xt_code]) or {}).get(xt_code)
            if not isinstance(tick, dict):
                return None
            price = float(tick.get("lastPrice") or 0.0)
            if price <= 0:
                return None
            prev_close = float(tick.get("lastClose") or price)
            open_p = float(tick.get("open") or price) or price
            high = float(tick.get("high") or price) or max(price, open_p)
            low = float(tick.get("low") or price) or min(price, open_p)
            vol = float(tick.get("volume") or 0.0) * 100.0
            amount = float(tick.get("amount") or 0.0)
            chg_pct = round((price - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
            limit_pct = get_limit_pct(norm, "")
            return {
                "date": now_cn().strftime("%Y-%m-%d"),
                "open": open_p,
                "close": price,
                "high": max(high, price),
                "low": min(low, price),
                "volume": vol,
                "amount": amount,
                "change_pct": chg_pct,
                "turnover": 0.0,
                "turnover_provenance": {"status": "unknown", "basis": "qmt_xtquant"},
                "prev_close": prev_close,
                "is_limit_up": prev_close > 0 and chg_pct >= (limit_pct - 0.5),
                "is_limit_down": prev_close > 0 and chg_pct <= -(limit_pct - 0.5),
                "source": "qmt",
            }
        except Exception as exc:
            self._last_error = str(exc)[:160]
            return None

    def status_snapshot(self) -> Dict[str, Any]:
        bridge = bool(self._bridge_url())
        local_xt = self._check_xtquant()
        return {
            "name": self.name,
            "local_xtquant": local_xt,
            "bridge_configured": bridge,
            "available": local_xt or bridge,
            "last_error": self._last_error,
            "hint": None if (local_xt or bridge) else "安装券商 xtquant 或配置 QUANT_QMT_BRIDGE_URL 即可启用券商专线",
        }


class ProviderRegistry:
    """统一多源路由器：按 QUANT_PRIMARY_PROVIDER 配置优先顺序调度，不可用时自动降级。"""

    def __init__(self) -> None:
        self.qmt = MiniQMTProvider()
        self.mootdx = MooTDXProvider()
        self.tushare = TushareProProvider()
        self._by_name: Dict[str, BaseMarketProvider] = {
            "qmt": self.qmt,
            "mootdx": self.mootdx,
            "tushare": self.tushare,
        }

    def primary_mode(self) -> str:
        return str(os.getenv("QUANT_PRIMARY_PROVIDER", "auto")).strip().lower() or "auto"

    def ordered_providers(self, capability: str = "kline") -> List[BaseMarketProvider]:
        mode = self.primary_mode()
        if mode == "http":
            return []
        default_order = ["qmt", "mootdx", "tushare"] if capability == "kline" else ["qmt", "mootdx"]
        if mode in self._by_name:
            order = [mode] + [n for n in default_order if n != mode]
        else:
            order = default_order
        return [self._by_name[n] for n in order if n in self._by_name and self._by_name[n].is_available()]

    def fetch_realtime_quote(self, code: str) -> Optional[Dict[str, Any]]:
        for prov in self.ordered_providers("realtime"):
            q = prov.get_realtime_quote(code)
            if q and float(q.get("close") or 0) > 0:
                return q
        return None

    def fetch_kline_records(self, code: str, period: str = "daily", count: int = 250) -> List[Dict[str, Any]]:
        for prov in self.ordered_providers("kline"):
            recs = prov.get_kline_records(code, period=period, count=count)
            if recs:
                return recs
        return []

    def status_snapshot(self) -> Dict[str, Any]:
        return {
            "primary_mode": self.primary_mode(),
            "active_kline_providers": [p.name for p in self.ordered_providers("kline")],
            "active_realtime_providers": [p.name for p in self.ordered_providers("realtime")],
            "providers": {
                "qmt": self.qmt.status_snapshot(),
                "mootdx": self.mootdx.status_snapshot(),
                "tushare": self.tushare.status_snapshot(),
            },
        }


_DEFAULT_REGISTRY: Optional[ProviderRegistry] = None
_REGISTRY_LOCK = threading.Lock()


def get_provider_registry() -> ProviderRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        with _REGISTRY_LOCK:
            if _DEFAULT_REGISTRY is None:
                _DEFAULT_REGISTRY = ProviderRegistry()
    return _DEFAULT_REGISTRY
