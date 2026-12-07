"""
第一阶段止血加固回归测试：
1. 全局东八区时区统一（含 from_timestamp_cn，确保 UTC 宿主机下新闻与调度不偏移）；
2. SmartMoneyEngine 使用 ThreadLocalHttpClient 真并发（无全局 _http_lock 串行阻塞）及 10jqka 限流桶；
3. 鉴权环境变量覆盖（APP_AUTH_USER / APP_AUTH_PASS_SALT / APP_AUTH_PASSWORD）与登录 IP 频率限制。
"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.auth import create_session_token, expected_daily_password, verify_credentials, verify_session_token
from core.cn_calendar import from_timestamp_cn
from core.http_client import HostRateLimiter
from routers import auth_router
from smart_money_engine import SmartMoneyEngine


class TestPhase1Hardening(unittest.TestCase):
    def test_from_timestamp_cn_is_timezone_invariant(self):
        # 2026-12-02 04:54:02 UTC == 2026-12-02 12:54:02 Asia/Shanghai
        epoch = 1796187242
        dt_cn = from_timestamp_cn(epoch)
        self.assertEqual(dt_cn.strftime("%Y-%m-%d %H:%M:%S"), "2026-12-02 12:54:02")
        self.assertIsNone(dt_cn.tzinfo)

    def test_host_rate_limiter_has_10jqka_rule(self):
        bucket, max_conc, min_gap = HostRateLimiter._bucket_and_rule("https://data.10jqka.com.cn/funds/hyzjl/")
        self.assertEqual(bucket, "10jqka.com.cn")
        self.assertEqual(max_conc, 2)
        self.assertGreaterEqual(min_gap, 0.15)

    def test_smart_money_engine_uses_thread_local_http_without_global_http_lock(self):
        eng = SmartMoneyEngine()
        self.assertFalse(hasattr(eng, "_http_lock"))
        self.assertTrue(hasattr(eng, "_http"))
        sessions = []
        barrier = threading.Barrier(2)

        def _worker():
            sess = eng._http.get_session()
            sessions.append(sess)
            barrier.wait(timeout=3.0)

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(len(sessions), 2)
        self.assertIsNot(sessions[0], sessions[1])
        self.assertNotEqual(id(sessions[0]), id(sessions[1]))

    def test_auth_env_overrides_and_login_rate_limit(self):
        fixed_dt = datetime(2026, 12, 7, 10, 0, 0)
        with patch.dict(os.environ, {"APP_AUTH_USER": "admin", "APP_AUTH_PASS_SALT": "#S9"}, clear=False):
            self.assertEqual(expected_daily_password(fixed_dt), "20261207admin#S9")
            self.assertTrue(verify_credentials("admin", "20261207admin#S9", now=fixed_dt))
            self.assertFalse(verify_credentials("lwj", "20261207lwj", now=fixed_dt))
            tok = create_session_token("admin", now=fixed_dt)
            self.assertTrue(verify_session_token(tok, now=fixed_dt))

        with patch.dict(os.environ, {"APP_AUTH_PASSWORD": "StrongFixedPassword!2026"}, clear=False):
            self.assertTrue(verify_credentials("lwj", "StrongFixedPassword!2026", now=fixed_dt))
            self.assertFalse(verify_credentials("lwj", "20261207lwj", now=fixed_dt))

        # 验证登录失败限流器
        ip = "198.51.100.42"
        auth_router._clear_login_failures(ip)
        base_ts = time.monotonic()
        for i in range(auth_router._LOGIN_FAIL_MAX):
            self.assertFalse(auth_router._is_rate_limited(ip, base_ts + i))
            auth_router._record_login_failure(ip, base_ts + i)
        self.assertTrue(auth_router._is_rate_limited(ip, base_ts + 20))
        auth_router._clear_login_failures(ip)
        self.assertFalse(auth_router._is_rate_limited(ip, base_ts + 21))

    def test_client_ip_ignores_spoofed_xff_unless_trusted_proxy(self):
        req = MagicMock()
        req.client = MagicMock()
        req.client.host = "8.8.8.8"
        req.headers = {"x-forwarded-for": "198.51.100.77"}
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APP_TRUST_PROXY", None)
            self.assertEqual(auth_router._client_ip(req), "8.8.8.8")

        with patch.dict(os.environ, {"APP_TRUST_PROXY": "1"}, clear=False):
            # 外网直连即使开启 APP_TRUST_PROXY 也不应信任客户端伪造的 XFF
            self.assertEqual(auth_router._client_ip(req), "8.8.8.8")
            # 只有内网/回环反代转发才采纳 XFF
            req.client.host = "127.0.0.1"
            self.assertEqual(auth_router._client_ip(req), "198.51.100.77")


if __name__ == "__main__":
    unittest.main()
