"""
线程安全 HTTP 客户端基础设施。
统一封装 thread-local requests.Session、trust_env=False（绕开系统代理干扰国内财经源，支持环境变量显式配置代理）、
连接池复用、子域名级并发限流（HostRateLimiter）、子域名隔离熔断（HostCircuitBreaker）、
URL 级并发 Single-Flight 合并、东财/腾讯镜像节点自动切换、死连接自动重建与故障 Stale 兜底缓存。
"""
from __future__ import annotations

import copy
import logging
import os
import random
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

# 请求优先级上下文：前台用户 API 请求默认为 "interactive"，后台定时任务/预热/SWR 刷新设为 "background"
_REQUEST_PRIORITY: ContextVar[str] = ContextVar("quant_http_priority", default="interactive")


def get_request_priority() -> str:
    return _REQUEST_PRIORITY.get()


@contextmanager
def request_priority(priority: str = "background") -> Iterator[None]:
    """标记当前线程/协程发起的外部 HTTP 请求优先级（interactive / background）。"""
    val = "background" if str(priority).lower() == "background" else "interactive"
    tok = _REQUEST_PRIORITY.set(val)
    try:
        yield
    finally:
        _REQUEST_PRIORITY.reset(tok)

_UA_POOL: Tuple[str, ...] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Edg/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
)


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        val = float(raw)
        return max(lo, min(hi, val))
    except (TypeError, ValueError):
        return default


def _normalize_timeout(timeout: Any) -> Any:
    """将标量超时拆分为 (connect_timeout, read_timeout)，避免 TCP 握手黑洞长期挂死。"""
    if isinstance(timeout, (int, float)) and timeout > 0:
        t = float(timeout)
        return (min(3.5, t), t)
    return timeout


def _mirror_url_for(url: str) -> Optional[str]:
    """为高抖动财经接口提供同结构备用镜像节点，仅在网络/5xx/429 重试时启用。"""
    u = str(url or "")
    if u.startswith("https://push2.eastmoney.com/"):
        return "https://82.push2.eastmoney.com/" + u[len("https://push2.eastmoney.com/"):]
    if u.startswith("http://push2.eastmoney.com/"):
        return "https://82.push2.eastmoney.com/" + u[len("http://push2.eastmoney.com/"):]
    if "web.ifzq.gtimg.cn/appstock/app/fqkline/get" in u:
        return u.replace(
            "web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            "proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
            1,
        )
    if "proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get" in u:
        return u.replace(
            "proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
            "web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            1,
        )
    return None


class HostRateLimiter:
    """
    纯标准库实现的子域名级并发信号量 + 最小请求间隔控制，
    防止启动预热或并发扫描期间对腾讯/东财/新浪等财经接口突发高并发触发限流或断连。
    将东财 push2ex / datacenter-web / datacenter / kuaixun 与 push2/push2his 独立分桶，
    避免单一行情节点抖动连坐涨停池、龙虎榜、资金流与快讯接口。
    """

    DEFAULT_RULES: Tuple[Tuple[Tuple[str, ...], Tuple[int, float]], ...] = (
        (("qt.gtimg.cn",), (6, 0.04)),
        (("proxy.finance.qq.com",), (4, 0.06)),
        (("web.ifzq.gtimg.cn",), (4, 0.06)),
        (("gtimg.cn", "finance.qq.com"), (4, 0.06)),
        (("push2ex.eastmoney.com",), (3, 0.10)),
        (("datacenter-web.eastmoney.com",), (3, 0.10)),
        (("datacenter.eastmoney.com",), (3, 0.10)),
        (("kuaixun.eastmoney.com",), (4, 0.08)),
        (("eastmoney.com",), (3, 0.10)),
        (("hq.sinajs.cn",), (6, 0.04)),
        (("vip.stock.finance.sina.com.cn",), (3, 0.08)),
        (("sina.com.cn", "sinajs.cn"), (4, 0.05)),
        (("10jqka.com.cn",), (2, 0.20)),
    )
    FALLBACK_RULE: Tuple[int, float] = (6, 0.02)

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._buckets: Dict[str, Dict[str, Any]] = {}

    @classmethod
    def _bucket_and_rule(cls, url: str) -> Tuple[str, int, float]:
        host = (urlparse(str(url or "")).hostname or "default").lower()
        gap_scale = _env_float("QUANT_HTTP_MIN_GAP_SCALE", 1.0, 0.2, 5.0)
        for suffixes, (max_conc, min_gap) in cls.DEFAULT_RULES:
            for suf in suffixes:
                if host == suf or host.endswith("." + suf):
                    return suf, max_conc, round(min_gap * gap_scale, 4)
        return host or "default", cls.FALLBACK_RULE[0], round(cls.FALLBACK_RULE[1] * gap_scale, 4)

    def _get_bucket_state(self, url: str) -> Tuple[Dict[str, Any], str, int, float]:
        bucket, max_conc, min_gap = self._bucket_and_rule(url)
        with self._guard:
            st = self._buckets.get(bucket)
            if st is None:
                cond = threading.Condition(threading.Lock())
                st = {
                    "cond": cond,
                    "active": 0,
                    "active_bg": 0,
                    "waiting_fg": 0,
                    "gap_lock": threading.Lock(),
                    "last_ts": 0.0,
                }
                self._buckets[bucket] = st
        return st, bucket, max_conc, min_gap

    @contextmanager
    def acquire(self, url: str) -> Iterator[None]:
        """
        支持前后台优先级的域名级并发信号量 + 最小间隔控制：
        - 前台 interactive 请求：可使用全部 max_conc 槽位，且优先于 background 排队获取槽位；
        - 后台 background 请求：当 max_conc >= 2 时最多占 max_conc - 1 槽位（永远为前台保留 >=1 条 VIP 通道），
          且一旦有前台请求等待即主动礼让，杜绝后台 240 股批量刷新饿死前台切 Tab。
        """
        st, bucket, max_conc, min_gap = self._get_bucket_state(url)
        is_bg = (get_request_priority() == "background")
        bg_cap = max(1, max_conc - 1) if max_conc >= 2 else 1
        cond: threading.Condition = st["cond"]

        with cond:
            if not is_bg:
                st["waiting_fg"] += 1
                try:
                    while st["active"] >= max_conc:
                        cond.wait()
                finally:
                    st["waiting_fg"] -= 1
                st["active"] += 1
            else:
                while (
                    st["active"] >= max_conc
                    or st["active_bg"] >= bg_cap
                    or st["waiting_fg"] > 0
                ):
                    cond.wait()
                st["active"] += 1
                st["active_bg"] += 1

        try:
            if min_gap > 0:
                gap_lock: threading.Lock = st["gap_lock"]
                with gap_lock:
                    now = time.monotonic()
                    wait_sec = st["last_ts"] + min_gap - now
                    if wait_sec > 0:
                        time.sleep(wait_sec)
                    st["last_ts"] = time.monotonic()
            yield
        finally:
            with cond:
                st["active"] = max(0, st["active"] - 1)
                if is_bg:
                    st["active_bg"] = max(0, st["active_bg"] - 1)
                cond.notify_all()


class CircuitOpenError(RuntimeError):
    """外部域名熔断开启时快速失败异常，避免持续重试占满连接池与信号量。"""


class HostCircuitBreaker:
    """线程安全的子域名级半开式熔断器（连续失败达到阈值后短时熔断，超时后放行单次探测）。"""

    def __init__(self, failure_threshold: int = 5, recovery_timeout: float = 30.0) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout = max(1.0, float(recovery_timeout))
        self.probe_timeout = max(self.recovery_timeout, 30.0)
        self._lock = threading.Lock()
        self._failures: Dict[str, int] = {}
        self._opened_until: Dict[str, float] = {}
        self._half_open_probe: Dict[str, float] = {}

    def _bucket(self, url: str) -> str:
        bucket, _, _ = HostRateLimiter._bucket_and_rule(url)
        return bucket

    def allow_request(self, url: str) -> Tuple[bool, str, float]:
        bucket = self._bucket(url)
        now = time.monotonic()
        with self._lock:
            until = self._opened_until.get(bucket, 0.0)
            if until <= 0.0:
                return True, bucket, 0.0
            if now < until:
                return False, bucket, until - now
            # 熔断窗口到期 -> 半开状态，仅放行 1 个并发探针（超时自动自愈防永久锁死）
            probe_ts = self._half_open_probe.get(bucket)
            if probe_ts is not None and (now - probe_ts) < self.probe_timeout:
                return False, bucket, 1.0
            self._half_open_probe[bucket] = now
            return True, bucket, 0.0

    def release_probe(self, url: str) -> None:
        """半开探针异常/取消未结算时释放探针锁，防止域名桶永久卡死。"""
        bucket = self._bucket(url)
        with self._lock:
            self._half_open_probe.pop(bucket, None)

    def record_success(self, url: str) -> None:
        bucket = self._bucket(url)
        with self._lock:
            self._failures.pop(bucket, None)
            self._opened_until.pop(bucket, None)
            self._half_open_probe.pop(bucket, None)

    def record_failure(self, url: str) -> None:
        bucket = self._bucket(url)
        now = time.monotonic()
        with self._lock:
            was_half_open = self._half_open_probe.pop(bucket, None) is not None
            cnt = self._failures.get(bucket, 0) + 1
            self._failures[bucket] = cnt
            if was_half_open or cnt >= self.failure_threshold:
                self._opened_until[bucket] = now + self.recovery_timeout

    def state_snapshot(self, bucket: str) -> Tuple[str, float]:
        now = time.monotonic()
        with self._lock:
            until = self._opened_until.get(bucket, 0.0)
            if until <= 0.0:
                return "closed", 0.0
            if now < until:
                return "open", round(until - now, 1)
            return "half_open", 0.0

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._opened_until.clear()
            self._half_open_probe.clear()


class HttpHealthTracker:
    """线程安全的外部数据源健康度统计器（按域名桶保留最近 100 次请求延迟与成功率）"""

    def __init__(self, window: int = 100) -> None:
        self._window = max(10, int(window))
        self._lock = threading.Lock()
        self._records: Dict[str, Deque[Tuple[bool, float]]] = {}
        self._last_error: Dict[str, Tuple[float, str]] = {}

    def record(self, url: str, ok: bool, elapsed_ms: float, err_msg: str = "") -> None:
        bucket, _, _ = HostRateLimiter._bucket_and_rule(url)
        with self._lock:
            dq = self._records.setdefault(bucket, deque(maxlen=self._window))
            dq.append((bool(ok), max(0.0, float(elapsed_ms))))
            if not ok and err_msg:
                self._last_error[bucket] = (time.time(), str(err_msg)[:160])

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        with self._lock:
            for bucket, dq in sorted(self._records.items()):
                n = len(dq)
                if not n:
                    continue
                ok_cnt = sum(1 for ok, _ in dq if ok)
                lats: List[float] = sorted(ms for _, ms in dq)
                p95_idx = min(n - 1, int(n * 0.95))
                err_info = self._last_error.get(bucket)
                sr = round(ok_cnt / n * 100.0, 1)
                cb_state, cb_rem = _CIRCUIT_BREAKER.state_snapshot(bucket)
                out[bucket] = {
                    "samples": n,
                    "ok": ok_cnt,
                    "error": n - ok_cnt,
                    "success_rate_pct": sr,
                    "status": "down" if cb_state == "open" else ("healthy" if sr >= 85.0 else ("degraded" if sr >= 50.0 else "down")),
                    "circuit_state": cb_state,
                    "circuit_open_remaining_sec": cb_rem,
                    "avg_ms": round(sum(lats) / n, 1),
                    "p95_ms": round(lats[p95_idx], 1),
                    "last_error": err_info[1] if err_info else None,
                }
        return out

    def reset(self) -> None:
        with self._lock:
            self._records.clear()
            self._last_error.clear()
        _CIRCUIT_BREAKER.reset()


_HOST_LIMITER = HostRateLimiter()
_CIRCUIT_BREAKER = HostCircuitBreaker()
_HEALTH_TRACKER = HttpHealthTracker()


def get_circuit_breaker() -> HostCircuitBreaker:
    return _CIRCUIT_BREAKER


def get_host_limiter() -> HostRateLimiter:
    return _HOST_LIMITER


def get_http_health_tracker() -> HttpHealthTracker:
    return _HEALTH_TRACKER


def get_http_health_snapshot() -> Dict[str, Dict[str, Any]]:
    return _HEALTH_TRACKER.snapshot()


class _RequestProbe:
    """单次 HTTP 请求健康采样探针（用于在未抛异常的 HTTP 4xx/5xx 时区分熔断与非熔断错误）"""

    __slots__ = ("_err", "_client_err")

    def __init__(self) -> None:
        self._err: Optional[str] = None
        self._client_err: Optional[str] = None

    def mark_error(self, msg: str = "http_error") -> None:
        self._err = str(msg or "http_error")[:160]

    def mark_client_error(self, msg: str = "http_4xx") -> None:
        """标记普通 4xx 客户端错误（如 404），释放半开探针但不计入全域名熔断失败。"""
        self._client_err = str(msg or "http_4xx")[:160]


@contextmanager
def throttled_request(url: str) -> Iterator[_RequestProbe]:
    """对外部财经 HTTP 请求施加域名级熔断、并发与节流保护，并自动采样健康度"""
    allowed, bucket, wait_rem = _CIRCUIT_BREAKER.allow_request(url)
    if not allowed:
        raise CircuitOpenError(f"Circuit open for {bucket} ({wait_rem:.1f}s remaining)")
    t0 = time.monotonic()
    probe = _RequestProbe()
    settled = False
    try:
        with _HOST_LIMITER.acquire(url):
            try:
                yield probe
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                if probe._err is not None:
                    _CIRCUIT_BREAKER.record_failure(url)
                    _HEALTH_TRACKER.record(url, False, elapsed_ms, probe._err)
                elif probe._client_err is not None:
                    _CIRCUIT_BREAKER.release_probe(url)
                    _HEALTH_TRACKER.record(url, False, elapsed_ms, probe._client_err)
                else:
                    _CIRCUIT_BREAKER.record_success(url)
                    _HEALTH_TRACKER.record(url, True, elapsed_ms)
                settled = True
            except Exception as exc:
                _CIRCUIT_BREAKER.record_failure(url)
                _HEALTH_TRACKER.record(url, False, (time.monotonic() - t0) * 1000.0, str(exc))
                settled = True
                raise
    finally:
        if not settled:
            _CIRCUIT_BREAKER.release_probe(url)


class _InFlightCall:
    __slots__ = ("event", "result")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None


class ThreadLocalHttpClient:
    """
    线程局部隔离的高可用 HTTP 客户端：
    - 线程隔离连接池 + 连接/读取超时分离
    - 断连/超时自动重建 Session 淘汰死 Keep-Alive 套接字，末次重试附带 Connection: close
    - 东财/腾讯高抖动接口自动切换备用镜像节点
    - URL 级并发 Single-Flight 请求合并，大幅削减并发尖峰 QPS
    - 故障时自动回退最近有效响应（Failure-Only Stale Fallback，默认保留 30 分钟）
    - 支持通过环境变量 QUANT_HTTP_PROXY / QUANT_TRUST_ENV 按需启用代理
    """

    def __init__(
        self,
        pool_size: int = 12,
        default_timeout: float = 8.0,
        default_headers: Optional[Dict[str, str]] = None,
        stale_ttl_sec: float = 1800.0,
        stale_max_entries: int = 512,
    ) -> None:
        self.pool_size = pool_size
        self.default_timeout = default_timeout
        self.default_headers = dict(default_headers or {})
        self.stale_ttl_sec = max(0.0, float(stale_ttl_sec))
        self.stale_max_entries = max(16, int(stale_max_entries))
        self._tls = threading.local()
        self._sf_lock = threading.Lock()
        self._inflight: Dict[Tuple[Any, ...], _InFlightCall] = {}
        self._stale_lock = threading.Lock()
        self._stale_cache: "OrderedDict[Tuple[Any, ...], Tuple[float, Any]]" = OrderedDict()

    def get_session(self) -> requests.Session:
        sess = getattr(self._tls, "session", None)
        if sess is None:
            sess = requests.Session()
            trust_env = str(os.getenv("QUANT_TRUST_ENV", "")).strip().lower() in ("1", "true", "yes")
            sess.trust_env = trust_env
            proxy_url = str(os.getenv("QUANT_HTTP_PROXY", "")).strip()
            if proxy_url:
                sess.proxies = {"http": proxy_url, "https": proxy_url}
            adapter = HTTPAdapter(pool_connections=self.pool_size, pool_maxsize=self.pool_size)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            if self.default_headers:
                sess.headers.update(self.default_headers)
            if "User-Agent" not in sess.headers:
                sess.headers["User-Agent"] = random.choice(_UA_POOL)
            self._tls.session = sess
        return sess

    def reset_session(self) -> None:
        """关闭并丢弃当前线程的 Session，淘汰服务端已断开的半开 Keep-Alive 连接。"""
        sess = getattr(self._tls, "session", None)
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
            self._tls.session = None

    def clear_stale_cache(self) -> None:
        with self._stale_lock:
            self._stale_cache.clear()

    @staticmethod
    def _make_key(kind: str, url: str, params: Optional[Dict[str, Any]] = None) -> Tuple[Any, ...]:
        if params:
            try:
                p_key = tuple(sorted((str(k), str(v)) for k, v in params.items()))
            except Exception:
                p_key = (str(params),)
        else:
            p_key = ()
        return (kind, str(url), p_key)

    def _put_stale(self, key: Tuple[Any, ...], value: Any) -> None:
        if self.stale_ttl_sec <= 0 or value is None:
            return
        try:
            stored = copy.deepcopy(value) if isinstance(value, (dict, list)) else value
        except Exception:
            stored = value
        with self._stale_lock:
            self._stale_cache[key] = (time.monotonic(), stored)
            self._stale_cache.move_to_end(key)
            while len(self._stale_cache) > self.stale_max_entries:
                self._stale_cache.popitem(last=False)

    def _get_stale(self, key: Tuple[Any, ...], max_age_sec: Optional[float] = None) -> Optional[Any]:
        ttl = self.stale_ttl_sec if max_age_sec is None else max(0.0, float(max_age_sec))
        if ttl <= 0:
            return None
        with self._stale_lock:
            item = self._stale_cache.get(key)
            if item is None:
                return None
            ts, val = item
            if (time.monotonic() - ts) > ttl:
                self._stale_cache.pop(key, None)
                return None
            self._stale_cache.move_to_end(key)
        try:
            return copy.deepcopy(val) if isinstance(val, (dict, list)) else val
        except Exception:
            return val

    def _run_single_flight(self, key: Tuple[Any, ...], fn: Callable[[], Any]) -> Any:
        with self._sf_lock:
            existing = self._inflight.get(key)
            if existing is None:
                call = _InFlightCall()
                self._inflight[key] = call
                is_leader = True
            else:
                call = existing
                is_leader = False
        if not is_leader:
            call.event.wait(timeout=max(10.0, float(self.default_timeout) * 3.0))
            val = call.result
            return copy.deepcopy(val) if isinstance(val, (dict, list)) else val
        try:
            res = fn()
            call.result = res
            return res
        finally:
            with self._sf_lock:
                self._inflight.pop(key, None)
            call.event.set()

    @staticmethod
    def _retry_backoff(attempt_idx: int) -> None:
        delay = min(1.5, 0.22 * (2 ** attempt_idx) + random.uniform(0.04, 0.16))
        time.sleep(delay)

    def get_json(
        self,
        url: str,
        timeout: Optional[float] = None,
        attempts: int = 3,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
        allow_stale: bool = True,
    ) -> Optional[Any]:
        key = self._make_key("json", url, params)

        def _do() -> Optional[Any]:
            eff_timeout = _normalize_timeout(timeout if timeout is not None else self.default_timeout)
            n_attempts = max(1, int(attempts))
            mirror_url = _mirror_url_for(url)
            client_err_seen = False

            for i in range(n_attempts):
                req_url = mirror_url if (mirror_url and i == n_attempts - 1 and n_attempts >= 2) else url
                req_headers = dict(headers) if headers else None
                if i > 0:
                    req_headers = dict(req_headers or {})
                    if i == n_attempts - 1:
                        req_headers.setdefault("Connection", "close")
                sess = self.get_session()
                try:
                    client_err_code: Optional[int] = None
                    with throttled_request(req_url) as probe:
                        r = sess.get(req_url, params=params, timeout=eff_timeout, headers=req_headers)
                        if r.status_code == 429 or r.status_code >= 500:
                            probe.mark_error(f"HTTP {r.status_code}")
                            raise requests.HTTPError(f"HTTP {r.status_code}")
                        if r.status_code >= 400:
                            probe.mark_client_error(f"HTTP {r.status_code}")
                            client_err_code = r.status_code
                        else:
                            data = r.json()
                            self._put_stale(key, data)
                            return data
                    if client_err_code is not None:
                        client_err_seen = True
                        logger.warning("http json client error %s: HTTP %s", req_url[:80], client_err_code)
                        return None
                except CircuitOpenError as e:
                    if mirror_url and req_url != mirror_url:
                        try:
                            with throttled_request(mirror_url) as probe:
                                r = sess.get(mirror_url, params=params, timeout=eff_timeout, headers=req_headers)
                                if r.status_code == 200:
                                    data = r.json()
                                    self._put_stale(key, data)
                                    return data
                                if r.status_code == 429 or r.status_code >= 500:
                                    probe.mark_error(f"HTTP {r.status_code}")
                                elif r.status_code >= 400:
                                    probe.mark_client_error(f"HTTP {r.status_code}")
                        except Exception:
                            pass
                    logger.warning("http json fast-fail (circuit open) %s: %s", req_url[:80], e)
                    break
                except Exception as e:
                    self.reset_session()
                    if i == n_attempts - 1:
                        logger.warning("http json fetch failed %s: %s", req_url[:80], e)
                    else:
                        self._retry_backoff(i)

            if allow_stale and not client_err_seen:
                stale = self._get_stale(key)
                if stale is not None:
                    logger.warning("http json serving stale cached response for %s", url[:80])
                    return stale
            return None

        return self._run_single_flight(key, _do)

    def get_text(
        self,
        url: str,
        timeout: Optional[float] = None,
        attempts: int = 3,
        encoding: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        allow_stale: bool = True,
    ) -> Optional[str]:
        key = self._make_key("text", url, None)

        def _do() -> Optional[str]:
            eff_timeout = _normalize_timeout(timeout if timeout is not None else self.default_timeout)
            n_attempts = max(1, int(attempts))
            mirror_url = _mirror_url_for(url)
            client_err_seen = False

            for i in range(n_attempts):
                req_url = mirror_url if (mirror_url and i == n_attempts - 1 and n_attempts >= 2) else url
                req_headers = dict(headers) if headers else None
                if i > 0:
                    req_headers = dict(req_headers or {})
                    if i == n_attempts - 1:
                        req_headers.setdefault("Connection", "close")
                sess = self.get_session()
                try:
                    client_err_code: Optional[int] = None
                    with throttled_request(req_url) as probe:
                        r = sess.get(req_url, timeout=eff_timeout, headers=req_headers)
                        if r.status_code == 429 or r.status_code >= 500:
                            probe.mark_error(f"HTTP {r.status_code}")
                            raise requests.HTTPError(f"HTTP {r.status_code}")
                        if r.status_code >= 400:
                            probe.mark_client_error(f"HTTP {r.status_code}")
                            client_err_code = r.status_code
                        else:
                            if encoding:
                                r.encoding = encoding
                            txt = r.text
                            if txt:
                                self._put_stale(key, txt)
                            return txt
                    if client_err_code is not None:
                        client_err_seen = True
                        logger.warning("http text client error %s: HTTP %s", req_url[:80], client_err_code)
                        return None
                except CircuitOpenError as e:
                    if mirror_url and req_url != mirror_url:
                        try:
                            with throttled_request(mirror_url) as probe:
                                r = sess.get(mirror_url, timeout=eff_timeout, headers=req_headers)
                                if r.status_code == 200:
                                    if encoding:
                                        r.encoding = encoding
                                    txt = r.text
                                    if txt:
                                        self._put_stale(key, txt)
                                    return txt
                                if r.status_code == 429 or r.status_code >= 500:
                                    probe.mark_error(f"HTTP {r.status_code}")
                                elif r.status_code >= 400:
                                    probe.mark_client_error(f"HTTP {r.status_code}")
                        except Exception:
                            pass
                    logger.warning("http text fast-fail (circuit open) %s: %s", req_url[:80], e)
                    break
                except Exception as e:
                    self.reset_session()
                    if i == n_attempts - 1:
                        logger.warning("http text fetch failed %s: %s", req_url[:80], e)
                    else:
                        self._retry_backoff(i)

            if allow_stale and not client_err_seen:
                stale = self._get_stale(key)
                if stale is not None:
                    logger.warning("http text serving stale cached response for %s", url[:80])
                    return stale
            return None

        return self._run_single_flight(key, _do)

