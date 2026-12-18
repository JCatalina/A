"""
全系统统一信号验证台账（基于标准库 sqlite3，零外部依赖）

支持记录图谱选股、机构资金建仓/出逃、底部阶梯雷达等模块的历史触发信号，
并在后续交易日自动回填 T+1 / T+3 / T+5 真实收益与 5 日最大回撤，形成策略自证闭环。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional

from core.cn_calendar import now_cn


class SignalJournal:
    """线程安全的 SQLite 量化信号台账与自动验真引擎"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        cache_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
        self.db_path = db_path or os.path.join(cache_root, "signal_journal.db")
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """线程内独占事务并确保每次操作后显式关闭 SQLite 连接句柄"""
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_db(self) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_date TEXT NOT NULL,
                    module TEXT NOT NULL,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    signal_type TEXT NOT NULL,
                    score REAL,
                    entry_price REAL,
                    meta_json TEXT,
                    ret_1d_pct REAL,
                    ret_3d_pct REAL,
                    ret_5d_pct REAL,
                    max_dd_5d_pct REAL,
                    created_at TEXT NOT NULL,
                    verified_at TEXT,
                    UNIQUE(signal_date, module, code, signal_type)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_signals_mod_date ON signals(module, signal_date DESC)"
            )

    def record_signals(self, signals: List[Dict[str, Any]]) -> int:
        """幂等写入一批信号记录（按 signal_date+module+code+signal_type 去重更新）"""
        if not signals:
            return 0
        now_s = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        inserted = 0
        with self._tx() as conn:
            for s in signals:
                s_date = str(s.get("signal_date") or "").strip()[:10]
                module = str(s.get("module") or "").strip()
                code = str(s.get("code") or "").strip()
                sig_type = str(s.get("signal_type") or "").strip()
                if not (s_date and module and code and sig_type):
                    continue
                name = str(s.get("name") or code).strip()
                score = float(s["score"]) if s.get("score") is not None else None
                entry_price = float(s["entry_price"]) if s.get("entry_price") is not None else None
                meta_json = json.dumps(s.get("meta") or {}, ensure_ascii=False)
                cur = conn.execute(
                    """
                    INSERT INTO signals (
                        signal_date, module, code, name, signal_type,
                        score, entry_price, meta_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(signal_date, module, code, signal_type) DO UPDATE SET
                        name = excluded.name,
                        score = COALESCE(excluded.score, signals.score),
                        entry_price = COALESCE(excluded.entry_price, signals.entry_price),
                        meta_json = excluded.meta_json
                    """,
                    (s_date, module, code, name, sig_type, score, entry_price, meta_json, now_s),
                )
                if cur.rowcount > 0:
                    inserted += 1
        return inserted

    @staticmethod
    def _extract_bars(raw: Any) -> List[Dict[str, Any]]:
        if raw is None:
            return []
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict) and r.get("date")]
        if hasattr(raw, "empty") and not raw.empty and hasattr(raw, "to_dict"):
            return raw.to_dict("records")
        return []

    def verify_pending(
        self,
        kline_provider: Callable[[str], Any],
        max_items: int = 200,
    ) -> Dict[str, Any]:
        """自动回填尚未完成 T+5 核验的历史信号真实收益与 5 日最大回撤"""
        with self._tx() as conn:
            raw_rows = conn.execute(
                """
                SELECT id, signal_date, code, entry_price
                FROM signals
                WHERE verified_at IS NULL
                ORDER BY signal_date ASC
                LIMIT ?
                """,
                (max(1, int(max_items)),),
            ).fetchall()

        if not raw_rows:
            return {"checked": 0, "updated": 0, "completed": 0}

        rows = [
            {
                "id": r["id"],
                "signal_date": r["signal_date"],
                "code": r["code"],
                "entry_price": r["entry_price"],
            }
            for r in raw_rows
        ]

        # 锁与写事务外批量拉取全部 K 线并计算待更新字段，避免长时间持有 SQLite 写锁与 RLock
        kline_cache: Dict[str, List[Dict[str, Any]]] = {}
        for code in {r["code"] for r in rows}:
            try:
                bars = self._extract_bars(kline_provider(code))
                bars.sort(key=lambda x: str(x["date"])[:10])
                kline_cache[code] = bars
            except Exception:
                kline_cache[code] = []

        now_s = now_cn().strftime("%Y-%m-%d %H:%M:%S")
        updates: List[tuple] = []
        completed = 0

        for r in rows:
            bars = kline_cache.get(r["code"], [])
            if not bars:
                continue
            s_date = r["signal_date"]
            entry = r["entry_price"]
            if entry is None or entry <= 0:
                same_day = [b for b in bars if str(b["date"])[:10] == s_date]
                if same_day and float(same_day[-1].get("close") or 0.0) > 0:
                    entry = float(same_day[-1]["close"])
                else:
                    continue

            future = [b for b in bars if str(b["date"])[:10] > s_date]
            if not future:
                continue

            def _ret(idx: int) -> Optional[float]:
                if len(future) <= idx:
                    return None
                c = float(future[idx].get("close") or 0.0)
                return round((c / entry - 1.0) * 100.0, 2) if c > 0 else None

            r1 = _ret(0)
            r3 = _ret(2)
            r5 = _ret(4)
            win5 = future[:5]
            lows = [float(b.get("low") or b.get("close") or 0.0) for b in win5 if float(b.get("low") or b.get("close") or 0.0) > 0]
            max_dd5 = round((min(lows) / entry - 1.0) * 100.0, 2) if lows else None
            ver_ts = now_s if r5 is not None else None
            updates.append((entry, r1, r3, r5, max_dd5, ver_ts, r["id"]))
            if ver_ts is not None:
                completed += 1

        if updates:
            with self._tx() as conn:
                conn.executemany(
                    """
                    UPDATE signals
                    SET entry_price = ?, ret_1d_pct = ?, ret_3d_pct = ?, ret_5d_pct = ?,
                        max_dd_5d_pct = ?, verified_at = ?
                    WHERE id = ? AND verified_at IS NULL
                    """,
                    updates,
                )

        return {"checked": len(rows), "updated": len(updates), "completed": completed}

    def list_signals(self, module: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self._tx() as conn:
            if module:
                rows = conn.execute(
                    "SELECT * FROM signals WHERE module = ? ORDER BY signal_date DESC, id DESC LIMIT ?",
                    (module, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signals ORDER BY signal_date DESC, id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_summary(self, module: Optional[str] = None, days: int = 60) -> Dict[str, Any]:
        """汇总各模块/信号类型的 T+1 / T+3 / T+5 胜率、均收益与平均 5 日最大回撤"""
        with self._tx() as conn:
            if module:
                rows = conn.execute(
                    "SELECT * FROM signals WHERE module = ? ORDER BY signal_date DESC LIMIT ?",
                    (module, max(50, int(days) * 30)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signals ORDER BY signal_date DESC LIMIT ?",
                    (max(50, int(days) * 30),),
                ).fetchall()

        items = [dict(r) for r in rows]
        def _stats(subset: List[Dict[str, Any]]) -> Dict[str, Any]:
            r1s = [x["ret_1d_pct"] for x in subset if x.get("ret_1d_pct") is not None]
            r3s = [x["ret_3d_pct"] for x in subset if x.get("ret_3d_pct") is not None]
            r5s = [x["ret_5d_pct"] for x in subset if x.get("ret_5d_pct") is not None]
            dds = [x["max_dd_5d_pct"] for x in subset if x.get("max_dd_5d_pct") is not None]
            return {
                "total": len(subset),
                "verified_5d": len(r5s),
                "win_rate_1d_pct": round(sum(1 for v in r1s if v > 0) / len(r1s) * 100.0, 1) if r1s else None,
                "avg_ret_1d_pct": round(sum(r1s) / len(r1s), 2) if r1s else None,
                "win_rate_3d_pct": round(sum(1 for v in r3s if v > 0) / len(r3s) * 100.0, 1) if r3s else None,
                "avg_ret_3d_pct": round(sum(r3s) / len(r3s), 2) if r3s else None,
                "win_rate_5d_pct": round(sum(1 for v in r5s if v > 0) / len(r5s) * 100.0, 1) if r5s else None,
                "avg_ret_5d_pct": round(sum(r5s) / len(r5s), 2) if r5s else None,
                "avg_max_dd_5d_pct": round(sum(dds) / len(dds), 2) if dds else None,
            }

        by_group: Dict[str, List[Dict[str, Any]]] = {}
        for it in items:
            key = f"{it['module']}:{it['signal_type']}"
            by_group.setdefault(key, []).append(it)

        return {
            "overall": _stats(items),
            "by_signal": {k: _stats(v) for k, v in sorted(by_group.items())},
        }
