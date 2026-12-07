"""
缓存目录生命周期治理工具：
安全清理超过保留期限的按日历史快照文件，同时严格保护永久台账、SQLite 数据库与鉴权密钥。
"""
from __future__ import annotations

import os
import re
from datetime import timedelta
from typing import Dict, Iterable, List, Optional

from core.cn_calendar import now_cn

_DATE_IN_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_PROTECTED_FILES = frozenset({
    ".auth_secret",
    "ths_market_flow_history.json",
    "em_market_flow_history.json",
    "core_pool_history.json",
    "signal_journal.db",
    "watchlist.json",
    "prediction_journal.json",
})
_DEFAULT_SNAPSHOT_SUBDIRS = ("intraday", "atlas_history", "volume_pulse", "market_report")


def prune_expired_snapshots(
    cache_root: str,
    retention_days: int = 180,
    subdirs: Optional[Iterable[str]] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """清理指定缓存子目录中文件名日期早于 retention_days 的过期 JSON 快照"""
    cutoff = (now_cn() - timedelta(days=max(7, int(retention_days)))).strftime("%Y-%m-%d")
    removed: List[str] = []
    kept = 0
    for sub in (subdirs if subdirs is not None else _DEFAULT_SNAPSHOT_SUBDIRS):
        dpath = os.path.join(cache_root, sub)
        if not os.path.isdir(dpath):
            continue
        for fn in sorted(os.listdir(dpath)):
            if fn in _PROTECTED_FILES or not fn.endswith(".json"):
                kept += 1
                continue
            m = _DATE_IN_NAME_RE.search(fn)
            if not m:
                kept += 1
                continue
            fdate = m.group(1)
            if fdate < cutoff:
                full = os.path.join(dpath, fn)
                if not dry_run:
                    try:
                        os.remove(full)
                    except OSError:
                        continue
                removed.append(os.path.join(sub, fn))
            else:
                kept += 1
    return {
        "cutoff_date": cutoff,
        "dry_run": bool(dry_run),
        "removed_count": len(removed),
        "kept_count": kept,
        "removed": removed,
    }
