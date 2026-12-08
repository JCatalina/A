"""
全 A 点时间（PIT）历史冷回补与停机缺口增量补齐命令行工具

用法示例：
  1) 首次全 A 冷回补（免费免 Token，支持中断后断点续传）：
     python backend/scripts/backfill_pit_history.py --mode cold --start 2020-01-01

  2) 停机多日后增量补齐缺失交易日：
     python backend/scripts/backfill_pit_history.py --mode gap

  3) 查看本地 PIT 库当前覆盖进度与缺失天数：
     python backend/scripts/backfill_pit_history.py --mode status
"""
from __future__ import annotations

import argparse
import json
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from core.pit_baostock import run_cold_backfill, run_incremental_gap_fill
from core.pit_store import PITStore


def main() -> int:
    parser = argparse.ArgumentParser(description="全 A 点时间（PIT）历史冷回补与增量补缺工具 (BaoStock 免费版)")
    parser.add_argument("--mode", choices=("cold", "gap", "status"), default="gap",
                        help="cold=全A一次性冷回补(断点续传); gap=自动检测并补齐缺失交易日; status=查看本地库状态")
    parser.add_argument("--start", default="2020-01-01", help="冷回补起始日期 YYYY-MM-DD (默认 2020-01-01)")
    parser.add_argument("--end", default=None, help="截止日期 YYYY-MM-DD (默认自动取最近已完成收盘且 BaoStock 已发布的交易日)")
    parser.add_argument("--no-resume", action="store_true", help="忽略历史断点进度强制重拉")
    parser.add_argument("--limit", type=int, default=None, help="仅回补前 N 只标的（调试/抽样测试用）")
    parser.add_argument("--pit-dir", default=None, help="自定义本地 PIT 存储目录（默认 backend/data/pit）")
    args = parser.parse_args()

    store = PITStore(root_dir=args.pit_dir)
    if args.mode == "status":
        print(json.dumps(store.summary(), ensure_ascii=False, indent=2))
        return 0

    def _log(msg: str) -> None:
        print(f"[PIT] {msg}", flush=True)

    if args.mode == "cold":
        res = run_cold_backfill(
            store,
            start_date=args.start,
            end_date=args.end,
            resume=not args.no_resume,
            limit_codes=args.limit,
            progress=_log,
        )
    else:
        res = run_incremental_gap_fill(
            store,
            end_date=args.end,
            progress=_log,
        )

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") in ("ok", "up_to_date") else 1


if __name__ == "__main__":
    raise SystemExit(main())
