"""
中国 A 股交易日历与东八区 (Asia/Shanghai) 时区工具

统一全系统交易时点、盘后截断与法定节假日休市判断，消除宿主机本地时区偏差与空节假日集合问题。
"""
from __future__ import annotations

import os
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Optional

SH_TZ = timezone(timedelta(hours=8))

# 2024 ~ 2027 年沪深交易所主要法定节假日休市工作日 (周一至周五; 调休周末本身已是休市)
_BUILTIN_CN_HOLIDAYS = {
    # 2024
    "2024-01-01",
    "2024-02-09", "2024-02-12", "2024-02-13", "2024-02-14", "2024-02-15", "2024-02-16",
    "2024-04-04", "2024-04-05",
    "2024-05-01", "2024-05-02", "2024-05-03",
    "2024-06-10",
    "2024-09-16", "2024-09-17",
    "2024-10-01", "2024-10-02", "2024-10-03", "2024-10-04", "2024-10-07",
    # 2025
    "2025-01-01",
    "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04",
    "2025-04-04",
    "2025-05-01", "2025-05-02", "2025-05-05",
    "2025-06-02",
    "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-06", "2025-10-07", "2025-10-08",
    # 2026
    "2026-01-01", "2026-01-02",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-23",
    "2026-04-06",
    "2026-05-01", "2026-05-04", "2026-05-05",
    "2026-06-19",
    "2026-09-25",
    "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    # 2027
    "2027-01-01",
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
    "2027-04-05",
    "2027-05-03", "2027-05-04", "2027-05-05",
    "2027-06-09",
    "2027-09-15",
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
}


def _build_holidays() -> frozenset[str]:
    extra_raw = str(os.environ.get("CN_EXTRA_HOLIDAYS", "") or "").strip()
    extra = {x.strip()[:10] for x in extra_raw.split(",") if x.strip()}
    return frozenset(_BUILTIN_CN_HOLIDAYS | extra)


CN_HOLIDAYS: frozenset[str] = _build_holidays()


def to_cn_naive(dt: Optional[datetime] = None) -> datetime:
    """将任意时刻规整为东八区北京时间 naive datetime；dt 为 None 时取当前北京时间。"""
    if dt is None:
        return datetime.now(SH_TZ).replace(tzinfo=None)
    if dt.tzinfo is not None:
        return dt.astimezone(SH_TZ).replace(tzinfo=None)
    return dt


def now_cn() -> datetime:
    """获取当前东八区北京时间 naive datetime（不受宿主机本地时区影响）。"""
    return to_cn_naive(None)


def from_timestamp_cn(ts: float) -> datetime:
    """将 Unix 时间戳统一转换为东八区北京时间 naive datetime（不受宿主机时区影响）。"""
    return datetime.fromtimestamp(float(ts), tz=SH_TZ).replace(tzinfo=None)


def is_cn_trading_day(d: date) -> bool:
    """判断日期是否为中国 A 股正常交易日（非周末且非内置/扩展节假日）。"""
    return d.weekday() < 5 and d.isoformat() not in CN_HOLIDAYS


def latest_completed_cn_trade_date(
    now: Optional[datetime] = None,
    cutoff_time: dtime = dtime(15, 15),
) -> str:
    """估算最近一个已完成收盘的 A 股交易日（按北京时间并自动跳过周末与法定节假日）。"""
    cur = to_cn_naive(now)
    d = cur.date()
    if is_cn_trading_day(d) and cur.time() >= cutoff_time:
        return d.isoformat()
    for _ in range(20):
        d = d - timedelta(days=1)
        if is_cn_trading_day(d):
            return d.isoformat()
    return d.isoformat()

