"""A股盘中情绪监控与收盘基线归档路由"""
from __future__ import annotations

import logging

from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.runtime import services

logger = logging.getLogger("A-Stock-Quant-Server")

router = APIRouter(tags=["intraday"])


_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


@router.get("/api/intraday/sentiment")
def get_intraday_sentiment(
    force: bool = Query(False, description="是否跳过短TTL缓存强制拉取实时数据"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="历史复盘交易日 YYYY-MM-DD, 缺省取当前最新交易日"),
):
    """盘中全维度情绪监控、昨日对比、主力主攻方向与6大风控熔断闸门"""
    try:
        data = services.intraday_engine.build_intraday(force=force, target_date=date)
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("intraday sentiment failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.post("/api/intraday/archive")
def archive_intraday_close(force: bool = Query(False)):
    """手动触发当日盘中热点与情绪收盘基线归档 (供次日对比)"""
    try:
        snap = services.intraday_engine.archive_close_snapshot(force=force)
        if not snap:
            return {"status": "skipped", "message": "未到收盘或归档已存在"}
        return {"status": "success", "data": snap}
    except Exception:
        logger.exception("intraday archive failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})

