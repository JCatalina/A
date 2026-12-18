"""
点时间（Point-in-Time, PIT）全 A 历史股票池与量价本地存储底座 (P2)

分层架构：
1. SQLite WAL (`pit_meta.db`):
   - security_master: 证券生命周期（含退市股 ipo/delist 日期）
   - daily_universe_pit: 每日真实可交易成分、ST/停牌/涨跌停/炸板/连板高度、成交额排名、Top240/Top800 标记
   - daily_market_breadth_pit: 基于全 A 日线离线反算的每日市场宽度（涨跌家数、平均股价、涨跌停、炸板、封板率、连板高度、晋级率）
   - pit_backfill_progress: BaoStock 全 A 冷回补断点续传进度表
   - pit_ingest_log: 入库审计日志
2. 按年分区 Parquet (`bars_daily/year=YYYY.parquet`):
   - 全 A 不复权 OHLCV + preclose + 真实成交额 + 换手率 + 独立后复权累计因子 hfq_factor + is_st + tradestatus
   - 原子写盘（tmp + os.replace），支持按年裁剪高速读取与后复权面板拼装。
"""
from __future__ import annotations

import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from core.atomic_io import atomic_replace
from core.cn_calendar import is_cn_trading_day, latest_completed_cn_trade_date, now_cn

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

logger = logging.getLogger(__name__)

DEFAULT_PIT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "pit",
)

BAR_COLUMNS: Tuple[str, ...] = (
    "trade_date",
    "code",
    "open",
    "high",
    "low",
    "close",
    "preclose",
    "volume",
    "amount",
    "turn",
    "hfq_factor",
    "is_st",
    "tradestatus",
)


def _norm_code(code: Any) -> str:
    s = str(code or "").strip().lower()
    for p in ("sh.", "sz.", "bj.", "sh", "sz", "bj"):
        if s.startswith(p) and len(s) >= len(p) + 6:
            s = s[len(p):]
            break
    return s[:6]


def _board_of(code: str) -> str:
    c = _norm_code(code)
    if c.startswith(("688", "689")):
        return "star"
    if c.startswith(("300", "301")):
        return "chinext"
    if c.startswith(("4", "8", "92")):
        return "bse"
    return "main"


def _limit_ratio(code: str, is_st: int, trade_date: str = "") -> float:
    """按板块、ST 与创业板注册制实施日 (2020-08-24) 判定当日涨跌幅限制比例。"""
    c = _norm_code(code)
    if c.startswith(("688", "689")):
        return 0.20
    if c.startswith(("300", "301")):
        if not trade_date or trade_date >= "2020-08-24":
            return 0.20
        return 0.05 if is_st else 0.10
    if c.startswith(("4", "8", "92")):
        return 0.30
    return 0.05 if is_st else 0.10


def _round_half_up_2(val: float) -> float:
    return math.floor(val * 100.0 + 0.5 + 1e-9) / 100.0


class PITStore:
    """线程安全的本地 SQLite WAL + 年度分区 Parquet 点时间存储引擎。"""

    def __init__(self, root_dir: Optional[str] = None) -> None:
        self.root_dir = os.path.abspath(root_dir or os.environ.get("PIT_STORE_DIR", "").strip() or DEFAULT_PIT_DIR)
        self.db_path = os.path.join(self.root_dir, "pit_meta.db")
        self.bars_dir = os.path.join(self.root_dir, "bars_daily")
        self._write_lock = threading.RLock()
        self._initialized = False

    @contextmanager
    def _interprocess_lock(self, timeout: float = 60.0) -> Iterator[None]:
        """线程可重入 + 跨进程文件锁，防止多进程并发读写 Parquet 造成覆盖丢失或权限冲突。"""
        with self._write_lock:
            os.makedirs(self.bars_dir, exist_ok=True)
            lock_path = os.path.join(self.bars_dir, ".pit_bars.lock")
            with open(lock_path, "a+b") as fh:
                deadline = time.monotonic() + max(1.0, float(timeout))
                acquired = False
                while True:
                    try:
                        if _fcntl is not None:
                            _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        elif _msvcrt is not None:
                            fh.seek(0)
                            _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except (OSError, BlockingIOError):
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Acquire PIT Parquet lock timeout after {timeout}s: {lock_path}")
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    if acquired:
                        try:
                            if _fcntl is not None:
                                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                            elif _msvcrt is not None:
                                fh.seek(0)
                                _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
                        except OSError:
                            pass

    def exists(self) -> bool:
        return os.path.exists(self.db_path)

    def _ensure_init(self) -> None:
        if self._initialized and os.path.exists(self.db_path):
            return
        with self._write_lock:
            if self._initialized and os.path.exists(self.db_path):
                return
            os.makedirs(self.bars_dir, exist_ok=True)
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS security_master (
                        code TEXT PRIMARY KEY,
                        name TEXT NOT NULL DEFAULT '',
                        board TEXT NOT NULL DEFAULT 'main',
                        list_date TEXT,
                        delist_date TEXT,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS daily_universe_pit (
                        trade_date TEXT NOT NULL,
                        code TEXT NOT NULL,
                        name TEXT NOT NULL DEFAULT '',
                        is_st INTEGER NOT NULL DEFAULT 0,
                        is_suspended INTEGER NOT NULL DEFAULT 0,
                        is_limit_up INTEGER NOT NULL DEFAULT 0,
                        is_limit_down INTEGER NOT NULL DEFAULT 0,
                        is_broken_limit_up INTEGER NOT NULL DEFAULT 0,
                        lianban_days INTEGER NOT NULL DEFAULT 0,
                        amount_yuan REAL NOT NULL DEFAULT 0.0,
                        turn_pct REAL,
                        close_raw REAL,
                        pct_chg REAL,
                        amount_rank INTEGER,
                        in_top240 INTEGER NOT NULL DEFAULT 0,
                        in_top800 INTEGER NOT NULL DEFAULT 0,
                        source TEXT NOT NULL DEFAULT 'baostock',
                        available_at TEXT NOT NULL,
                        PRIMARY KEY (trade_date, code)
                    );
                    CREATE INDEX IF NOT EXISTS idx_univ_date_rank
                        ON daily_universe_pit (trade_date, amount_rank);
                    CREATE INDEX IF NOT EXISTS idx_univ_date_top800
                        ON daily_universe_pit (trade_date, in_top800);
                    CREATE INDEX IF NOT EXISTS idx_univ_date_top240
                        ON daily_universe_pit (trade_date, in_top240);

                    CREATE TABLE IF NOT EXISTS daily_market_breadth_pit (
                        trade_date TEXT PRIMARY KEY,
                        total_listed INTEGER NOT NULL DEFAULT 0,
                        active_count INTEGER NOT NULL DEFAULT 0,
                        up_count INTEGER NOT NULL DEFAULT 0,
                        down_count INTEGER NOT NULL DEFAULT 0,
                        flat_count INTEGER NOT NULL DEFAULT 0,
                        up_ratio_pct REAL,
                        avg_price REAL,
                        median_pct_chg REAL,
                        total_amount_yi REAL,
                        limit_up_count INTEGER NOT NULL DEFAULT 0,
                        limit_up_20cm_count INTEGER NOT NULL DEFAULT 0,
                        limit_down_count INTEGER NOT NULL DEFAULT 0,
                        broken_limit_up_count INTEGER NOT NULL DEFAULT 0,
                        seal_rate_pct REAL,
                        max_lianban INTEGER NOT NULL DEFAULT 0,
                        promotion_rate_pct REAL,
                        pit_mode TEXT NOT NULL DEFAULT 'strict_pit',
                        source TEXT NOT NULL DEFAULT 'baostock',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS pit_backfill_progress (
                        code TEXT PRIMARY KEY,
                        last_date TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'done',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS pit_ingest_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        trade_date TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        source TEXT NOT NULL,
                        rows_written INTEGER NOT NULL DEFAULT 0,
                        elapsed_sec REAL NOT NULL DEFAULT 0.0,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
                self._initialized = True
            finally:
                conn.close()

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(self.root_dir, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------ 证券主档
    def upsert_securities(self, rows: Sequence[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        self._ensure_init()
        ts = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        params = []
        for r in rows:
            code = _norm_code(r.get("code"))
            if len(code) != 6:
                continue
            params.append((
                code,
                str(r.get("name") or "").strip(),
                str(r.get("board") or _board_of(code)),
                (str(r.get("list_date") or "").strip()[:10] or None),
                (str(r.get("delist_date") or "").strip()[:10] or None),
                ts,
            ))
        if not params:
            return 0
        with self._write_lock:
            conn = self._connect()
            try:
                conn.executemany(
                    """
                    INSERT INTO security_master (code, name, board, list_date, delist_date, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        name = CASE WHEN excluded.name != '' THEN excluded.name ELSE security_master.name END,
                        board = excluded.board,
                        list_date = COALESCE(excluded.list_date, security_master.list_date),
                        delist_date = COALESCE(excluded.delist_date, security_master.delist_date),
                        updated_at = excluded.updated_at
                    """,
                    params,
                )
                conn.commit()
                return len(params)
            finally:
                conn.close()

    def get_security_names(self) -> Dict[str, str]:
        if not self.exists():
            return {}
        conn = self._connect()
        try:
            cur = conn.execute("SELECT code, name FROM security_master")
            return {str(r["code"]): str(r["name"] or r["code"]) for r in cur.fetchall()}
        finally:
            conn.close()

    def list_securities(self, active_on_or_after: Optional[str] = None) -> List[Dict[str, Any]]:
        if not self.exists():
            return []
        conn = self._connect()
        try:
            if active_on_or_after:
                cur = conn.execute(
                    """
                    SELECT code, name, board, list_date, delist_date
                    FROM security_master
                    WHERE delist_date IS NULL OR delist_date = '' OR delist_date >= ?
                    ORDER BY code
                    """,
                    (str(active_on_or_after)[:10],),
                )
            else:
                cur = conn.execute(
                    "SELECT code, name, board, list_date, delist_date FROM security_master ORDER BY code"
                )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    # ------------------------------------------------------------------ 断点续传进度
    def get_backfill_progress(self) -> Dict[str, str]:
        if not self.exists():
            return {}
        conn = self._connect()
        try:
            cur = conn.execute("SELECT code, last_date FROM pit_backfill_progress WHERE status = 'done'")
            return {str(r["code"]): str(r["last_date"]) for r in cur.fetchall()}
        finally:
            conn.close()

    def mark_backfill_done(self, items: Sequence[Tuple[str, str]]) -> None:
        if not items:
            return
        self._ensure_init()
        ts = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        params = [(_norm_code(c), str(d)[:10], "done", ts) for c, d in items if _norm_code(c)]
        with self._write_lock:
            conn = self._connect()
            try:
                conn.executemany(
                    """
                    INSERT INTO pit_backfill_progress (code, last_date, status, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        last_date = CASE WHEN excluded.last_date > pit_backfill_progress.last_date
                                         THEN excluded.last_date ELSE pit_backfill_progress.last_date END,
                        status = excluded.status,
                        updated_at = excluded.updated_at
                    """,
                    params,
                )
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------ Parquet 分区读写
    def _year_parquet_path(self, year: int) -> str:
        return os.path.join(self.bars_dir, f"year={int(year)}.parquet")

    def _list_year_files(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> List[Tuple[int, str]]:
        if not os.path.isdir(self.bars_dir):
            return []
        y_start = int(str(start_date)[:4]) if start_date else 1990
        y_end = int(str(end_date)[:4]) if end_date else 2099
        out: List[Tuple[int, str]] = []
        for fn in sorted(os.listdir(self.bars_dir)):
            if fn.startswith("year=") and fn.endswith(".parquet"):
                try:
                    y = int(fn[5:9])
                except ValueError:
                    continue
                if y_start <= y <= y_end:
                    out.append((y, os.path.join(self.bars_dir, fn)))
        return out

    def upsert_bars_df(self, df: pd.DataFrame) -> int:
        """按年分区原子合并并写入全 A 日线 Parquet（以 (trade_date, code) 去重保留最新）。"""
        if df is None or df.empty:
            return 0
        self._ensure_init()
        work = df.copy()
        work["trade_date"] = work["trade_date"].astype(str).str.slice(0, 10)
        work["code"] = work["code"].map(_norm_code)
        work = work[work["code"].str.len() == 6]
        if work.empty:
            return 0

        for col in ("open", "high", "low", "close", "preclose", "volume", "amount", "turn", "hfq_factor"):
            if col not in work.columns:
                work[col] = 1.0 if col == "hfq_factor" else np.nan
            work[col] = pd.to_numeric(work[col], errors="coerce")
        work["hfq_factor"] = work["hfq_factor"].fillna(1.0)
        work["is_st"] = pd.to_numeric(work.get("is_st", 0), errors="coerce").fillna(0).astype(np.int8)
        work["tradestatus"] = pd.to_numeric(work.get("tradestatus", 1), errors="coerce").fillna(1).astype(np.int8)
        work = work[list(BAR_COLUMNS)].copy()

        years = work["trade_date"].str.slice(0, 4).astype(int)
        total_written = 0
        with self._interprocess_lock():
            for yr, grp in work.groupby(years):
                path = self._year_parquet_path(int(yr))
                if os.path.exists(path):
                    existing = pd.read_parquet(path)
                    merged = pd.concat([existing, grp], ignore_index=True)
                else:
                    merged = grp.copy()
                merged = merged.drop_duplicates(subset=["trade_date", "code"], keep="last")
                merged = merged.sort_values(["trade_date", "code"]).reset_index(drop=True)
                tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp.parquet"
                try:
                    merged.to_parquet(tmp_path, index=False, compression="snappy")
                    atomic_replace(tmp_path, path)
                except BaseException:
                    if os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                    raise
                total_written += len(grp)
        return total_written

    def read_bars(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        codes: Optional[Sequence[str]] = None,
        columns: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        files = self._list_year_files(start_date, end_date)
        if not files:
            return pd.DataFrame(columns=list(columns or BAR_COLUMNS))
        req_cols = list(columns) if columns else None
        if req_cols is not None:
            for key_c in ("trade_date", "code"):
                if key_c not in req_cols:
                    req_cols.insert(0, key_c)
        code_set = {_norm_code(c) for c in codes} if codes else None
        parts: List[pd.DataFrame] = []
        with self._interprocess_lock():
            for _, path in files:
                part = pd.read_parquet(path, columns=req_cols)
                if start_date:
                    part = part[part["trade_date"] >= str(start_date)[:10]]
                if end_date:
                    part = part[part["trade_date"] <= str(end_date)[:10]]
                if code_set is not None:
                    part = part[part["code"].isin(code_set)]
                if not part.empty:
                    parts.append(part)
        if not parts:
            return pd.DataFrame(columns=list(columns or BAR_COLUMNS))
        return pd.concat(parts, ignore_index=True)

    # ------------------------------------------------------------------ 离线反算每日成分与复盘宽度
    def recompute_daily_aggregates(
        self,
        dates: Optional[Sequence[str]] = None,
        source: str = "baostock",
        pit_mode: str = "strict_pit",
    ) -> Dict[str, Any]:
        """
        基于本地全 A 日线 Parquet 离线反算：
        1) daily_universe_pit: 每日真实成交额排名、Top240/Top800、ST/停牌/涨跌停/炸板/连板高度
        2) daily_market_breadth_pit: 涨跌家数、平均股价、涨跌停/20cm/跌停/炸板/封板率/连板高度/晋级率
        """
        t0 = time.monotonic()
        self._ensure_init()
        target_dates = sorted({str(d)[:10] for d in dates if d}) if dates else None

        # 为了准确计算首日的连板高度与晋级率，向前多查 1 个最近已有交易日的连板状态
        prev_lianban: Dict[str, int] = {}
        start_d = target_dates[0] if target_dates else None
        end_d = target_dates[-1] if target_dates else None
        if start_d:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT MAX(trade_date) AS prev_d FROM daily_universe_pit WHERE trade_date < ?",
                    (start_d,),
                ).fetchone()
                prev_d = str(row["prev_d"]) if (row and row["prev_d"]) else None
                if prev_d:
                    cur = conn.execute(
                        "SELECT code, lianban_days FROM daily_universe_pit WHERE trade_date = ? AND lianban_days > 0",
                        (prev_d,),
                    )
                    prev_lianban = {str(r["code"]): int(r["lianban_days"]) for r in cur.fetchall()}
            finally:
                conn.close()

        bars = self.read_bars(start_date=start_d, end_date=end_d)
        if bars.empty:
            return {"days_updated": 0, "universe_rows": 0}
        if target_dates is not None:
            tset = set(target_dates)
            bars = bars[bars["trade_date"].isin(tset)]
            if bars.empty:
                return {"days_updated": 0, "universe_rows": 0}

        name_map = self.get_security_names()
        ts_now = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        univ_rows_all: List[Tuple[Any, ...]] = []
        breadth_rows_all: List[Tuple[Any, ...]] = []
        days_updated = 0

        for d_str, grp in bars.groupby("trade_date", sort=True):
            d_str = str(d_str)[:10]
            days_updated += 1
            avail_at = f"{d_str} 15:05:00"
            total_listed = len(grp)

            # 向量化基础字段
            codes_arr = grp["code"].astype(str).tolist()
            opens = grp["open"].to_numpy(dtype=float)
            highs = grp["high"].to_numpy(dtype=float)
            lows = grp["low"].to_numpy(dtype=float)
            closes = grp["close"].to_numpy(dtype=float)
            precloses = grp["preclose"].to_numpy(dtype=float)
            vols = grp["volume"].to_numpy(dtype=float)
            amts = grp["amount"].to_numpy(dtype=float)
            turns = grp["turn"].to_numpy(dtype=float)
            is_sts = grp["is_st"].to_numpy(dtype=int)
            tstats = grp["tradestatus"].to_numpy(dtype=int)

            # 统计当日有效交易标的的成交额排名（剔除 ST/停牌/北交所，与 factor_engine 800 股池口径一致）
            rank_candidates: List[Tuple[float, int]] = []
            for idx, c in enumerate(codes_arr):
                active = (tstats[idx] == 1) and np.isfinite(vols[idx]) and (vols[idx] > 0) and np.isfinite(closes[idx]) and (closes[idx] > 0)
                amt_v = float(amts[idx]) if np.isfinite(amts[idx]) and amts[idx] > 0 else (
                    float(vols[idx] * closes[idx]) if active else 0.0
                )
                if active and is_sts[idx] == 0 and not c.startswith(("4", "8", "92")):
                    rank_candidates.append((amt_v, idx))
            rank_candidates.sort(key=lambda kv: kv[0], reverse=True)
            rank_by_idx: Dict[int, int] = {idx: rnk for rnk, (_, idx) in enumerate(rank_candidates, start=1)}

            up_cnt = down_cnt = flat_cnt = active_cnt = 0
            lu_cnt = lu20_cnt = ld_cnt = broken_cnt = 0
            max_lb = 0
            active_closes: List[float] = []
            active_pcts: List[float] = []
            total_amt_yuan = 0.0
            curr_lianban: Dict[str, int] = {}
            promoted_cnt = 0
            prev_lu_active_cnt = 0

            for idx, c in enumerate(codes_arr):
                active = (tstats[idx] == 1) and np.isfinite(vols[idx]) and (vols[idx] > 0) and np.isfinite(closes[idx]) and (closes[idx] > 0)
                c_px = float(closes[idx]) if np.isfinite(closes[idx]) else None
                pc_px = float(precloses[idx]) if np.isfinite(precloses[idx]) and precloses[idx] > 0 else None
                h_px = float(highs[idx]) if np.isfinite(highs[idx]) else None
                amt_v = float(amts[idx]) if np.isfinite(amts[idx]) and amts[idx] > 0 else (
                    float(vols[idx] * c_px) if (active and c_px) else 0.0
                )
                turn_v = float(turns[idx]) if np.isfinite(turns[idx]) else None
                pct = ((c_px / pc_px - 1.0) * 100.0) if (active and c_px and pc_px) else None

                is_lu = is_ld = is_broken = 0
                lb = 0
                if active and c_px and pc_px:
                    active_cnt += 1
                    active_closes.append(c_px)
                    active_pcts.append(pct)
                    total_amt_yuan += amt_v
                    if pct > 1e-6:
                        up_cnt += 1
                    elif pct < -1e-6:
                        down_cnt += 1
                    else:
                        flat_cnt += 1

                    lim = _limit_ratio(c, int(is_sts[idx]), d_str)
                    lu_px = _round_half_up_2(pc_px * (1.0 + lim))
                    ld_px = _round_half_up_2(pc_px * (1.0 - lim))
                    if c_px >= lu_px - 0.005:
                        is_lu = 1
                        lu_cnt += 1
                        if lim >= 0.195:
                            lu20_cnt += 1
                        lb = prev_lianban.get(c, 0) + 1
                        curr_lianban[c] = lb
                        if lb > max_lb:
                            max_lb = lb
                    elif c_px <= ld_px + 0.005:
                        is_ld = 1
                        ld_cnt += 1
                    elif h_px is not None and h_px >= lu_px - 0.005:
                        is_broken = 1
                        broken_cnt += 1

                    if prev_lianban.get(c, 0) >= 1:
                        prev_lu_active_cnt += 1
                        if is_lu:
                            promoted_cnt += 1

                rnk = rank_by_idx.get(idx)
                in_240 = 1 if (rnk is not None and rnk <= 240) else 0
                in_800 = 1 if (rnk is not None and rnk <= 800) else 0
                univ_rows_all.append((
                    d_str,
                    c,
                    name_map.get(c, c),
                    int(is_sts[idx]),
                    0 if active else 1,
                    is_lu,
                    is_ld,
                    is_broken,
                    lb,
                    round(amt_v, 2),
                    round(turn_v, 4) if turn_v is not None else None,
                    round(c_px, 4) if c_px is not None else None,
                    round(pct, 4) if pct is not None else None,
                    rnk,
                    in_240,
                    in_800,
                    source,
                    avail_at,
                ))

            up_ratio = round(up_cnt / active_cnt * 100.0, 2) if active_cnt > 0 else None
            avg_px = round(float(np.mean(active_closes)), 2) if active_closes else None
            med_pct = round(float(np.median(active_pcts)), 2) if active_pcts else None
            seal_den = lu_cnt + broken_cnt
            seal_rate = round(lu_cnt / seal_den * 100.0, 1) if seal_den > 0 else None
            promo_rate = round(promoted_cnt / prev_lu_active_cnt * 100.0, 1) if prev_lu_active_cnt > 0 else None

            breadth_rows_all.append((
                d_str,
                total_listed,
                active_cnt,
                up_cnt,
                down_cnt,
                flat_cnt,
                up_ratio,
                avg_px,
                med_pct,
                round(total_amt_yuan / 1e8, 2),
                lu_cnt,
                lu20_cnt,
                ld_cnt,
                broken_cnt,
                seal_rate,
                max_lb,
                promo_rate,
                pit_mode,
                source,
                ts_now,
            ))
            prev_lianban = curr_lianban

        with self._write_lock:
            conn = self._connect()
            try:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_universe_pit (
                        trade_date, code, name, is_st, is_suspended, is_limit_up, is_limit_down,
                        is_broken_limit_up, lianban_days, amount_yuan, turn_pct, close_raw, pct_chg,
                        amount_rank, in_top240, in_top800, source, available_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    univ_rows_all,
                )
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_market_breadth_pit (
                        trade_date, total_listed, active_count, up_count, down_count, flat_count,
                        up_ratio_pct, avg_price, median_pct_chg, total_amount_yi,
                        limit_up_count, limit_up_20cm_count, limit_down_count, broken_limit_up_count,
                        seal_rate_pct, max_lianban, promotion_rate_pct, pit_mode, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    breadth_rows_all,
                )
                last_d = breadth_rows_all[-1][0] if breadth_rows_all else ""
                conn.execute(
                    """
                    INSERT INTO pit_ingest_log (trade_date, mode, source, rows_written, elapsed_sec, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (last_d, pit_mode, source, len(univ_rows_all), round(time.monotonic() - t0, 2), ts_now),
                )
                conn.commit()
            finally:
                conn.close()

        return {
            "days_updated": days_updated,
            "universe_rows": len(univ_rows_all),
            "elapsed_sec": round(time.monotonic() - t0, 2),
        }

    def get_latest_hfq_factors(self, before_date: Optional[str] = None) -> Dict[str, float]:
        """读取本地 Parquet 中每只股票最近一次已知的后复权因子，供增量补缺快速复用。"""
        files = self._list_year_files(end_date=before_date)
        if not files:
            return {}
        # 仅读取最近 2 个可用年度分区即可覆盖绝大多数活跃股（停牌极久者可回退 1.0）
        recent_files = files[-2:]
        parts: List[pd.DataFrame] = []
        cutoff = str(before_date)[:10] if before_date else None
        for _, path in recent_files:
            try:
                part = pd.read_parquet(path, columns=["trade_date", "code", "hfq_factor"])
            except Exception:
                continue
            if cutoff:
                part = part[part["trade_date"] < cutoff]
            if not part.empty:
                parts.append(part)
        if not parts:
            return {}
        df = pd.concat(parts, ignore_index=True)
        df = df.dropna(subset=["hfq_factor"]).sort_values("trade_date")
        last_rows = df.drop_duplicates(subset=["code"], keep="last")
        out: Dict[str, float] = {}
        for c, f in zip(last_rows["code"].astype(str), last_rows["hfq_factor"].astype(float)):
            if np.isfinite(f) and f > 0:
                out[c] = float(f)
        return out

    # ------------------------------------------------------------------ 点时间查询 API
    def get_latest_archived_date(self) -> Optional[str]:
        if not self.exists():
            return None
        conn = self._connect()
        try:
            row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_market_breadth_pit").fetchone()
            return str(row["d"]) if (row and row["d"]) else None
        finally:
            conn.close()

    def get_archived_dates(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> List[str]:
        if not self.exists():
            return []
        conn = self._connect()
        try:
            clauses, params = [], []
            if start_date:
                clauses.append("trade_date >= ?")
                params.append(str(start_date)[:10])
            if end_date:
                clauses.append("trade_date <= ?")
                params.append(str(end_date)[:10])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            cur = conn.execute(f"SELECT trade_date FROM daily_market_breadth_pit {where} ORDER BY trade_date", params)
            return [str(r["trade_date"]) for r in cur.fetchall()]
        finally:
            conn.close()

    def find_missing_trade_dates(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        cutoff_time: dtime = dtime(18, 0),
    ) -> List[str]:
        """对照中国 A 股交易日历，找出本地 PIT 库尚未归档的缺失交易日列表。"""
        eff_end = str(end_date)[:10] if end_date else latest_completed_cn_trade_date(cutoff_time=cutoff_time)
        if start_date:
            eff_start = str(start_date)[:10]
        else:
            latest = self.get_latest_archived_date()
            if not latest:
                return []
            d_next = datetime.strptime(latest, "%Y-%m-%d").date() + timedelta(days=1)
            eff_start = d_next.isoformat()
        if eff_start > eff_end:
            return []

        archived = set(self.get_archived_dates(eff_start, eff_end))
        d_cur = datetime.strptime(eff_start, "%Y-%m-%d").date()
        d_end = datetime.strptime(eff_end, "%Y-%m-%d").date()
        missing: List[str] = []
        while d_cur <= d_end:
            if is_cn_trading_day(d_cur):
                ds = d_cur.isoformat()
                if ds not in archived:
                    missing.append(ds)
            d_cur += timedelta(days=1)
        return missing

    def get_day_universe(
        self,
        asof_date: str,
        top_n: int = 240,
        exclude_st: bool = True,
    ) -> List[Dict[str, Any]]:
        """获取 asof_date 当日真实的点时间活跃股票池（按当日真实成交额降序）。"""
        if not self.exists() or not asof_date:
            return []
        d_key = str(asof_date)[:10]
        conn = self._connect()
        try:
            st_clause = "AND is_st = 0" if exclude_st else ""
            cur = conn.execute(
                f"""
                SELECT code, name, amount_yuan, amount_rank, is_st, is_limit_up, is_limit_down, lianban_days
                FROM daily_universe_pit
                WHERE trade_date = ?
                  AND is_suspended = 0
                  AND amount_rank IS NOT NULL
                  {st_clause}
                ORDER BY amount_rank ASC
                LIMIT ?
                """,
                (d_key, max(1, int(top_n))),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def get_universe_mask(
        self,
        dates: Sequence[str],
        codes: Sequence[str],
        top_n: int = 800,
        exclude_st: bool = True,
    ) -> Optional[pd.DataFrame]:
        """
        构造 dates × codes 点时间布尔掩码矩阵：仅当某股在当日真实处于前 top_n 且未停牌（及非 ST）时为 True。
        若本地 PIT 库在指定区间内无任何记录，返回 None（调用方可回退静态模式）。
        """
        if not self.exists() or not len(dates) or not len(codes):
            return None
        d_list = [str(d)[:10] for d in dates]
        c_list = [_norm_code(c) for c in codes]
        d_min, d_max = min(d_list), max(d_list)
        conn = self._connect()
        try:
            st_clause = "AND is_st = 0" if exclude_st else ""
            cur = conn.execute(
                f"""
                SELECT trade_date, code
                FROM daily_universe_pit
                WHERE trade_date >= ? AND trade_date <= ?
                  AND is_suspended = 0
                  AND amount_rank IS NOT NULL
                  AND amount_rank <= ?
                  {st_clause}
                """,
                (d_min, d_max, int(top_n)),
            )
            rows = cur.fetchall()
        finally:
            conn.close()

        if not rows:
            return None

        d_idx = {d: i for i, d in enumerate(d_list)}
        c_idx = {c: j for j, c in enumerate(c_list)}
        mask = np.zeros((len(d_list), len(c_list)), dtype=bool)
        for r in rows:
            i = d_idx.get(str(r["trade_date"]))
            j = c_idx.get(str(r["code"]))
            if i is not None and j is not None:
                mask[i, j] = True
        return pd.DataFrame(mask, index=pd.Index(d_list), columns=c_list)

    def get_market_breadth(self, trade_date: str) -> Optional[Dict[str, Any]]:
        """按日期查询离线反算的全 A 市场宽度与涨跌停生态（与 market_report.breadth 口径兼容）。"""
        if not self.exists() or not trade_date:
            return None
        d_key = str(trade_date)[:10]
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM daily_market_breadth_pit WHERE trade_date = ?",
                (d_key,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "date": row["trade_date"],
            "available": True,
            "up": int(row["up_count"]),
            "down": int(row["down_count"]),
            "flat": int(row["flat_count"]),
            "total": int(row["active_count"]),
            "up_ratio": row["up_ratio_pct"],
            "avg_price": row["avg_price"],
            "median_pct": row["median_pct_chg"],
            "total_amount_yi": row["total_amount_yi"],
            "limit_up": int(row["limit_up_count"]),
            "limit_up_20cm": int(row["limit_up_20cm_count"]),
            "limit_down": int(row["limit_down_count"]),
            "broken_limit_up": int(row["broken_limit_up_count"]),
            "seal_rate": row["seal_rate_pct"],
            "max_lianban": int(row["max_lianban"]),
            "promotion_rate": row["promotion_rate_pct"],
            "pit_mode": row["pit_mode"],
            "source": f"pit_store:{row['source']}",
        }

    def get_market_breadth_history(self, upto: str, n: int = 30) -> List[Dict[str, Any]]:
        if not self.exists() or not upto:
            return []
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                SELECT trade_date, up_count, down_count, avg_price, median_pct_chg, up_ratio_pct
                FROM daily_market_breadth_pit
                WHERE trade_date <= ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                (str(upto)[:10], max(1, int(n))),
            )
            rows = cur.fetchall()
        finally:
            conn.close()
        rows.reverse()
        return [
            {
                "date": str(r["trade_date"]),
                "up": int(r["up_count"]),
                "down": int(r["down_count"]),
                "avg_price": r["avg_price"],
                "median_pct": r["median_pct_chg"],
                "up_ratio": r["up_ratio_pct"],
            }
            for r in rows
        ]

    def load_panel_frames(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        codes: Optional[Sequence[str]] = None,
        adjust: str = "hfq",
    ) -> Optional[Dict[str, pd.DataFrame]]:
        """从年度 Parquet 分区快速拼装宽表 frames（与 factor_engine.Panel.FIELDS 完全兼容）。"""
        bars = self.read_bars(
            start_date=start_date,
            end_date=end_date,
            codes=codes,
            columns=("trade_date", "code", "open", "high", "low", "close", "volume", "amount", "hfq_factor"),
        )
        if bars.empty:
            return None
        bars = bars.copy()
        bars["raw_close"] = bars["close"]
        if adjust == "hfq":
            fac = bars["hfq_factor"].fillna(1.0).to_numpy(dtype=float)
            for col in ("open", "high", "low", "close"):
                bars[col] = bars[col].to_numpy(dtype=float) * fac

        fields = ("open", "close", "high", "low", "volume", "amount", "raw_close")
        frames: Dict[str, pd.DataFrame] = {}
        for f in fields:
            piv = bars.pivot(index="trade_date", columns="code", values=f).sort_index()
            piv = piv.loc[:, sorted(piv.columns)]
            frames[f] = piv
        return frames

    def summary(self) -> Dict[str, Any]:
        if not self.exists():
            return {"initialized": False, "root_dir": self.root_dir, "days": 0, "securities": 0}
        conn = self._connect()
        try:
            sec_cnt = int(conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0])
            delist_cnt = int(
                conn.execute("SELECT COUNT(*) FROM security_master WHERE delist_date IS NOT NULL AND delist_date != ''").fetchone()[0]
            )
            day_row = conn.execute(
                "SELECT COUNT(*) AS n, MIN(trade_date) AS d0, MAX(trade_date) AS d1 FROM daily_market_breadth_pit"
            ).fetchone()
            prog_cnt = int(conn.execute("SELECT COUNT(*) FROM pit_backfill_progress WHERE status = 'done'").fetchone()[0])
        finally:
            conn.close()
        return {
            "initialized": True,
            "root_dir": self.root_dir,
            "securities": sec_cnt,
            "delisted_securities": delist_cnt,
            "backfill_done_codes": prog_cnt,
            "days": int(day_row["n"]),
            "date_from": day_row["d0"],
            "date_to": day_row["d1"],
            "missing_to_latest": self.find_missing_trade_dates(),
            "parquet_years": [y for y, _ in self._list_year_files()],
        }


_DEFAULT_STORE: Optional[PITStore] = None
_DEFAULT_STORE_LOCK = threading.Lock()


def get_default_pit_store() -> PITStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        with _DEFAULT_STORE_LOCK:
            if _DEFAULT_STORE is None:
                _DEFAULT_STORE = PITStore()
    return _DEFAULT_STORE
