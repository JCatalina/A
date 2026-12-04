"""
站点登录 / 登出 / 会话状态路由
"""
from __future__ import annotations

import asyncio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    verify_credentials,
    verify_session_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = ""
    password: str = ""


@router.post("/login")
async def login(body: LoginRequest):
    if not verify_credentials(body.username, body.password):
        await asyncio.sleep(0.35)
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "账号或密码不正确"},
        )
    token = create_session_token(body.username.strip())
    resp = JSONResponse(content={"status": "success"})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return resp


@router.post("/logout")
def logout():
    resp = JSONResponse(content={"status": "success"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@router.get("/status")
def auth_status(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return {"authenticated": verify_session_token(token)}

