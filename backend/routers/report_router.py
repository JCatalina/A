"""A股复盘日报 / 明日重点晨报 / 次日预判验证与归因台账路由"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.runtime import services

logger = logging.getLogger("A-Stock-Quant-Server")

router = APIRouter(tags=["report"])


@router.get("/api/report/review")
def get_market_review(date: Optional[str] = Query(None, description="交易日 YYYY-MM-DD, 缺省取最近完整收盘日")):
    """A股多维数据统计日报: 市场概览/情绪/北向/申万/估值/恐贪/两融/平均股价"""
    try:
        data = services.market_report.build_review(date)
        return {"status": "success", "data": data}
    except Exception as e:
        logger.exception("review report failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.get("/api/report/focus")
def get_market_focus():
    """次日(或今日盘前)重点关注晨报: 全球定调 / A股盘面 / 核心板块龙头 / 盯盘要点"""
    try:
        data = services.market_report.build_focus()
        return {"status": "success", "data": data}
    except Exception as e:
        logger.exception("focus report failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.get("/api/report/dates")
def get_report_dates():
    """已落盘的复盘/晨报/涨跌家数存档日期列表"""
    try:
        cal = services.market_report.resolve_dates()
        return {
            "status": "success",
            "data": {
                "calendar": {k: cal[k] for k in ("base", "prev", "focus", "focus_word", "today")},
                "archived": services.market_report.archived_dates(),
            },
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.post("/api/report/archive-snapshot")
def archive_market_snapshot(force: bool = Query(False)):
    """手动触发全A涨跌家数/平均股价存档 (收盘后调度器也会自动执行)"""
    try:
        snap = services.market_report.archive_snapshot(force=force)
        if not snap:
            return {"status": "skipped", "message": "未到收盘或抓取失败"}
        return {"status": "success", "data": snap}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.get("/api/prediction/journal")
def get_prediction_journal():
    """获取预判台账、次日验证对比记录与累计命中率统计"""
    try:
        data = services.prediction_journal.sync_and_verify_all()
        return {"status": "success", "data": data}
    except Exception as e:
        logger.exception("prediction journal failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.post("/api/prediction/generate")
def generate_next_prediction(force: bool = Query(True)):
    """手动生成/刷新下一交易日(或今日盘前)预判"""
    try:
        item = services.prediction_journal.generate_prediction(force=force)
        return {"status": "success", "data": item}
    except Exception as e:
        logger.exception("prediction generate failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@router.post("/api/prediction/verify")
def verify_predictions_now():
    """手动触发待验证历史预判的收盘核对与外围/内因归因"""
    try:
        data = services.prediction_journal.sync_and_verify_all()
        return {"status": "success", "data": data}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

