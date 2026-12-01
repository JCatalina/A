"""A股盘中情绪监控与收盘基线归档路由"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.runtime import services

logger = logging.getLogger("A-Stock-Quant-Server")

router = APIRouter(tags=["intraday"])


@router.get("/api/intraday/sentiment")
def get_intraday_sentiment(force: bool = Query(False, description="是否跳过短TTL缓存强制拉取实时数据")):
    """盘中全维度情绪监控、昨日对比、主力主攻方向与6大风控熔断闸门"""
    try:
        data = services.intraday_engine.build_intraday(force=force)
        return {"status": "success", "data": data}
    except Exception as e:
        logger.exception("intraday sentiment failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.post("/api/intraday/archive")
def archive_intraday_close(force: bool = Query(False)):
    """手动触发当日盘中热点与情绪收盘基线归档 (供次日对比)"""
    try:
        snap = services.intraday_engine.archive_close_snapshot(force=force)
        if not snap:
            return {"status": "skipped", "message": "未到收盘或归档已存在"}
        return {"status": "success", "data": snap}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

