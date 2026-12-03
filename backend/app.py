"""
FastAPI 应用主入口与模块化装配层 (v4.0.0)
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from core.runtime import FRONTEND_DIR, services, start_prewarm_threads
from routers.intraday_router import router as intraday_router
from routers.macro_router import router as macro_router
from routers.news_router import router as news_router
from routers.report_router import router as report_router
from routers.stock_router import router as stock_router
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


@asynccontextmanager
async def lifespan(_app: FastAPI):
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
    )
    _scheduler.start()
    yield
    _scheduler.stop()


app = FastAPI(
    title="A股规则筛选技术指标与多维支撑压力位量化分析系统",
    version="4.1.0",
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

app.include_router(macro_router)
app.include_router(stock_router)
app.include_router(news_router)
app.include_router(report_router)
app.include_router(intraday_router)
app.include_router(watchlist_router)

if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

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
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=False)
