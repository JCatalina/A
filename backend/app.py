"""
FastAPI 应用主入口与模块化装配层 (v4.0.0)
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import time
from typing import Any, Dict
from core.auth import SESSION_COOKIE_NAME, is_using_default_weak_password, verify_session_token
from core.cn_calendar import now_cn
from core.http_client import get_http_health_snapshot, request_priority
from core.realtime_hub import realtime_hub
from core.runtime import FRONTEND_DIR, services, start_prewarm_threads
from routers.auth_router import router as auth_router
from routers.intraday_router import router as intraday_router
from routers.macro_router import router as macro_router
from routers.news_router import router as news_router
from routers.report_router import router as report_router
from routers.stock_router import router as stock_router
from routers.stream_router import router as stream_router
from routers.watchlist_router import router as watchlist_router
from scheduler import RefreshScheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("A-Stock-Quant-Server")

# 向后兼容别名引用
data_fetcher = services.data_fetcher
factor_engine = services.factor_engine
scanner_engine = services.scanner_engine
index_engine = services.index_engine
us_index_engine = services.us_index_engine
ice_engine = services.ice_engine
news_engine = services.news_engine
market_report = services.market_report
intraday_engine = services.intraday_engine
prediction_journal = services.prediction_journal
resonance_engine = services.resonance_engine
rebound_picks_engine = services.rebound_picks_engine
volume_pulse_engine = services.volume_pulse_engine
volume_surge_engine = services.volume_surge_engine
bottom_signal_engine = services.bottom_signal_engine


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bind_host = os.environ.get("APP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    allow_weak = os.environ.get("APP_ALLOW_WEAK_PASSWORD", "").strip().lower() in ("1", "true", "yes", "on")
    if bind_host not in ("127.0.0.1", "localhost", "::1") and is_using_default_weak_password():
        if not allow_weak:
            raise RuntimeError(
                f"Refusing to start on non-loopback APP_HOST={bind_host} with default predictable password. "
                "Please set APP_AUTH_PASSWORD or APP_AUTH_PASS_SALT (or APP_ALLOW_WEAK_PASSWORD=1 for isolated dev)."
            )
        logger.warning(
            "SECURITY WARNING: APP_HOST=%s is non-loopback while APP_ALLOW_WEAK_PASSWORD is enabled!",
            bind_host,
        )
    start_prewarm_threads(services)
    _scheduler = RefreshScheduler(
        services.data_fetcher,
        services.scanner_engine,
        services.index_engine,
        services.ice_engine,
        services.factor_engine,
        services.news_engine,
        services.market_report,
        intraday_engine=services.intraday_engine,
        prediction_journal=services.prediction_journal,
        resonance_engine=services.resonance_engine,
        rebound_picks_engine=services.rebound_picks_engine,
        volume_pulse_engine=services.volume_pulse_engine,
        atlas_picker_engine=services.atlas_picker_engine,
        bottom_signal_engine=services.bottom_signal_engine,
        smart_money_engine=services.smart_money_engine,
        signal_journal=services.signal_journal,
        global_style_engine=services.global_style_engine,
        volume_surge_engine=services.volume_surge_engine,
    )
    realtime_hub.reopen()
    _scheduler.start()
    yield
    _scheduler.stop()
    realtime_hub.close_all()


app = FastAPI(
    title="A股规则筛选技术指标与多维支撑压力位量化分析系统",
    version="4.10.0",
    lifespan=lifespan,
)

# 允许跨域 (allow_origins=["*"] 与 credentials 不兼容，本地单机部署关闭凭证)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(macro_router)
app.include_router(stock_router)
app.include_router(news_router)
app.include_router(report_router)
app.include_router(intraday_router)
app.include_router(watchlist_router)
app.include_router(stream_router)

_STARTED_AT = time.monotonic()
_PUBLIC_PATHS = {"/login", "/api/auth/login", "/api/auth/logout", "/api/auth/status", "/api/health", "/favicon.ico"}


@app.get("/api/health", tags=["system"])
def health_check():
    """免鉴权最小探针（供 Docker HEALTHCHECK），不泄露版本号、时间与上游细节"""
    http_health = get_http_health_snapshot()
    degraded = [k for k, v in http_health.items() if v.get("status") != "healthy"]
    return {"status": "degraded" if degraded else "ok"}


@app.get("/api/health/detail", tags=["system"])
def health_detail():
    """受鉴权保护的系统健康详情与外部数据源连通率看板"""
    http_health = get_http_health_snapshot()
    degraded = [k for k, v in http_health.items() if v.get("status") != "healthy"]
    return {
        "status": "degraded" if degraded else "ok",
        "version": app.version,
        "cn_time": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "uptime_seconds": round(time.monotonic() - _STARTED_AT, 1),
        "degraded_sources": degraded,
        "http_health": http_health,
    }


@app.get("/api/health/datasources", tags=["system"])
def health_datasources():
    """受鉴权保护的数据源全景健康看板（本地 PITStore、因子面板新鲜度、可插拔通道与子域名熔断状态）"""
    http_health = get_http_health_snapshot()
    degraded = [k for k, v in http_health.items() if v.get("status") != "healthy"]

    pit_info: Dict[str, Any] = {"initialized": False}
    try:
        from core.pit_store import get_default_pit_store
        pit_info = get_default_pit_store().summary()
    except Exception as e:
        pit_info = {"initialized": False, "error": str(e)[:120]}

    panel_info: Dict[str, Any] = {"loaded": False}
    try:
        fe = getattr(services, "factor_engine", None)
        if fe is not None and fe.panel is not None and len(fe.panel.dates) > 0:
            panel_info = {
                "loaded": True,
                "codes": len(fe.panel.codes),
                "days": len(fe.panel.dates),
                "date_to": str(fe.panel.dates[-1]),
                "source": (fe.panel.meta or {}).get("source", "unknown"),
                "is_fresh": bool(fe.panel_is_fresh()),
            }
    except Exception as e:
        panel_info = {"loaded": False, "error": str(e)[:120]}

    providers_info: Dict[str, Any] = {}
    try:
        from core.providers import get_provider_registry
        providers_info = get_provider_registry().status_snapshot()
    except Exception as e:
        providers_info = {"error": str(e)[:120]}

    return {
        "status": "degraded" if degraded else "ok",
        "cn_time": now_cn().strftime("%Y-%m-%d %H:%M:%S"),
        "pit_store": pit_info,
        "factor_panel": panel_info,
        "providers": providers_info,
        "runtime_tuning": {
            "http_min_gap_scale": os.getenv("QUANT_HTTP_MIN_GAP_SCALE", "1.0"),
            "http_proxy_configured": bool(os.getenv("QUANT_HTTP_PROXY", "").strip()),
            "trust_env": str(os.getenv("QUANT_TRUST_ENV", "")).strip().lower() in ("1", "true", "yes"),
        },
        "degraded_http_buckets": degraded,
        "http_buckets": http_health,
    }


_PATH_TO_CHANNEL = (
    ("/api/index/resonance", "resonance"),
    ("/api/index/rebound-picks", "rebound_picks"),
    ("/api/index/volume-pulse", "volume_pulse"),
    ("/api/index/bottom-signal", "bottom_signal"),
    ("/api/index/ice", "ice"),
    ("/api/index/analysis", "macro"),
    ("/api/us/", "us_macro"),
    ("/api/intraday/", "intraday"),
    ("/api/market/core-flow", "core_flow"),
    ("/api/market/org-leaderboard", "org_leaderboard"),
    ("/api/atlas/", "atlas"),
    ("/api/screener/volume-surge", "volume_surge"),
    ("/api/screener/", "screener"),
    ("/api/stock/", "stock"),
    ("/api/news/", "news"),
    ("/api/report/review", "review"),
    ("/api/report/focus", "focus"),
    ("/api/prediction/journal", "journal"),
)


@app.middleware("http")
async def auth_gate_middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS" or path in _PUBLIC_PATHS:
        return await call_next(request)
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if verify_session_token(token):
        if path.startswith("/api/"):
            for prefix, ch in _PATH_TO_CHANNEL:
                if path.startswith(prefix):
                    realtime_hub.touch_channel(ch)
                    break
            with request_priority("interactive"):
                response = await call_next(request)
        else:
            response = await call_next(request)
        if path.startswith("/static/") and path.endswith((".js", ".mjs", ".css")):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response
    if path.startswith(("/api/", "/static/", "/docs", "/redoc", "/openapi.json")):
        return JSONResponse(status_code=401, content={"status": "error", "message": "Unauthorized"})
    return RedirectResponse(url="/login", status_code=302)


if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/login")
    def serve_login(request: Request):
        if verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
            return RedirectResponse(url="/", status_code=302)
        return FileResponse(
            os.path.join(FRONTEND_DIR, "login.html"),
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    @app.get("/")
    def serve_index():
        return FileResponse(
            os.path.join(FRONTEND_DIR, "index.html"),
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )


if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("APP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("APP_PORT", "8000"))
    uvicorn.run("app:app", host=host, port=port, reload=False)
