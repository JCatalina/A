"""
线程安全 HTTP 客户端基础设施。
统一封装 thread-local requests.Session、trust_env=False（绕开系统代理干扰国内财经源）、
连接池复用、域名级并发限流（HostRateLimiter）以及带退避重试的 JSON / 文本抓取。
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional, Tuple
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


_HOST_LIMITER = HostRateLimiter()


def get_host_limiter() -> HostRateLimiter:
    return _HOST_LIMITER


@contextmanager
def throttled_request(url: str) -> Iterator[None]:
    """对外部财经 HTTP 请求施加域名级并发与节流保护"""
    with _HOST_LIMITER.acquire(url):
        yield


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
                with throttled_request(url):
                    r = sess.get(url, params=params, timeout=eff_timeout, headers=headers)
                return r.json()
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
                with throttled_request(url):
                    r = sess.get(url, timeout=eff_timeout, headers=headers)
                if encoding:
                    r.encoding = encoding
                return r.text
            except Exception as e:
                if i == attempts - 1:
                    logger.warning("http text fetch failed %s: %s", url[:80], e)
                else:
                    time.sleep(0.25 * (i + 1))
        return None

