import os
import unittest
from datetime import datetime, timedelta, timezone

from core.auth import (
    AUTH_USERNAME,
    create_session_token,
    current_day_str,
    expected_daily_password,
    verify_credentials,
    verify_session_token,
)


class AuthRegressionsTest(unittest.TestCase):
    def test_daily_password_and_credentials(self):
        tz_sh = timezone(timedelta(hours=8))
        dt = datetime(2026, 12, 4, 11, 20, 0, tzinfo=tz_sh)
        self.assertEqual(current_day_str(dt), "20261204")
        self.assertEqual(expected_daily_password(dt), "20261204lwj")
        self.assertTrue(verify_credentials("lwj", "20261204lwj", now=dt))
        self.assertFalse(verify_credentials("lwj", "20261203lwj", now=dt))
        self.assertFalse(verify_credentials("admin", "20261204lwj", now=dt))
        self.assertFalse(verify_credentials("lwj", "", now=dt))

    def test_session_token_valid_tamper_and_rollover(self):
        tz_sh = timezone(timedelta(hours=8))
        dt_today = datetime(2026, 12, 4, 11, 20, 0, tzinfo=tz_sh)
        dt_next = datetime(2026, 12, 5, 0, 5, 0, tzinfo=tz_sh)

        token = create_session_token(AUTH_USERNAME, now=dt_today)
        self.assertTrue(verify_session_token(token, now=dt_today))

        # 篡改签名必须失效
        tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
        self.assertFalse(verify_session_token(tampered, now=dt_today))

        # 跨日自动失效, 强制使用新日期口令重新登录
        self.assertFalse(verify_session_token(token, now=dt_next))

    def test_login_page_contains_no_system_brand_names(self):
        login_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "frontend",
            "login.html",
        )
        self.assertTrue(os.path.exists(login_path))
        with open(login_path, "r", encoding="utf-8") as fh:
            html = fh.read()
        for forbidden in ("A-QUANT", "MASTER", "量化", "A股", "股票", "选股"):
            self.assertNotIn(forbidden, html)
        self.assertIn("/api/auth/login", html)


if __name__ == "__main__":
    unittest.main()

