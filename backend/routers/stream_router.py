"""
实时版本推送（SSE）与前台活跃 Tab 感知路由

- GET /api/stream/updates: 单条 SSE 长连接推送各数据频道新版本事件（零线程池占用）
- POST /api/stream/active-tab: 前端切 Tab 时上报当前工作区，驱动后端按需保活
- GET /api/stream/versions: 轻量快照接口（供调试或不支持 EventSource 的环境兜底）
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from core.realtime_hub import realtime_hub

router = APIRouter(tags=["realtime"])


@router.get("/api/stream/versions")
def get_realtime_versions():
    return {"status": "success", "data": realtime_hub.snapshot_versions()}


@router.post("/api/stream/active-tab")
def report_active_tab(
    tab: str = Query("index", description="当前激活的工作区 Tab 标识"),
    channel: Optional[str] = Query(None, description="可选附加活跃子频道"),
):
    realtime_hub.touch_tab(tab)
    if channel:
        realtime_hub.touch_channel(channel)
    return {"status": "success", "tab": tab}


@router.get("/api/stream/updates")
async def stream_realtime_updates(
    request: Request,
    tab: Optional[str] = Query(None, description="当前所在工作区 Tab"),
    once: bool = Query(False, description="测试模式：推送首帧 hello 后立即结束"),
):
    if tab:
        realtime_hub.touch_tab(tab)

    async def _event_gen():
        sub, queue = realtime_hub.subscribe()
        try:
            hello = realtime_hub.snapshot_versions()
            yield realtime_hub.format_sse("hello", hello)
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if evt is None:
                    break
                yield realtime_hub.format_sse("update", evt)
        except asyncio.CancelledError:
            return
        finally:
            realtime_hub.unsubscribe(sub)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
