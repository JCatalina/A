"""A股复盘日报 / 明日重点晨报 / 次日预判验证与归因台账路由"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.http_client import request_priority
from core.runtime import services

logger = logging.getLogger("A-Stock-Quant-Server")

router = APIRouter(tags=["report"])

_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
_TRADING_DATES_LOCK = threading.Lock()
_TRADING_DATES_CACHE: Dict[int, Tuple[float, Dict[str, Any]]] = {}
_TRADING_DATES_REFRESHING: set = set()


@router.get("/api/report/review")
def get_market_review(date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="交易日 YYYY-MM-DD, 缺省取最近完整收盘日")):
    """A股多维数据统计日报: 市场概览/情绪/北向/申万/估值/恐贪/两融/平均股价"""
    try:
        data = services.market_report.build_review(date)
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("review report failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/report/focus")
def get_market_focus(date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="历史复盘交易日 YYYY-MM-DD, 缺省取最新前瞻晨报")):
    """次日(或今日盘前)重点关注晨报: 全球定调 / A股盘面 / 核心板块龙头 / 盯盘要点"""
    try:
        data = services.market_report.build_focus(target_date=date)
        try:
            data["atlas_summary"] = services.atlas_picker_engine.get_focus_summary(target_date=date)
        except Exception:
            data["atlas_summary"] = {"available": False}
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("focus report failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


def _compute_trading_dates_payload(limit: int) -> Dict[str, Any]:
    cal = services.market_report.resolve_dates()
    all_dates = list(cal.get("trading_dates") or [])
    recent = list(reversed(all_dates[-limit:]))
    latest_trade = recent[0] if recent else cal.get("base")
    yesterday_trade = recent[1] if len(recent) > 1 else cal.get("prev")

    rep_arch = services.market_report.archived_dates()
    rev_set = set(rep_arch.get("review") or [])
    foc_set = set(rep_arch.get("focus") or [])
    snap_set = set(rep_arch.get("snapshot") or [])

    intra_arch = services.intraday_engine.archived_intraday_dates()
    full_set = set(intra_arch.get("full") or [])
    prev_close_set = set(intra_arch.get("prev_close") or [])
    tl_set = set(intra_arch.get("timeline") or [])

    pulse_set = set(services.volume_pulse_engine.archived_pulse_dates())

    week_cn = "一二三四五六日"
    from datetime import datetime as _dt
    items = []
    for idx, d in enumerate(recent):
        try:
            wd = "周" + week_cn[_dt.strptime(d, "%Y-%m-%d").weekday()]
        except Exception:
            wd = ""
        items.append({
            "date": d,
            "weekday": wd,
            "is_latest": idx == 0,
            "is_yesterday": idx == 1,
            "coverage": {
                "review_archived": d in rev_set,
                "focus_archived": d in foc_set,
                "breadth_snapshot": d in snap_set,
                "intraday_full": d in full_set,
                "intraday_prev_close": d in prev_close_set,
                "intraday_timeline": d in tl_set,
                "pulse_archived": d in pulse_set,
            },
        })

    return {
        "latest": latest_trade,
        "yesterday": yesterday_trade,
        "base_report": cal.get("base"),
        "dates": items,
    }


@router.get("/api/market/trading-dates")
def get_trading_dates(limit: int = Query(30, ge=1, le=90, description="返回最近交易日数量")):
    """统一全局历史交易日历与各模块存档覆盖情况（60s SWR 内存缓存，不阻塞首屏）"""
    try:
        now_ts = time.time()
        with _TRADING_DATES_LOCK:
            hit = _TRADING_DATES_CACHE.get(limit)
            if hit and (now_ts - hit[0]) < 60.0:
                return {"status": "success", "data": hit[1]}
            stale = hit[1] if hit else None
            need_bg = stale is not None and limit not in _TRADING_DATES_REFRESHING
            if need_bg:
                _TRADING_DATES_REFRESHING.add(limit)
        if stale is not None:
            if need_bg:
                def _bg() -> None:
                    try:
                        with request_priority("background"):
                            val = _compute_trading_dates_payload(limit)
                        with _TRADING_DATES_LOCK:
                            _TRADING_DATES_CACHE[limit] = (time.time(), val)
                    except Exception:
                        pass
                    finally:
                        with _TRADING_DATES_LOCK:
                            _TRADING_DATES_REFRESHING.discard(limit)
                threading.Thread(target=_bg, daemon=True, name=f"trading-dates-swr-{limit}").start()
            return {"status": "success", "data": stale}

        data = _compute_trading_dates_payload(limit)
        with _TRADING_DATES_LOCK:
            _TRADING_DATES_CACHE[limit] = (time.time(), data)
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("trading dates failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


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
    except Exception:
        logger.exception("report dates failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.post("/api/report/archive-snapshot")
def archive_market_snapshot(force: bool = Query(False)):
    """手动触发全A涨跌家数/平均股价存档 (收盘后调度器也会自动执行)"""
    try:
        snap = services.market_report.archive_snapshot(force=force)
        if not snap:
            return {"status": "skipped", "message": "未到收盘或抓取失败"}
        return {"status": "success", "data": snap}
    except Exception:
        logger.exception("archive snapshot failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/prediction/journal")
def get_prediction_journal():
    """获取预判台账、次日验证对比记录与累计命中率统计"""
    try:
        data = services.prediction_journal.sync_and_verify_all()
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("prediction journal failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.post("/api/prediction/generate")
def generate_next_prediction(force: bool = Query(True)):
    """手动生成/刷新下一交易日(或今日盘前)预判"""
    try:
        item = services.prediction_journal.generate_prediction(force=force)
        return {"status": "success", "data": item}
    except Exception:
        logger.exception("prediction generate failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.post("/api/prediction/verify")
def verify_predictions_now():
    """手动触发待验证历史预判的收盘核对与外围/内因归因"""
    try:
        data = services.prediction_journal.sync_and_verify_all()
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("prediction verify failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})

