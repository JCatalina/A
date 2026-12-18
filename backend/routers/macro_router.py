"""大盘多周期研判 / 美股大盘 / 冰点波动率 / 六指数共振 / 反抽主攻选股 / 五指数分时量价脉搏路由"""
from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.runtime import services

logger = logging.getLogger("A-Stock-Quant-Server")

router = APIRouter(tags=["macro"])

CNIndexSymbol = Literal["sh000001", "sz399001", "sz399006", "sh000688"]
USIndexSymbol = Literal["usdji", "usinx", "usixic", "usndx"]
_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


@router.get("/api/index/analysis")
def get_index_macro_analysis(
    symbol: CNIndexSymbol = Query("sh000001", description="指数代码: sh000001, sz399001, sz399006, sh000688"),
    scale: Literal["30", "60", "240", "1200"] = Query("240", description="K线周期: 30, 60, 240, 1200"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间截断回放）"),
):
    """获取大盘指数多周期深度研判数据（含30分/60分/日K/周K、支撑压力、核心结论）"""
    res = services.index_engine.analyze_index_macro(symbol, scale=scale, asof_date=date)
    if not res:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"未获取到指数 {symbol} 的多周期行情数据"})
    return {"status": "success", "data": res}


@router.get("/api/index/ice")
def get_index_ice_rebound(
    symbol: CNIndexSymbol = Query(
        "sh000001", description="指数代码: 每个指数使用各自独立的历史校准表"
    ),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间回放）"),
):
    """大盘冰点反弹概率: 该指数自身历史的分箱校准(近250日相对冰度) + 当日情绪面快照"""
    return services.ice_engine.predict(symbol, asof_date=date)


@router.get("/api/index/resonance")
def get_index_resonance(force: bool = Query(False, description="是否跳过短TTL缓存强制重算")):
    """六指数小周期共振低点博弈引擎 (15m/30m/60m 矩阵 + 假底过滤 + 情绪否决 + 点时间历史回测 + 环境联动)"""
    try:
        data = services.resonance_engine.build(force=force)
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("index resonance failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/index/rebound-picks")
def get_rebound_picks(force: bool = Query(False, description="是否跳过短TTL缓存强制拉取主攻题材与成分股")):
    """反抽主攻题材、三大角色精选标的池及 10 年活跃股点时间历史回测对比"""
    try:
        data = services.rebound_picks_engine.build(force=force)
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("rebound picks failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/index/volume-pulse")
def get_index_volume_pulse(
    force: bool = Query(False, description="是否跳过短TTL缓存强制重算五指数分时量价脉搏"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（优先读取盘后存档，次选5m窗口截断重算）"),
):
    """五指数分时量价脉搏: 去U型同时段中位基线、拉升/下跌带量比与连续波段诊断（上证/深成/创指/科创50/中证1000）"""
    try:
        data = services.volume_pulse_engine.build(force=force, target_date=date)
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("volume pulse failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/index/bottom-signal")
def get_index_bottom_signal(
    force: bool = Query(False, description="是否跳过短TTL缓存强制重算周期底部与点火信号"),
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间截断回放）"),
):
    """周期底部蛛丝马迹与阶梯建仓雷达 (政策底锚定 -> T-1市场底前夜左侧蛛丝马迹 -> T+0突发标志性点火)"""
    try:
        data = services.bottom_signal_engine.build(asof_date=date, force=force)
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("bottom signal failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/us/index/analysis")
def get_us_index_macro_analysis(
    symbol: USIndexSymbol = Query("usdji", description="美股指数: usdji(道指), usinx(标普500), usixic(纳指综合), usndx(纳指100)"),
    scale: Literal["day", "week", "month"] = Query("day", description="K线周期: day(日K), week(周K), month(月K)"),
):
    """
    美股大盘多周期研判 (日K/周K/月K)。
    腾讯美股行情无 30/60 分钟K线接口, 故不提供分时级别; 改为向上取真实月K,
    形成"月线定战略 / 周线定波段 / 日线定节拍"的三周期结构。
    """
    res = services.us_index_engine.analyze_index_macro(symbol, scale=scale)
    if not res:
        return JSONResponse(status_code=404, content={"status": "error", "message": f"未获取到美股指数 {symbol} 的多周期行情数据"})
    return {"status": "success", "data": res}


@router.get("/api/us/market/indices")
def get_us_indices():
    """美股四大核心指数行情条快照"""
    return {"status": "success", "data": services.us_index_engine.get_us_indices()}


@router.get("/api/market/indices")
def get_indices():
    """获取大盘指数数据"""
    indices = services.data_fetcher.get_market_indices()
    return {"status": "success", "data": indices}


@router.get("/api/market/global-style")
def get_global_style_bar(force: bool = Query(False, description="是否跳过短TTL缓存强制拉取")):
    """外围科技联动（韩国KOSPI/纳指期货/纳斯达克）与 A 股成长 vs 防守红利（中证红利/红利低波/中证银行/中证消费）实时对比"""
    try:
        data = services.global_style_engine.get_snapshot(force=force)
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("global style bar failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/atlas/picks")
def get_atlas_picks(
    date: Optional[str] = Query(None, pattern=_DATE_PATTERN, description="可选历史交易日 YYYY-MM-DD（点时间截断复盘）"),
    min_float_yi: float = Query(50.0, ge=0, description="最低流通市值门槛(亿元，默认50)"),
    min_amount_yi: float = Query(5.0, ge=0, description="最低当日成交额门槛(亿元，默认5)"),
    pattern: Literal["ALL", "1-1", "2-2", "REVERSAL", "BREAKOUT", "ACCUM"] = Query("ALL", description="攻击图谱类型筛选"),
    force: bool = Query(False, description="是否跳过短TTL缓存强制重算"),
):
    """共振攻击图谱选股: 大盘转折窗口 × 主攻板块 × 中大盘 1-1/2-2 攻击图谱 × 五维技术指标共振"""
    try:
        data = services.atlas_picker_engine.build(
            force=force,
            target_date=date,
            min_float_yi=min_float_yi,
            min_amount_yi=min_amount_yi,
            pattern=pattern,
        )
        return {"status": "success", "data": data}
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "无效的日期参数"})
    except Exception:
        logger.exception("atlas picks failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})


@router.get("/api/atlas/backtest")
def get_atlas_backtest(force: bool = Query(False, description="是否跳过缓存重算双口径历史统计体检")):
    """图谱战法点时间历史双口径对照体检报告（起爆次日直追 vs 3日内分歧低吸）"""
    try:
        data = services.atlas_picker_engine.get_backtest(force=force)
        return {"status": "success", "data": data}
    except Exception:
        logger.exception("atlas backtest failed")
        return JSONResponse(status_code=500, content={"status": "error", "message": "服务内部异常，请稍后重试"})

