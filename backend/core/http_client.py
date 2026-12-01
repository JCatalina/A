"""
线程安全 HTTP 客户端基础设施。
统一封装 thread-local requests.Session、trust_env=False（绕开系统代理干扰国内财经源）、
连接池复用以及带重试的 JSON / 文本抓取。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)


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
                r = sess.get(url, timeout=eff_timeout, headers=headers)
                if encoding:
                    r.encoding = encoding
                return r.text
            except Exception as e:
                if i == attempts - 1:
                    logger.warning("http text fetch failed %s: %s", url[:80], e)
                else:
                    time.sleep(0.25)
        return None

