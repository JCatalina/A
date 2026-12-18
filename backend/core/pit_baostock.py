"""
免费 BaoStock 全 A（含退市股）历史冷回补与停机缺口增量自动补齐引擎 (P2)

特性：
1. 零成本、免 Token：直接调用 `baostock` 公开历史日线与复权因子接口。
2. 完整包含退市股与历史 `isST` 字段，从源头消除幸存者偏差。
3. 冷回补支持断点续传（`pit_backfill_progress`），中途中断可无缝继续。
4. 停机多日后自动增量补缺（`run_incremental_gap_fill`）：对照中国 A 股交易日历，
   仅拉取缺失区间 `[min(missing) .. max(missing)]` 的活跃股日线并重算当日全市场宽度与 Top240/Top800 成分。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import time as dtime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from core.cn_calendar import latest_completed_cn_trade_date
from core.pit_store import PITStore, _board_of, _norm_code

logger = logging.getLogger(__name__)

# BaoStock 免费收盘数据通常在交易日 17:30~18:00 后发布，默认截断时点设为 18:00
BAOSTOCK_CUTOFF_TIME = dtime(18, 0)

_KLINE_FIELDS = "date,code,open,high,low,close,preclose,volume,amount,turn,tradestatus,pctChg,isST"
_BAOSTOCK_LOCK = threading.Lock()


class BaoStockQueryError(RuntimeError):
    """BaoStock 查询接口返回非 0 错误码或空响应句柄时抛出（区别于停牌无数据）。"""

    def __init__(self, message: str, error_code: str = "", error_msg: str = "") -> None:
        super().__init__(message)
        self.error_code = str(error_code or "")
        self.error_msg = str(error_msg or "")


def baostock_to_code(bs_code: str) -> str:
    return _norm_code(bs_code)


def code_to_baostock(code: str) -> str:
    c = _norm_code(code)
    if c.startswith(("6", "9", "5")):
        return f"sh.{c}"
    return f"sz.{c}"


def is_a_share_bs_code(bs_code: str) -> bool:
    """仅保留沪深 A 股（含主板/创业板/科创板及历史退市 A 股），排除指数/ETF/债券/B 股。"""
    s = str(bs_code or "").strip().lower()
    if s.startswith("sh."):
        c = s[3:]
        return len(c) == 6 and c.startswith(("600", "601", "603", "605", "688", "689"))
    if s.startswith("sz."):
        c = s[3:]
        return len(c) == 6 and c.startswith(("000", "001", "002", "003", "300", "301"))
    return False


def _rs_to_rows(rs: Any, context: str = "baostock_query") -> List[List[str]]:
    if rs is None:
        raise BaoStockQueryError(f"{context}: empty resultset", error_code="NONE", error_msg="empty resultset")
    err_code = str(getattr(rs, "error_code", "1"))
    if err_code != "0":
        err_msg = str(getattr(rs, "error_msg", "") or "")
        raise BaoStockQueryError(
            f"{context}: error_code={err_code} {err_msg}".strip(),
            error_code=err_code,
            error_msg=err_msg,
        )
    rows: List[List[str]] = []
    while rs.next():
        rows.append(rs.get_row_data())
    return rows


def fetch_baostock_a_share_master(bs_mod: Any) -> List[Dict[str, Any]]:
    """拉取全 A 证券主档（含已退市 A 股，附 ipoDate / outDate）。"""
    rs = bs_mod.query_stock_basic()
    raw = _rs_to_rows(rs, context="query_stock_basic")
    fields = list(getattr(rs, "fields", []) or [])
    idx_map = {name: i for i, name in enumerate(fields)}
    out: List[Dict[str, Any]] = []
    for r in raw:
        bs_code = r[idx_map["code"]] if "code" in idx_map else (r[0] if r else "")
        stype = r[idx_map["type"]] if "type" in idx_map else "1"
        if stype != "1" or not is_a_share_bs_code(bs_code):
            continue
        code = baostock_to_code(bs_code)
        name = r[idx_map["code_name"]] if "code_name" in idx_map else ""
        ipo = r[idx_map["ipoDate"]] if "ipoDate" in idx_map else ""
        out_d = r[idx_map["outDate"]] if "outDate" in idx_map else ""
        out.append({
            "bs_code": bs_code,
            "code": code,
            "name": str(name or "").strip(),
            "board": _board_of(code),
            "list_date": str(ipo or "").strip()[:10] or None,
            "delist_date": str(out_d or "").strip()[:10] or None,
        })
    return out


def _fetch_single_stock_bars(
    bs_mod: Any,
    bs_code: str,
    start_date: str,
    end_date: str,
    *,
    adj_start_date: str = "1990-01-01",
    base_hfq_factor: float = 1.0,
) -> pd.DataFrame:
    """拉取单只股票不复权日线 + 后复权累计因子，拼装为 PITStore 标准 DataFrame。"""
    rs = bs_mod.query_history_k_data_plus(
        bs_code,
        _KLINE_FIELDS,
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="3",  # 不复权原始价
    )
    raw = _rs_to_rows(rs, context=f"query_history_k_data_plus({bs_code})")
    if not raw:
        return pd.DataFrame()
    fields = list(getattr(rs, "fields", []) or _KLINE_FIELDS.split(","))
    df = pd.DataFrame(raw, columns=fields)
    df = df.rename(columns={"date": "trade_date", "isST": "is_st"})
    df["code"] = baostock_to_code(bs_code)
    df["trade_date"] = df["trade_date"].astype(str).str.slice(0, 10)

    # 拉取后复权因子表 (dividOperateDate -> backAdjustFactor) 并按日期对齐；查询失败直接抛错，严禁静默降级为 1.0
    rs_adj = bs_mod.query_adjust_factor(code=bs_code, start_date=adj_start_date, end_date=end_date)
    adj_rows = _rs_to_rows(rs_adj, context=f"query_adjust_factor({bs_code})")
    adj_fields = list(getattr(rs_adj, "fields", []) or [])
    base_f = float(base_hfq_factor) if (np.isfinite(base_hfq_factor) and base_hfq_factor > 0) else 1.0
    hfq_vals = np.full(len(df), base_f, dtype=float)
    if adj_rows and "dividOperateDate" in adj_fields and "backAdjustFactor" in adj_fields:
        di = adj_fields.index("dividOperateDate")
        fi = adj_fields.index("backAdjustFactor")
        pairs: List[Tuple[str, float]] = []
        for ar in adj_rows:
            d_s = str(ar[di] or "").strip()[:10]
            try:
                f_v = float(ar[fi])
            except (TypeError, ValueError):
                continue
            if d_s and np.isfinite(f_v) and f_v > 0:
                pairs.append((d_s, f_v))
        if pairs:
            pairs.sort(key=lambda x: x[0])
            f_dates = np.array([p[0] for p in pairs])
            f_nums = np.array([p[1] for p in pairs], dtype=float)
            pos = np.searchsorted(f_dates, df["trade_date"].to_numpy(), side="right") - 1
            hfq_vals = np.where(pos >= 0, f_nums[np.clip(pos, 0, len(f_nums) - 1)], base_f)
    df["hfq_factor"] = hfq_vals

    for col in ("open", "high", "low", "close", "preclose", "volume", "amount", "turn"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["is_st"] = pd.to_numeric(df["is_st"], errors="coerce").fillna(0).astype(np.int8)
    df["tradestatus"] = pd.to_numeric(df["tradestatus"], errors="coerce").fillna(1).astype(np.int8)
    return df[[
        "trade_date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "turn", "hfq_factor", "is_st", "tradestatus",
    ]]


def _import_baostock(bs_module: Any = None) -> Any:
    if bs_module is not None:
        return bs_module
    try:
        import baostock as bs  # type: ignore
        return bs
    except ImportError as e:
        raise RuntimeError("未安装 baostock，请先执行: pip install baostock") from e


def _relogin(bs_mod: Any) -> None:
    """会话异常或断开时显式重连 BaoStock TCP 会话。"""
    try:
        bs_mod.logout()
    except Exception:
        pass
    lg = bs_mod.login()
    err_code = str(getattr(lg, "error_code", "1"))
    if err_code != "0":
        raise BaoStockQueryError(
            f"baostock relogin failed: {getattr(lg, 'error_msg', '')}",
            error_code=err_code,
            error_msg=str(getattr(lg, "error_msg", "") or ""),
        )


def run_cold_backfill(
    store: PITStore,
    start_date: str = "2020-01-01",
    end_date: Optional[str] = None,
    *,
    resume: bool = True,
    batch_size: int = 50,
    limit_codes: Optional[int] = None,
    progress: Optional[Callable[[str], None]] = None,
    bs_module: Any = None,
) -> Dict[str, Any]:
    """
    BaoStock 全 A（含退市股）一次性历史冷回补（支持断点续传）。
    """
    t0 = time.monotonic()
    eff_end = str(end_date)[:10] if end_date else latest_completed_cn_trade_date(cutoff_time=BAOSTOCK_CUTOFF_TIME)
    eff_start = str(start_date)[:10]
    bs = _import_baostock(bs_module)

    with _BAOSTOCK_LOCK:
        lg = bs.login()
        if getattr(lg, "error_code", "1") != "0":
            return {"status": "error", "error": f"baostock login failed: {getattr(lg, 'error_msg', '')}"}

        try:
            master = fetch_baostock_a_share_master(bs)
            store.upsert_securities(master)
            # 仅保留生命周期与 [eff_start, eff_end] 有交集的标的（含区间内曾上市后退市的股票）
            eligible = [
                m for m in master
                if (not m["list_date"] or m["list_date"] <= eff_end)
                and (not m["delist_date"] or m["delist_date"] >= eff_start)
            ]
            if limit_codes is not None and limit_codes > 0:
                eligible = eligible[:int(limit_codes)]

            done_map = store.get_backfill_progress() if resume else {}
            todo = [m for m in eligible if done_map.get(m["code"], "") < eff_end]
            if progress:
                progress(f"BaoStock 全A主档 {len(master)} 只，区间有效 {len(eligible)} 只，待回补 {len(todo)} 只 ({eff_start}~{eff_end})")

            buf: List[pd.DataFrame] = []
            done_batch: List[Tuple[str, str]] = []
            total_rows = 0
            failed_codes: List[str] = []

            for idx, item in enumerate(todo, start=1):
                c = item["code"]
                bs_c = item["bs_code"]
                c_start = eff_start
                if resume and done_map.get(c):
                    # 仅拉该股上次断点之后的新增区间
                    c_start = max(eff_start, done_map[c])
                df_c: Optional[pd.DataFrame] = None
                last_exc: Optional[Exception] = None
                for attempt in range(3):
                    try:
                        df_c = _fetch_single_stock_bars(bs, bs_c, c_start, eff_end)
                        last_exc = None
                        break
                    except Exception as e:
                        last_exc = e
                        if attempt < 2:
                            time.sleep(0.15 * (attempt + 1))
                            try:
                                _relogin(bs)
                            except Exception as relog_err:
                                logger.warning("BaoStock relogin failed during cold backfill: %s", relog_err)
                if last_exc is not None:
                    logger.warning("BaoStock cold backfill failed %s: %s", bs_c, last_exc)
                    failed_codes.append(c)
                else:
                    if df_c is not None and not df_c.empty:
                        buf.append(df_c)
                    done_batch.append((c, eff_end))

                if len(done_batch) >= max(1, int(batch_size)) or idx == len(todo):
                    if buf:
                        total_rows += store.upsert_bars_df(pd.concat(buf, ignore_index=True))
                        buf.clear()
                    if done_batch:
                        store.mark_backfill_done(done_batch)
                        done_batch.clear()
                    if progress:
                        progress(f"冷回补进度 {idx}/{len(todo)} (已写 {total_rows} 行，失败 {len(failed_codes)})")

            agg = store.recompute_daily_aggregates(source="baostock", pit_mode="strict_pit")
            return {
                "status": "ok" if not failed_codes else "partial_error",
                "mode": "cold_backfill",
                "start_date": eff_start,
                "end_date": eff_end,
                "total_securities": len(master),
                "processed_codes": len(todo),
                "failed_codes": len(failed_codes),
                "rows_written": total_rows,
                "aggregates": agg,
                "elapsed_sec": round(time.monotonic() - t0, 2),
            }
        finally:
            try:
                bs.logout()
            except Exception:
                pass


def run_incremental_gap_fill(
    store: PITStore,
    end_date: Optional[str] = None,
    *,
    batch_size: int = 80,
    progress: Optional[Callable[[str], None]] = None,
    bs_module: Any = None,
) -> Dict[str, Any]:
    """
    停机多日后自动检测缺失交易日并增量补齐：
    - 仅拉取缺失区间 [min(missing) .. max(missing)] 的在市/区间内有效 A 股日线
    - 仅重算缺失交易日的 daily_universe_pit 与 daily_market_breadth_pit
    """
    t0 = time.monotonic()
    eff_end = str(end_date)[:10] if end_date else latest_completed_cn_trade_date(cutoff_time=BAOSTOCK_CUTOFF_TIME)
    missing = store.find_missing_trade_dates(end_date=eff_end, cutoff_time=BAOSTOCK_CUTOFF_TIME)
    if not missing:
        return {
            "status": "up_to_date",
            "end_date": eff_end,
            "missing_dates": [],
            "rows_written": 0,
        }

    gap_start, gap_end = missing[0], missing[-1]
    try:
        bs = _import_baostock(bs_module)
    except RuntimeError as e:
        return {"status": "unavailable", "reason": str(e), "missing_dates": missing}

    with _BAOSTOCK_LOCK:
        lg = bs.login()
        if getattr(lg, "error_code", "1") != "0":
            return {"status": "error", "error": f"baostock login failed: {getattr(lg, 'error_msg', '')}", "missing_dates": missing}

        try:
            # 顺带刷新证券主档，捕获停机期间的新上市/新退市股
            master = fetch_baostock_a_share_master(bs)
            if master:
                store.upsert_securities(master)
            active_secs = store.list_securities(active_on_or_after=gap_start)
            active_secs = [s for s in active_secs if (not s.get("list_date") or s["list_date"] <= gap_end)]

            if progress:
                progress(f"检测到 {len(missing)} 个缺失交易日 ({gap_start}~{gap_end})，增量拉取 {len(active_secs)} 只活跃 A 股")

            prev_hfq_map = store.get_latest_hfq_factors(before_date=gap_start)
            done_map = store.get_backfill_progress()
            # 跳过上次部分失败运行中已成功落盘至 gap_end 的标的，避免 5300 股重复全量重拉
            todo_secs = [s for s in active_secs if done_map.get(s["code"], "") < gap_end]

            buf: List[pd.DataFrame] = []
            done_batch: List[Tuple[str, str]] = []
            total_rows = 0
            failed_items: List[Dict[str, Any]] = []

            def _fetch_one_gap(c: str, bs_c: str) -> pd.DataFrame:
                if c in prev_hfq_map:
                    return _fetch_single_stock_bars(
                        bs, bs_c, gap_start, gap_end,
                        adj_start_date=gap_start,
                        base_hfq_factor=prev_hfq_map[c],
                    )
                # 未命中近 2 年复权缓存（新上市/停牌超 2 年复牌/冷回补遗漏）：回退全历史复权因子，防止断崖重置为 1.0
                return _fetch_single_stock_bars(
                    bs, bs_c, gap_start, gap_end,
                    adj_start_date="1990-01-01",
                    base_hfq_factor=1.0,
                )

            for idx, s in enumerate(todo_secs, start=1):
                c = s["code"]
                bs_c = code_to_baostock(c)
                try:
                    df_c = _fetch_one_gap(c, bs_c)
                    if not df_c.empty:
                        buf.append(df_c)
                    done_batch.append((c, gap_end))
                except Exception as e:
                    logger.warning("BaoStock gap fill failed %s: %s", bs_c, e)
                    failed_items.append(s)
                if len(done_batch) >= max(1, int(batch_size)) or idx == len(todo_secs):
                    if buf:
                        total_rows += store.upsert_bars_df(pd.concat(buf, ignore_index=True))
                        buf.clear()
                    if done_batch:
                        store.mark_backfill_done(done_batch)
                        done_batch.clear()

            # 对偶发抖动或会话断连失败标的先重连会话后自动重试，降低实盘 5300 股单点异常导致的反复重跑
            still_failed: List[str] = []
            if failed_items:
                try:
                    _relogin(bs)
                except Exception as relog_err:
                    logger.warning("BaoStock relogin before retry failed: %s", relog_err)
                retry_buf: List[pd.DataFrame] = []
                retry_done: List[Tuple[str, str]] = []
                for s in failed_items:
                    c = s["code"]
                    bs_c = code_to_baostock(c)
                    try:
                        df_c = _fetch_one_gap(c, bs_c)
                        if not df_c.empty:
                            retry_buf.append(df_c)
                        retry_done.append((c, gap_end))
                    except Exception as e:
                        logger.warning("BaoStock gap fill retry failed %s: %s", bs_c, e)
                        still_failed.append(c)
                if retry_buf:
                    total_rows += store.upsert_bars_df(pd.concat(retry_buf, ignore_index=True))
                if retry_done:
                    store.mark_backfill_done(retry_done)

            if still_failed:
                logger.warning(
                    "PIT gap fill partial failure (%s/%s codes failed after retry) for %s; skipping breadth seal so next run retries",
                    len(still_failed), len(active_secs), missing,
                )
                return {
                    "status": "partial_error",
                    "mode": "incremental_gap_fill",
                    "missing_dates": missing,
                    "rows_written": total_rows,
                    "failed_codes": len(still_failed),
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                }

            agg = store.recompute_daily_aggregates(dates=missing, source="baostock", pit_mode="strict_pit")
            return {
                "status": "ok",
                "mode": "incremental_gap_fill",
                "missing_dates": missing,
                "rows_written": total_rows,
                "failed_codes": 0,
                "aggregates": agg,
                "elapsed_sec": round(time.monotonic() - t0, 2),
            }
        finally:
            try:
                bs.logout()
            except Exception:
                pass
