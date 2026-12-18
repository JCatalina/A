"""
站点访问鉴权核心模块：
- 固定账号: lwj
- 动态每日密码: 上海时区 YYYYMMDD + lwj (例如 20261204lwj)
- 会话凭据: HttpOnly HMAC-SHA256 签名 Cookie (sid)，按日自动失效
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from core.atomic_io import atomic_write_text

try:
    from zoneinfo import ZoneInfo
    _SH_TZ = ZoneInfo("Asia/Shanghai")
except Exception:
    _SH_TZ = timezone(timedelta(hours=8))

AUTH_USERNAME = "lwj"
SESSION_COOKIE_NAME = "sid"
SESSION_TTL_SECONDS = 24 * 3600

_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache")
_SECRET_FILE = os.path.join(_CACHE_DIR, ".auth_secret")
_cached_secret: Optional[bytes] = None
_secret_lock = threading.Lock()
_REVOKED_JTI_MAX = 10000
_revoked_jtis: Dict[str, int] = {}
_revoked_lock = threading.Lock()


def _now_shanghai(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(_SH_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=_SH_TZ)
    return now.astimezone(_SH_TZ)


def current_day_str(now: Optional[datetime] = None) -> str:
    return _now_shanghai(now).strftime("%Y%m%d")


def get_auth_username() -> str:
    return os.environ.get("APP_AUTH_USER", "").strip() or AUTH_USERNAME


def is_using_default_weak_password() -> bool:
    """是否处于未配置强密码/盐值的可预测默认每日口令状态。"""
    return not bool(
        os.environ.get("APP_AUTH_PASSWORD", "").strip()
        or os.environ.get("APP_AUTH_PASS_SALT", "").strip()
    )


def expected_daily_password(now: Optional[datetime] = None) -> str:
    fixed = os.environ.get("APP_AUTH_PASSWORD", "").strip()
    if fixed:
        return fixed
    salt = os.environ.get("APP_AUTH_PASS_SALT", "").strip()
    user = get_auth_username()
    return f"{current_day_str(now)}{user}{salt}"


def verify_credentials(username: str, password: str, now: Optional[datetime] = None) -> bool:
    u = (username or "").strip()
    p = (password or "").strip()
    if not u or not p:
        return False
    expected_user = get_auth_username()
    u_ok = hmac.compare_digest(u.encode("utf-8"), expected_user.encode("utf-8"))
    p_ok = hmac.compare_digest(p.encode("utf-8"), expected_daily_password(now).encode("utf-8"))
    return bool(u_ok and p_ok)


def _get_secret() -> bytes:
    global _cached_secret
    env_sec = os.environ.get("APP_AUTH_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    if _cached_secret is not None:
        return _cached_secret
    with _secret_lock:
        if _cached_secret is not None:
            return _cached_secret
        try:
            os.makedirs(_CACHE_DIR, exist_ok=True)
            if os.path.exists(_SECRET_FILE):
                with open(_SECRET_FILE, "r", encoding="utf-8") as fh:
                    raw = fh.read().strip()
                if len(raw) >= 32:
                    _cached_secret = raw.encode("utf-8")
                    return _cached_secret
            raw = secrets.token_hex(32)
            atomic_write_text(_SECRET_FILE, raw, encoding="utf-8", mode=0o600)
            _cached_secret = raw.encode("utf-8")
            return _cached_secret
        except OSError:
            _cached_secret = secrets.token_hex(32).encode("utf-8")
            return _cached_secret


def _sign(payload_b64: str) -> str:
    if not isinstance(payload_b64, str) or not payload_b64.isascii():
        raise ValueError("payload_b64 must be ASCII")
    return hmac.new(_get_secret(), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()


def _prune_revoked_locked(now_ts: int) -> None:
    expired = [k for k, exp_ts in _revoked_jtis.items() if exp_ts <= now_ts]
    for k in expired:
        _revoked_jtis.pop(k, None)
    while len(_revoked_jtis) >= _REVOKED_JTI_MAX:
        oldest_k = min(_revoked_jtis, key=lambda k: _revoked_jtis[k])
        _revoked_jtis.pop(oldest_k, None)


def _decode_verified_payload(token: Optional[str], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    if not isinstance(token, str) or not token or "." not in token or not token.isascii():
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    payload_b64, sig = parts
    if not payload_b64 or not sig or not payload_b64.isascii() or not sig.isascii():
        return None
    try:
        expected_sig = _sign(payload_b64)
        if not hmac.compare_digest(sig, expected_sig):
            return None
        pad = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + pad).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("u") != get_auth_username():
        return None
    dt = _now_shanghai(now)
    if payload.get("day") != dt.strftime("%Y%m%d"):
        return None
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(dt.timestamp()) >= int(exp):
        return None
    return payload


def create_session_token(username: str = AUTH_USERNAME, now: Optional[datetime] = None) -> str:
    dt = _now_shanghai(now)
    payload = {
        "u": username,
        "day": dt.strftime("%Y%m%d"),
        "exp": int(dt.timestamp()) + SESSION_TTL_SECONDS,
        "jti": secrets.token_hex(16),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign(payload_b64)
    return f"{payload_b64}.{sig}"


def revoke_session_token(token: Optional[str], now: Optional[datetime] = None) -> bool:
    """吊销有效会话令牌（按 jti 记录至 exp 过期，防登出后旧 Cookie 被重放）。"""
    payload = _decode_verified_payload(token, now=now)
    if payload is None:
        return False
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        return False
    now_ts = int(_now_shanghai(now).timestamp())
    exp_ts = int(payload["exp"])
    with _revoked_lock:
        _prune_revoked_locked(now_ts)
        _revoked_jtis[jti] = exp_ts
    return True


def verify_session_token(token: Optional[str], now: Optional[datetime] = None) -> bool:
    payload = _decode_verified_payload(token, now=now)
    if payload is None:
        return False
    jti = payload.get("jti")
    if isinstance(jti, str) and jti:
        now_ts = int(_now_shanghai(now).timestamp())
        with _revoked_lock:
            _prune_revoked_locked(now_ts)
            if jti in _revoked_jtis:
                return False
    return True

