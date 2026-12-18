"""
站点登录 / 登出 / 会话状态路由
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import threading
import time
from collections import deque
from typing import Deque, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    revoke_session_token,
    verify_credentials,
    verify_session_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_LOGIN_FAIL_WINDOW_SEC = 300.0
_LOGIN_FAIL_MAX = 10
_LOGIN_FAIL_MAX_TRACKED_IPS = 2000
_login_fail_lock = threading.Lock()
_login_failures: Dict[str, Deque[float]] = {}


_TRUSTED_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_trusted_proxy_ip(host: str) -> bool:
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host.strip())
        return any(addr in net for net in _TRUSTED_PROXY_NETS)
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    direct = (request.client.host if request.client else "") or "local"
    trust_proxy = os.environ.get("APP_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
    if trust_proxy and _is_trusted_proxy_ip(direct):
        xff = request.headers.get("x-forwarded-for") or ""
        if xff:
            hops_raw = os.environ.get("APP_TRUSTED_PROXY_HOPS", "1").strip()
            try:
                hops = max(1, int(hops_raw))
            except ValueError:
                hops = 1
            valid_ips = []
            for p in xff.split(","):
                cand = p.strip()
                if not cand:
                    continue
                try:
                    valid_ips.append(str(ipaddress.ip_address(cand)))
                except ValueError:
                    continue
            if valid_ips:
                idx = len(valid_ips) - 1
                stripped = 0
                while idx > 0 and (stripped < hops - 1 or _is_trusted_proxy_ip(valid_ips[idx])):
                    if stripped >= hops and not _is_trusted_proxy_ip(valid_ips[idx]):
                        break
                    idx -= 1
                    stripped += 1
                return valid_ips[idx]
    return direct


def _prune_ip_locked(ip: str, now_ts: float) -> Deque[float] | None:
    dq = _login_failures.get(ip)
    if not dq:
        _login_failures.pop(ip, None)
        return None
    cutoff = now_ts - _LOGIN_FAIL_WINDOW_SEC
    while dq and dq[0] < cutoff:
        dq.popleft()
    if not dq:
        _login_failures.pop(ip, None)
        return None
    return dq


def _is_rate_limited(ip: str, now_ts: float) -> bool:
    with _login_fail_lock:
        dq = _prune_ip_locked(ip, now_ts)
        return bool(dq and len(dq) >= _LOGIN_FAIL_MAX)


def _record_login_failure(ip: str, now_ts: float) -> None:
    with _login_fail_lock:
        dq = _prune_ip_locked(ip, now_ts)
        if dq is None:
            if len(_login_failures) >= _LOGIN_FAIL_MAX_TRACKED_IPS:
                for k in list(_login_failures.keys())[:256]:
                    _prune_ip_locked(k, now_ts)
                if len(_login_failures) >= _LOGIN_FAIL_MAX_TRACKED_IPS:
                    _login_failures.pop(next(iter(_login_failures)), None)
            dq = deque()
            _login_failures[ip] = dq
        dq.append(now_ts)


def _clear_login_failures(ip: str) -> None:
    with _login_fail_lock:
        _login_failures.pop(ip, None)


class LoginRequest(BaseModel):
    username: str = ""
    password: str = ""


@router.post("/login")
async def login(body: LoginRequest, request: Request):
    ip = _client_ip(request)
    now_ts = time.monotonic()
    if _is_rate_limited(ip, now_ts):
        return JSONResponse(
            status_code=429,
            content={"status": "error", "message": "登录失败次数过多，请 5 分钟后再试"},
        )
    if not verify_credentials(body.username, body.password):
        _record_login_failure(ip, now_ts)
        await asyncio.sleep(0.35)
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "账号或密码不正确"},
        )
    _clear_login_failures(ip)
    token = create_session_token(body.username.strip())
    direct_host = (request.client.host if request.client else "") or ""
    trust_proxy = os.environ.get("APP_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    is_https = (
        request.url.scheme == "https"
        or (trust_proxy and _is_trusted_proxy_ip(direct_host) and fwd_proto == "https")
    )
    resp = JSONResponse(content={"status": "success"})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=is_https,
        samesite="lax",
        path="/",
    )
    return resp


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    revoke_session_token(token)
    resp = JSONResponse(content={"status": "success"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return resp


@router.get("/status")
def auth_status(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return {"authenticated": verify_session_token(token)}

