"""
线程安全 HTTP 客户端基础设施。
统一封装 thread-local requests.Session、trust_env=False（绕开系统代理干扰国内财经源）、
连接池复用、域名级并发限流（HostRateLimiter）以及带退避重试的 JSON / 文本抓取。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)


class HostRateLimiter:
    """
    纯标准库实现的域名级并发信号量 + 最小请求间隔控制，
    防止启动预热或并发扫描期间对腾讯/东财/新浪等财经接口突发高并发触发限流或断连。
    """

    DEFAULT_RULES: Tuple[Tuple[Tuple[str, ...], Tuple[int, float]], ...] = (
        (("qt.gtimg.cn",), (6, 0.04)),
        (("web.ifzq.gtimg.cn",), (4, 0.06)),
        (("gtimg.cn", "finance.qq.com"), (4, 0.06)),
        (("eastmoney.com",), (3, 0.10)),
        (("sina.com.cn", "sinajs.cn"), (4, 0.05)),
        (("10jqka.com.cn",), (2, 0.20)),
    )
    FALLBACK_RULE: Tuple[int, float] = (6, 0.02)

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._semaphores: Dict[str, threading.Semaphore] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._last_ts: Dict[str, float] = {}

    @classmethod
    def _bucket_and_rule(cls, url: str) -> Tuple[str, int, float]:
        host = (urlparse(str(url or "")).hostname or "default").lower()
        for suffixes, (max_conc, min_gap) in cls.DEFAULT_RULES:
            for suf in suffixes:
                if host == suf or host.endswith("." + suf):
                    return suf, max_conc, min_gap
        return host or "default", cls.FALLBACK_RULE[0], cls.FALLBACK_RULE[1]

    def _get_controls(self, url: str) -> Tuple[threading.Semaphore, threading.Lock, str, float]:
        bucket, max_conc, min_gap = self._bucket_and_rule(url)
        with self._guard:
            sem = self._semaphores.get(bucket)
            if sem is None:
                sem = threading.Semaphore(max_conc)
                self._semaphores[bucket] = sem
            lk = self._locks.get(bucket)
            if lk is None:
                lk = threading.Lock()
                self._locks[bucket] = lk
        return sem, lk, bucket, min_gap

    @contextmanager
    def acquire(self, url: str) -> Iterator[None]:
        sem, lk, bucket, min_gap = self._get_controls(url)
        sem.acquire()
        try:
            if min_gap > 0:
                with lk:
                    now = time.monotonic()
                    last = self._last_ts.get(bucket, 0.0)
                    wait_sec = last + min_gap - now
                    if wait_sec > 0:
                        time.sleep(wait_sec)
                    self._last_ts[bucket] = time.monotonic()
            yield
        finally:
            sem.release()


class CircuitOpenError(RuntimeError):
    """外部域名熔断开启时快速失败异常，避免持续重试占满连接池与信号量。"""


class HostCircuitBreaker:
    """线程安全的域名级半开式熔断器（连续失败达到阈值后短时熔断，超时后放行单次探测）。"""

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


class ThreadLocalHttpClient:
    """线程局部隔离的 HTTP 客户端"""

    def __init__(
        self,
        pool_size: int = 12,
        default_timeout: float = 8.0,
        default_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.pool_size = pool_size
        self.default_timeout = default_timeout
        self.default_headers = dict(default_headers or {})
        self._tls = threading.local()

    def get_session(self) -> requests.Session:
        sess = getattr(self._tls, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.trust_env = False
            adapter = HTTPAdapter(pool_connections=self.pool_size, pool_maxsize=self.pool_size)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            if self.default_headers:
                sess.headers.update(self.default_headers)
            self._tls.session = sess
        return sess

    def get_json(
        self,
        url: str,
        timeout: Optional[float] = None,
        attempts: int = 2,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Optional[Any]:
        sess = self.get_session()
        eff_timeout = timeout if timeout is not None else self.default_timeout
        for i in range(max(1, attempts)):
            try:
                client_err_code: Optional[int] = None
                with throttled_request(url) as probe:
                    r = sess.get(url, params=params, timeout=eff_timeout, headers=headers)
                    if r.status_code == 429 or r.status_code >= 500:
                        probe.mark_error(f"HTTP {r.status_code}")
                        raise requests.HTTPError(f"HTTP {r.status_code}")
                    if r.status_code >= 400:
                        probe.mark_client_error(f"HTTP {r.status_code}")
                        client_err_code = r.status_code
                    else:
                        return r.json()
                if client_err_code is not None:
                    logger.warning("http json client error %s: HTTP %s", url[:80], client_err_code)
                    return None
            except CircuitOpenError as e:
                logger.warning("http json fast-fail (circuit open) %s: %s", url[:80], e)
                return None
            except Exception as e:
                if i == attempts - 1:
                    logger.warning("http json fetch failed %s: %s", url[:80], e)
                else:
                    time.sleep(0.25 * (i + 1))
        return None

    def get_text(
        self,
        url: str,
        timeout: Optional[float] = None,
        attempts: int = 2,
        encoding: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[str]:
        sess = self.get_session()
        eff_timeout = timeout if timeout is not None else self.default_timeout
        for i in range(max(1, attempts)):
            try:
                client_err_code: Optional[int] = None
                with throttled_request(url) as probe:
                    r = sess.get(url, timeout=eff_timeout, headers=headers)
                    if r.status_code == 429 or r.status_code >= 500:
                        probe.mark_error(f"HTTP {r.status_code}")
                        raise requests.HTTPError(f"HTTP {r.status_code}")
                    if r.status_code >= 400:
                        probe.mark_client_error(f"HTTP {r.status_code}")
                        client_err_code = r.status_code
                    else:
                        if encoding:
                            r.encoding = encoding
                        return r.text
                if client_err_code is not None:
                    logger.warning("http text client error %s: HTTP %s", url[:80], client_err_code)
                    return None
            except CircuitOpenError as e:
                logger.warning("http text fast-fail (circuit open) %s: %s", url[:80], e)
                return None
            except Exception as e:
                if i == attempts - 1:
                    logger.warning("http text fetch failed %s: %s", url[:80], e)
                else:
                    time.sleep(0.25 * (i + 1))
        return None

