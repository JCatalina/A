"""个股检索、单股多维量化分析、全市场策略扫描、横截面因子模型与点时间评估报告路由"""
from __future__ import annotations

import json
import os
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Query
from fastapi.responses import JSONResponse

from core.runtime import EVAL_DIR, services
from data_fetcher import is_placeholder_stock_name

router = APIRouter(tags=["stock"])

StrategyName = Literal["ALL", "SUPPORT_PULLBACK", "BREAKOUT_PRESSURE", "MAIN_WAVE_TREND", "OVERSOLD_DIVERGENCE", "VOLUME_SURGE"]
_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
_CODE_PATTERN = r"^[A-Za-z0-9.]{4,12}$"


@router.get("/api/stock/list")
def get_stocks(query: Optional[str] = Query(None, description="搜索关键词：代码/名称")):
    """获取或搜索股票列表"""
    stocks = services.data_fetcher.get_stock_list()
    if query:
        q = query.strip().upper()
        stocks = [
            s for s in stocks
            if q in s["code"] or q in s["name"] or q in s["industry"]
        ]
    return {"status": "success", "total": len(stocks), "data": stocks[:60]}


@router.get("/api/stock/analysis")
def get_stock_analysis(
    code: str = Query(..., pattern=_CODE_PATTERN, description="股票代码，如 600519 或 000001"),
    period: Literal["daily", "weekly"] = Query("daily", description="K线周期: daily 或 weekly"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间截断回放）"),
):
    """获取指定股票的完整多维指标、支撑/压力带与量化交易计划"""
    result = services.scanner_engine.analyze_single_stock(code, period=period, asof_date=date)
    if not result:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"未找到股票 {code} 的行情数据或K线数据不足"})
    if is_placeholder_stock_name(result.get("name"), code):
        try:
            resolved = services.data_fetcher.resolve_stock_name(code)
            if resolved and not is_placeholder_stock_name(resolved, code):
                result["name"] = resolved
        except Exception:
            pass
    try:
        result["atlas_context"] = services.atlas_picker_engine.lookup_stock_atlas_context(code, target_date=date)
    except Exception:
        result["atlas_context"] = None
    return {"status": "success", "data": result}


@router.get("/api/stock/intraday-t")
def get_stock_intraday_t(
    code: str = Query(..., pattern=_CODE_PATTERN, description="股票代码，如 300394 或 600519"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（支持近5日1m与近22日5m历史分时）"),
    force: bool = Query(False, description="跳过短缓存强制刷新"),
):
    """获取指定股票的分时做T(T+0)买卖点、VWAP乖离通道与大盘联动诊断"""
    data = services.intraday_t_engine.analyze(code, target_date=date, force=force)
    if isinstance(data, dict) and is_placeholder_stock_name(data.get("name"), code):
        try:
            resolved = services.data_fetcher.resolve_stock_name(code)
            if resolved and not is_placeholder_stock_name(resolved, code):
                data["name"] = resolved
        except Exception:
            pass
    return {"status": "success", "data": data}


@router.get("/api/stock/smart-money")
def get_stock_smart_money(
    code: str = Query(..., pattern=_CODE_PATTERN, description="股票代码，如 600519 或 300750"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（严格点时间截断）"),
    force: bool = Query(False, description="跳过短缓存强制刷新"),
):
    """获取个股四维机构资金建仓/出逃预警分析（分档大单流 + 量价结构 + 龙虎榜机构 + 大宗交易）"""
    data = services.smart_money_engine.analyze_stock(code, asof_date=date, force=force)
    return {"status": "success", "data": data}


@router.get("/api/market/org-leaderboard")
def get_market_org_leaderboard(
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（默认取最新可用交易日）"),
    force: bool = Query(False, description="跳过短缓存强制刷新"),
):
    """获取全市场每日龙虎榜「机构专用」席位净买入 TOP10 vs 净卖出 TOP10"""
    data = services.smart_money_engine.get_market_org_leaderboard(target_date=date, force=force)
    return {"status": "success", "data": data}


@router.get("/api/market/core-flow")
def get_market_core_flow(
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（默认取最新可用交易日）"),
    limit: int = Query(240, ge=40, le=240, description="核心活跃股统计样本数（默认240）"),
    force: bool = Query(False, description="跳过短缓存强制刷新"),
):
    """获取全 A 核心成交主战场股票分档主力资金流汇总（含同花顺90行业全A主口径与东财历史融合）"""
    data = services.smart_money_engine.get_market_core_flow(target_date=date, limit=limit, force=force)
    return {"status": "success", "data": data}


@router.get("/api/market/flow-history")
def get_market_flow_history(
    days: int = Query(60, ge=1, le=500, description="返回最近 N 个已存档交易日（默认60）"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史截止日 YYYY-MM-DD"),
):
    """获取盘后永久锁定存档的全A每日资金流入流出历史台账"""
    rows = services.smart_money_engine.get_ths_flow_history(days=days, asof_date=date)
    return {"status": "success", "total": len(rows), "data": rows}


@router.post("/api/market/sync-em-history")
def sync_eastmoney_history():
    """手动触发补拉东方财富近60日沪深大盘历史资金净流入（成功即永久落盘）"""
    res = services.smart_money_engine.sync_eastmoney_market_history(force=True)
    return {"status": "success", "data": res}


@router.post("/api/screener/run")
def trigger_screener(
    background_tasks: BackgroundTasks,
    strategy: StrategyName = Query("ALL", description="策略类别: ALL, SUPPORT_PULLBACK, BREAKOUT_PRESSURE, MAIN_WAVE_TREND, OVERSOLD_DIVERGENCE, VOLUME_SURGE"),
    limit: int = Query(120, ge=1, le=500, description="扫描股票数量 (1~500)"),
):
    """启动后台全市场/活跃池批量扫描选股"""
    if services.scanner_engine.is_scanning:
        return {"status": "running", "message": "已有扫描任务正在执行中", "progress": services.scanner_engine.scan_progress}
    background_tasks.add_task(services.scanner_engine.scan_market, strategy, limit)
    return {"status": "started", "message": f"已启动策略 {strategy} 的全市场扫描任务", "progress": 0}


@router.get("/api/screener/status")
def get_screener_status():
    """获取当前扫描进度状态"""
    return {
        "status": "success",
        "is_scanning": services.scanner_engine.is_scanning,
        "progress": services.scanner_engine.scan_progress,
    }


@router.get("/api/screener/results")
def get_screener_results(strategy: StrategyName = Query("ALL")):
    """
    获取最新选股结果。
    联动约定：扫描结果只存于 last_results["ALL"]（全量命中），本接口按策略实时过滤，
    保证"全部/单策略"各视图与最新一次扫描严格一致；无任何结果时填充演示数据(带 is_demo 标记)。
    """
    all_res = services.scanner_engine.last_results.get("ALL", [])
    if not all_res:
        all_res = services.scanner_engine.ensure_demo_results()

    if strategy == "ALL":
        res = all_res
    else:
        res = [r for r in all_res if strategy in r.get("matched_strategies", [])]

    return {
        "status": "success",
        "strategy": strategy,
        "total": len(res),
        "data": res,
    }


@router.get("/api/screener/volume-surge")
def get_volume_surge_picks(
    multiplier: float = Query(2.0, ge=1.1, le=20.0, description="放量倍数下限 (如 2.0 代表 ≥2倍)"),
    recent_days: int = Query(1, ge=1, le=10, description="观察窗口天数: 1=今日单日, 2/3/5/10=近M日均量"),
    baseline: Literal["prev_1d", "ma5", "ma10", "ma20", "ma60", "max20"] = Query("ma5", description="历史对比基准(严格不含观察窗口)"),
    mode: Literal["bullish_surge", "low_accum", "breakout_surge", "all_anomaly"] = Query("bullish_surge", description="量价形态模式"),
    stage: Literal["ALL", "early", "mid", "late", "divergence"] = Query("ALL", description="阶段过滤: ALL/early/mid/late/divergence"),
    min_amount_yi: float = Query(3.0, ge=0.0, le=200.0, description="最低成交额(亿元)"),
    use_projected: bool = Query(True, description="盘中是否按A股去U型交易进度折算全日量"),
    exclude_limit_up: bool = Query(True, description="是否排除已涨停封死标的"),
    sort_by: Literal["surge_ratio", "score", "amount_yi", "change_pct", "streak_days"] = Query("surge_ratio", description="排序字段"),
    limit: int = Query(80, ge=10, le=200, description="最多返回条数"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间截断回放）"),
    force: bool = Query(False, description="是否跳过短缓存强制刷新实时行情与扫描"),
):
    """异常放量突击选股与起涨点/中期/后期量价阶段判定"""
    data = services.volume_surge_engine.scan(
        multiplier=multiplier,
        recent_days=recent_days,
        baseline=baseline,
        mode=mode,
        stage=stage,
        min_amount_yi=min_amount_yi,
        use_projected=use_projected,
        exclude_limit_up=exclude_limit_up,
        target_date=date,
        sort_by=sort_by,
        limit=limit,
        force=force,
    )
    return {"status": "success", "data": data}


@router.get("/api/screener/volume-surge/backtest")
def get_volume_surge_backtest(
    multiplier: float = Query(2.0, ge=1.1, le=20.0),
    recent_days: int = Query(1, ge=1, le=10),
    baseline: Literal["prev_1d", "ma5", "ma10", "ma20", "ma60", "max20"] = Query("ma5"),
    mode: Literal["bullish_surge", "low_accum", "breakout_surge", "all_anomaly"] = Query("bullish_surge"),
    min_amount_yi: float = Query(3.0, ge=0.0, le=200.0),
    exclude_limit_up: bool = Query(True),
):
    """异常放量突击策略 · 参数化 Point-in-Time 历史统计体检（含起涨点/中期/后期对比）"""
    data = services.volume_surge_engine.run_backtest(
        multiplier=multiplier,
        recent_days=recent_days,
        baseline=baseline,
        mode=mode,
        min_amount_yi=min_amount_yi,
        exclude_limit_up=exclude_limit_up,
    )
    return {"status": "success", "data": data}


@router.get("/api/factor/latest")
def get_factor_model_report(top: int = Query(30, ge=0, le=200, description="附带综合分位最高的前 N 只")):
    """横截面因子模型的走前评估报告 (factor_engine) + 最新截面综合分位最高的标的"""
    if not services.factor_engine.report:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "因子模型尚未构建 (启动后后台构建约 1~2 分钟, 或执行 python run_factor_eval.py)"},
        )
    return {
        "status": "success",
        "data": {
            "report": services.factor_engine.report,
            "top": services.factor_engine.top_table(top),
            "asof_date": services.factor_engine._asof,
        },
    }


@router.get("/api/signals/journal")
def get_signal_journal(
    module: Optional[str] = Query(None, description="可选模块过滤（如 atlas / smart_money / bottom）"),
    days: int = Query(60, ge=1, le=365, description="统计窗口天数"),
    limit: int = Query(100, ge=1, le=500, description="返回明细条数"),
):
    """获取统一信号验证台账（含各模块 T+1/T+3/T+5 胜率与均收益统计）"""
    summary = services.signal_journal.get_summary(module=module, days=days)
    items = services.signal_journal.list_signals(module=module, limit=limit)
    return {"status": "success", "summary": summary, "total": len(items), "data": items}


@router.post("/api/signals/verify")
def verify_signal_journal(
    max_items: int = Query(200, ge=1, le=500, description="单次最大核验条数"),
):
    """手动触发历史信号 T+1/T+3/T+5 收益与最大回撤回填核验"""
    res = services.signal_journal.verify_pending(
        lambda code: services.data_fetcher.get_kline(code, period="daily", count=60),
        max_items=max_items,
    )
    return {"status": "success", "data": res}


@router.get("/api/eval/latest")
def get_latest_eval():
    """读取最近一次点时间评估报告 (由 `python run_eval.py` 离线生成)"""
    path = os.path.join(EVAL_DIR, "latest.json")
    if not os.path.exists(path):
        return JSONResponse(status_code=404, content={"status": "error", "message": "尚无评估报告，请在 backend 目录执行 python run_eval.py"})
    with open(path, "r", encoding="utf-8") as fh:
        return {"status": "success", "data": json.load(fh)}

