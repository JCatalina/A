"""金融消息面聚合与 AI/规则通俗解读路由"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Query
from fastapi.responses import JSONResponse

from core.runtime import services

router = APIRouter(tags=["news"])


@router.get("/api/news/feed")
def get_news_feed(
    region: Literal["all", "cn", "foreign"] = Query("all", description="事件主体地区: all / cn(中国) / foreign(外国)"),
    source: Optional[str] = Query(None, description="来源: cls / reuters_live / investing_cn / yahoo_sg / em_live / sina_live / wscn_live / wscn / eastmoney / jin10 / reuters / cnbc / ft"),
    limit: int = Query(40, ge=1, le=200, description="返回条数"),
    offset: int = Query(0, ge=0, description="分页偏移量"),
    q: Optional[str] = Query(None, description="标题/摘要关键词过滤"),
    min_importance: int = Query(0, ge=0, le=100, description="最低重要度 (30=一般 55=重要 75=重大)"),
    category: Optional[str] = Query(None, description="事件类别: monetary / macro / geo / trade / commodity / property ..."),
    sort: Literal["time", "importance"] = Query("time", description="排序: time / importance"),
    sector: Optional[str] = Query(None, description="只看利好或利空涉及该板块的消息, 如 石油石化"),
):
    """聚合权威财经新闻, 每条附带通俗解读 (大白话 / 三市场方向 / 利好利空板块 / 传导链 / 后续观察)"""
    return services.news_engine.list_news(
        region=region,
        source=source,
        limit=limit,
        offset=offset,
        q=q,
        min_importance=min_importance,
        category=category,
        sort=sort,
        sector=sector,
    )


@router.get("/api/news/digest")
def get_news_digest(
    hours: int = Query(12, ge=1, le=48, description="统计窗口 (小时)"),
    region: Literal["all", "cn", "foreign"] = Query("all"),
):
    """消息面速览: 情绪冷暖、利好/利空板块热度、重点事件 (规则统计, 非涨跌预测)"""
    return services.news_engine.digest(hours=hours, region=region)


@router.post("/api/news/refresh")
def refresh_news_feed(background_tasks: BackgroundTasks, force: bool = Query(True)):
    """手动触发消息面刷新 (后台执行, 立即返回当前缓存状态)"""
    background_tasks.add_task(services.news_engine.refresh, force)
    return {"status": "started", "message": "已启动消息面刷新"}


@router.get("/api/news/item/{news_id}")
def get_news_item(news_id: str):
    """单条新闻详情 (含解读)"""
    item = services.news_engine.get_item(news_id)
    if not item:
        return JSONResponse(status_code=404, content={"status": "error", "message": "未找到该新闻"})
    return {"status": "success", "data": item}


@router.post("/api/news/item/{news_id}/reinterpret")
def reinterpret_news_item(news_id: str, use_llm: bool = Query(True, description="若配置了 API Key 则强制重新调用大模型")):
    """对单条新闻重新生成解读 (未配置大模型时按最新规则重算)"""
    item = services.news_engine.reinterpret(news_id, use_llm=use_llm)
    if not item:
        return JSONResponse(status_code=404, content={"status": "error", "message": "未找到该新闻"})
    return {"status": "success", "data": item}

