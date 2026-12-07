"""个人自选盯盘与盘中触线预警 REST 路由"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.runtime import services

router = APIRouter(tags=["watchlist"])


class WatchlistUpsertRequest(BaseModel):
    code: str = Field(..., description="6位股票代码")
    name: Optional[str] = None
    group: Optional[str] = "图谱低吸"
    dip_zone: Optional[List[float]] = None
    defense_price: Optional[float] = None
    target_price: Optional[float] = None
    pattern: Optional[str] = None
    trigger_date: Optional[str] = None
    note: Optional[str] = ""


class WatchlistPatchRequest(BaseModel):
    name: Optional[str] = None
    group: Optional[str] = None
    dip_zone: Optional[List[float]] = None
    defense_price: Optional[float] = None
    target_price: Optional[float] = None
    note: Optional[str] = None


@router.get("/api/watchlist")
def get_watchlist(quotes: bool = Query(True, description="是否合并腾讯实时报价并计算预警状态")):
    data = services.watchlist_engine.list_items(with_quotes=quotes)
    return {"status": "success", "data": data}


@router.post("/api/watchlist")
def add_or_update_watchlist(payload: WatchlistUpsertRequest):
    try:
        item = services.watchlist_engine.upsert_item(payload.model_dump(exclude_unset=True))
        return {"status": "success", "data": item}
    except ValueError as e:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(e)})


@router.patch("/api/watchlist/{code}")
def patch_watchlist_item(code: str, payload: WatchlistPatchRequest):
    patch: Dict[str, Any] = payload.model_dump(exclude_unset=True)
    updated = services.watchlist_engine.update_item(code, patch)
    if not updated:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"未找到自选标的 {code}"})
    return {"status": "success", "data": updated}


@router.delete("/api/watchlist/{code}")
def delete_watchlist_item(code: str):
    ok = services.watchlist_engine.remove_item(code)
    if not ok:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"未找到自选标的 {code}"})
    return {"status": "success", "code": code}

