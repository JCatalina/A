"""
盘中数据分析与情绪监控主引擎类（网络采集 + 缓存归档 + 多维装配）
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime
from core.cn_calendar import is_cn_trading_day, now_cn
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from core.http_client import ThreadLocalHttpClient, get_request_priority, request_priority
from core.realtime_hub import realtime_hub
from engines.intraday.decision import _build_compare_rows, compute_sentiment_score, evaluate_participation_decision
from engines.intraday.ecology import compare_zt_themes, parse_zdfenbu, summarize_limit_pools
from engines.intraday.themes import (
    _parse_qq_boards,
    _parse_sina_boards,
    analyze_board_history_and_excess,
    build_board_leadership_roles,
    identify_main_attack,
)
from engines.intraday.turnover import compute_turnover_comparison, qq_multiday_to_trends
from engines.intraday.utils import (
    INTRADAY_DIR,
    INTRADAY_INDEX_CODES,
    REPORT_DIR,
    UT,
    _f,
    _fmt_hhmm,
    _is_noise_concept,
    _pct,
    _phase_info,
    _r,
    _weekday,
    _ymd,
)

logger = logging.getLogger(__name__)


class IntradaySentimentEngine:
    def __init__(self, market_report=None, cache_dir: str = INTRADAY_DIR) -> None:
        self.market_report = market_report
        self.cache_dir = cache_dir
        self._http = ThreadLocalHttpClient(
            pool_size=10,
            default_timeout=8.0,
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
                "Referer": "https://data.eastmoney.com/",
            },
        )
        self._mem: Dict[str, Tuple[float, Any]] = {}
        self._mem_lock = threading.RLock()
        self._build_lock = threading.RLock()
        self._disk_lock = threading.RLock()
        self._mem_max_entries = 200
        self.smart_money_engine: Any = None
        self._swr_refresh_lock = threading.Lock()
        self._swr_refreshing = False

    def _session(self) -> requests.Session:
        return self._http.get_session()

    def _get_json(self, url: str, timeout: float = 8.0, attempts: int = 2, headers: Optional[Dict[str, str]] = None) -> Optional[Any]:
        return self._http.get_json(url, timeout=timeout, attempts=attempts, headers=headers)

    def _get_text(self, url: str, timeout: float = 8.0, encoding: str = "gbk") -> Optional[str]:
        return self._http.get_text(url, timeout=timeout, encoding=encoding)

    def _cached(self, key: str, ttl: float, fn: Callable[[], Any], force: bool = False) -> Any:
        now = time.time()
        if not force:
            with self._mem_lock:
                hit = self._mem.get(key)
                if hit and now - hit[0] < ttl:
                    return hit[1]
        val = fn()
        if val is not None:
            with self._mem_lock:
                self._mem[key] = (time.time(), val)
                if len(self._mem) > self._mem_max_entries:
                    oldest = min(self._mem, key=lambda k: self._mem[k][0])
                    self._mem.pop(oldest, None)
        return val

    def _disk_path(self, name: str) -> str:
        base = os.path.realpath(self.cache_dir)
        target = os.path.realpath(os.path.join(base, name))
        if os.path.commonpath([base, target]) != base:
            raise ValueError(f"Invalid intraday cache path: {name!r}")
        return target

    def _disk_load(self, path: str) -> Optional[Any]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def _disk_save(self, path: str, obj: Any) -> None:
        with self._disk_lock:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(obj, fh, ensure_ascii=False)
                os.replace(tmp, path)
            except Exception as e:
                logger.warning("intraday disk save failed %s: %s", path, e)

    # ---------- 交易日历与阶段 ----------
    def _index_daily_kline(self, secid: str, lmt: int = 30) -> List[Dict[str, Any]]:
        def _load():
            sym = None
            if secid.startswith("1."):
                sym = "sh" + secid.split(".", 1)[1]
            elif secid.startswith("0."):
                sym = "sz" + secid.split(".", 1)[1]
            if sym:
                qjs = self._get_json(
                    f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{min(max(lmt, 10), 640)},qfq",
                    timeout=8.0, attempts=2, headers={"Referer": "https://gu.qq.com/"},
                )
                raw = (((qjs or {}).get("data") or {}).get(sym) or {}).get("day") or []
                rows = []
                prev_c = None
                for r in raw:
                    if isinstance(r, list) and len(r) >= 6:
                        c = _f(r[2])
                        amt_w = _f(r[8]) if len(r) > 8 else None
                        if c is not None:
                            rows.append({
                                "date": str(r[0])[:10],
                                "close": c,
                                "amount": amt_w * 10000.0 if amt_w is not None else None,
                                "pct": _pct(c, prev_c) if prev_c else 0.0,
                            })
                            prev_c = c
                if rows:
                    return rows[-lmt:]
            js = self._get_json(
                f"https://push2his.eastmoney.com/api/qt/stock/kline/get"
                f"?secid={secid}&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f59"
                f"&klt=101&fqt=1&end=20500101&lmt={lmt}",
                timeout=8.0, attempts=1,
            )
            rows = []
            for line in ((js or {}).get("data") or {}).get("klines") or []:
                p = str(line).split(",")
                if len(p) >= 8:
                    rows.append({"date": p[0], "close": _f(p[2]), "amount": _f(p[6]), "pct": _f(p[7])})
            return rows or None
        return self._cached(f"idx_kline:{secid}:{lmt}", 300, _load) or []

    def resolve_dates(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        now = now or now_cn()
        sh_rows = self._index_daily_kline("1.000001", 30)
        dates = [r["date"] for r in sh_rows if r.get("date")]
        js = self._cached("zdfenbu_qdate", 60, lambda: self._get_json(f"https://push2ex.eastmoney.com/getTopicZDFenBu?{UT}"))
        q = str(((js or {}).get("data") or {}).get("qdate") or "")
        qdate = f"{q[:4]}-{q[4:6]}-{q[6:]}" if len(q) == 8 else None
        if qdate and qdate not in dates:
            dates = sorted(set(dates) | {qdate})

        if not dates:
            raise RuntimeError("无法获取交易日历 (上证日K与实时分布均为空)")

        today = qdate if qdate and qdate >= dates[-1] else dates[-1]
        prev_list = [d for d in dates if d < today]
        prev = prev_list[-1] if prev_list else None
        phase, phase_label = _phase_info(today, now)
        return {
            "today": today,
            "prev": prev,
            "phase": phase,
            "phase_label": phase_label,
            "dates": dates,
            "now_str": now.strftime("%Y-%m-%d %H:%M:%S"),
        }

    # ---------- 1. 两市同刻成交量 ----------
    def fetch_turnover_comparison(self, today: str, prev: Optional[str], is_replay: bool = False) -> Dict[str, Any]:
        def _trends(secid: str) -> List[str]:
            sym = "sh" + secid.split(".", 1)[1] if secid.startswith("1.") else (
                "sz" + secid.split(".", 1)[1] if secid.startswith("0.") else ""
            )
            if sym:
                qjs = self._get_json(
                    f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/day/query?code={sym}",
                    timeout=8.0, attempts=2, headers={"Referer": "https://gu.qq.com/"},
                )
                days_list = (((qjs or {}).get("data") or {}).get(sym) or {}).get("data") or []
                qq_rows = qq_multiday_to_trends(days_list)
                if qq_rows:
                    return qq_rows

            js = self._get_json(
                f"https://push2his.eastmoney.com/api/qt/stock/trends2/get"
                f"?secid={secid}&ndays=2&iscr=0"
                f"&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
                f"&fields2=f51,f52,f53,f54,f55,f56,f57,f58",
                timeout=8.0, attempts=1,
            )
            return ((js or {}).get("data") or {}).get("trends") or []

        daily_lmt = 60 if is_replay else 15
        if is_replay:
            with ThreadPoolExecutor(2) as ex:
                f_sh_d = ex.submit(self._index_daily_kline, "1.000001", daily_lmt)
                f_sz_d = ex.submit(self._index_daily_kline, "0.399001", daily_lmt)
                f_sh = ex.submit(_trends, "1.000001")
                f_sz = ex.submit(_trends, "0.399001")
                sh_d, sz_d = f_sh_d.result(), f_sz_d.result()
                sh_t, sz_t = f_sh.result(), f_sz.result()
        else:
            with ThreadPoolExecutor(4) as ex:
                f_sh = ex.submit(_trends, "1.000001")
                f_sz = ex.submit(_trends, "0.399001")
                f_sh_d = ex.submit(self._index_daily_kline, "1.000001", daily_lmt)
                f_sz_d = ex.submit(self._index_daily_kline, "0.399001", daily_lmt)
                sh_t, sz_t = f_sh.result(), f_sz.result()
                sh_d, sz_d = f_sh_d.result(), f_sz_d.result()

        sz_map = {r["date"]: r.get("amount") for r in sz_d}
        hist_amts = [
            (r["amount"] + sz_map[r["date"]]) / 1e8
            for r in sh_d
            if r["date"] < today and r.get("amount") and sz_map.get(r["date"])
        ]
        ma5_yi = statistics.mean(hist_amts[-5:]) if len(hist_amts) >= 5 else None
        comp = compute_turnover_comparison(sh_t, sz_t, today, prev, ma5_yi=ma5_yi)
        if comp.get("available") or not is_replay:
            return comp

        # 超出腾讯 5 日分时窗口的历史日，使用日K累计两市成交额构造全天对照
        day_amts = {
            r["date"]: (r["amount"] + sz_map[r["date"]]) / 1e8
            for r in sh_d
            if r.get("amount") and sz_map.get(r["date"])
        }
        today_amt = day_amts.get(today)
        if today_amt is None:
            return comp
        prev_amt = day_amts.get(prev or "")
        if prev_amt is None:
            earlier = sorted(d for d in day_amts if d < today)
            if earlier:
                prev = earlier[-1]
                prev_amt = day_amts[prev]
        today_r = _r(today_amt, 1)
        prev_r = _r(prev_amt, 1) if prev_amt is not None else None
        diff_yi = _r(today_r - prev_r, 1) if prev_r is not None else None
        diff_pct = _pct(today_r, prev_r)
        ratio = _r(today_r / prev_r, 3) if (prev_r and prev_r > 0) else None
        vs_ma5 = _pct(today_r, ma5_yi)
        if diff_pct is None:
            v_label = "量能待确认"
        elif diff_pct >= 12:
            v_label = "明显放量"
        elif diff_pct >= 3:
            v_label = "温和放量"
        elif diff_pct <= -12:
            v_label = "明显缩量"
        elif diff_pct <= -3:
            v_label = "温和缩量"
        else:
            v_label = "基本持平"
        return {
            "available": True,
            "today": today,
            "prev": prev,
            "latest_time": "15:00",
            "is_final": True,
            "early_estimate": False,
            "today_cum_yi": today_r,
            "prev_same_time_yi": prev_r,
            "same_time_diff_yi": diff_yi,
            "same_time_diff_pct": diff_pct,
            "same_time_ratio": ratio,
            "prev_full_yi": prev_r,
            "estimated_full_yi": today_r,
            "est_vs_prev_pct": diff_pct,
            "ma5_yi": _r(ma5_yi, 1) if ma5_yi else None,
            "est_vs_ma5_pct": vs_ma5,
            "volume_label": v_label,
            "series": [],
            "reason": f"{today} 超出近5日分时曲线窗口，已自动对齐日度两市总成交额",
        }

    # ---------- 2. 涨停/炸板/跌停/昨涨停/强势股池 今日 vs 昨日 ----------
    def _fetch_pool(self, kind: str, d: str, sort: str, is_hist: bool) -> Tuple[Optional[int], List[Dict[str, Any]]]:
        ttl = 3600 if is_hist else 20
        def _load():
            js = self._get_json(
                f"https://push2ex.eastmoney.com/{kind}?{UT}&Pageindex=0&pagesize=500&sort={sort}&date={_ymd(d)}",
                timeout=10,
            )
            data = (js or {}).get("data")
            if not isinstance(data, dict):
                return None
            return (int(data.get("tc") or 0), data.get("pool") or [])
        res = self._cached(f"pool:{kind}:{d}", ttl, _load)
        return res if res is not None else (None, [])

    def _normalize_report_ladder(self, raw_ladder: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for g in raw_ladder or []:
            if not isinstance(g, dict):
                continue
            b = int(g.get("board") or 0)
            sts = g.get("stocks") or []
            norm_sts = []
            for s in sts:
                if not isinstance(s, dict):
                    continue
                st_str = str(s.get("seal_time") or "")
                if ":" not in st_str:
                    st_str = _fmt_hhmm(st_str)
                norm_sts.append({
                    "code": str(s.get("code") or ""),
                    "name": s.get("name") or "",
                    "industry": s.get("industry") or "其他",
                    "pct": _r(_f(s.get("pct")), 2),
                    "seal_time": st_str,
                    "fund_yi": _r(_f(s.get("fund_yi")), 2),
                    "open_times": int(s.get("open_times") or 0),
                    "days": s.get("days"),
                    "board": b,
                })
            if b > 0:
                out.append({"board": b, "count": int(g.get("count") or len(norm_sts)), "stocks": norm_sts})
        out.sort(key=lambda x: -x["board"])
        return out

    def fetch_limit_comparison(self, today: str, prev: Optional[str], is_today_hist: bool = False) -> Dict[str, Any]:
        def _day_summary(d: str, is_hist: bool, detail: bool) -> Dict[str, Any]:
            if is_hist:
                disk = self._disk_load(self._disk_path(f"pools_{d}.json"))
                if disk and disk.get("available"):
                    if not detail or disk.get("ladder"):
                        return disk
            with ThreadPoolExecutor(5) as ex:
                f_zt = ex.submit(self._fetch_pool, "getTopicZTPool", d, "fbt%3Aasc", is_hist)
                f_zb = ex.submit(self._fetch_pool, "getTopicZBPool", d, "fbt%3Aasc", is_hist)
                f_dt = ex.submit(self._fetch_pool, "getTopicDTPool", d, "fund%3Aasc", is_hist)
                f_y = ex.submit(self._fetch_pool, "getYesterdayZTPool", d, "zs%3Adesc", is_hist)
                f_qs = ex.submit(self._fetch_pool, "getTopicQSPool", d, "zdp%3Adesc", is_hist)
                zt_tc, zt_p = f_zt.result()
                zb_tc, zb_p = f_zb.result()
                dt_tc, dt_p = f_dt.result()
                y_tc, y_p = f_y.result()
                qs_tc, qs_p = f_qs.result()
            res = summarize_limit_pools(zt_tc, zt_p, zb_tc, zb_p, dt_tc, dt_p, y_tc, y_p, qs_tc, qs_p, detail=detail)
            res["date"] = d
            if is_hist:
                old_disk = self._disk_load(self._disk_path(f"pools_{d}.json")) or {}
                rep_disk = self._disk_load(os.path.join(REPORT_DIR, f"pools_{d}.json")) or {}
                prev_arc = self._disk_load(self._disk_path(f"prev_close_{d}.json")) or {}
                arc_lim = prev_arc.get("limits_today") or {}
                if not res.get("available"):
                    base = old_disk if old_disk.get("available") else (arc_lim if arc_lim.get("available") else {})
                    if base:
                        res = dict(base)
                        res["date"] = d
                if not res.get("ladder"):
                    if arc_lim.get("ladder"):
                        res["ladder"] = arc_lim["ladder"]
                    elif rep_disk.get("ladder"):
                        res["ladder"] = self._normalize_report_ladder(rep_disk["ladder"])
                if not res.get("dt_list"):
                    if arc_lim.get("dt_list"):
                        res["dt_list"] = arc_lim["dt_list"]
                    elif rep_disk.get("limit_down_list"):
                        res["dt_list"] = rep_disk["limit_down_list"]
                for k in ("yzt_winners", "yzt_losers", "zb_list"):
                    if not res.get(k) and arc_lim.get(k):
                        res[k] = arc_lim[k]
                if not res.get("available") and rep_disk.get("limit_up") is not None:
                    res["available"] = True
                    for k in ("limit_up", "limit_down", "broken", "seal_rate", "max_board", "continuous",
                              "first_board", "prev_limit_up", "promotion_rate", "prev_zt_avg_pct",
                              "prev_zt_up_ratio", "prev_lianban_avg_pct", "industries"):
                        if res.get(k) is None and rep_disk.get(k) is not None:
                            res[k] = rep_disk[k]
                if res.get("available"):
                    self._disk_save(self._disk_path(f"pools_{d}.json"), res)
            return res

        with ThreadPoolExecutor(2) as ex:
            ft = ex.submit(_day_summary, today, is_today_hist, True)
            fp = ex.submit(_day_summary, prev, True, True) if prev else None
            lim_today = ft.result()
            lim_prev = fp.result() if fp else {"available": False}

        t_lad = {int(g["board"]): g for g in (lim_today.get("ladder") or []) if g.get("board")}
        p_lad = {int(g["board"]): g for g in (lim_prev.get("ladder") or []) if g.get("board")}
        all_boards = sorted(set(t_lad) | set(p_lad), reverse=True)
        ladder_compare = []
        for b in all_boards:
            tg = t_lad.get(b) or {}
            pg = p_lad.get(b) or {}
            tc = int(tg.get("count") or 0)
            pc = int(pg.get("count") or 0)
            ladder_compare.append({
                "board": b,
                "today_count": tc,
                "prev_count": pc,
                "delta": tc - pc,
                "today_top": [s.get("name") for s in (tg.get("stocks") or [])[:3] if s.get("name")],
                "prev_top": [s.get("name") for s in (pg.get("stocks") or [])[:3] if s.get("name")],
            })

        zt_theme_compare = compare_zt_themes(lim_today.get("industries") or [], lim_prev.get("industries") or [])
        return {
            "today": lim_today,
            "prev": lim_prev,
            "zt_theme_compare": zt_theme_compare,
            "ladder_compare": ladder_compare,
        }

    def _attach_prev_breadth(self, cur: Dict[str, Any], prev: Optional[str]) -> Dict[str, Any]:
        prev_up_ratio = None
        prev_up = None
        prev_down = None
        prev_flat = None
        prev_gt5 = None
        prev_lt5 = None
        prev_median = None
        prev_dist = None
        if prev:
            prev_arc = self._disk_load(self._disk_path(f"prev_close_{prev}.json")) or {}
            prev_br = prev_arc.get("breadth") or {}
            if prev_br.get("available"):
                prev_up_ratio = prev_br.get("up_ratio")
                prev_up = prev_br.get("up")
                prev_down = prev_br.get("down")
                prev_flat = prev_br.get("flat")
                prev_gt5 = prev_br.get("gt5")
                prev_lt5 = prev_br.get("lt5")
                prev_median = prev_br.get("median_pct_est")
                if prev_br.get("distribution"):
                    prev_dist = prev_br.get("distribution")
            else:
                snap = self._disk_load(os.path.join(REPORT_DIR, f"snapshot_{prev}.json")) or {}
                if snap.get("available"):
                    prev_up_ratio = snap.get("up_ratio")
                    prev_up = snap.get("up")
                    prev_down = snap.get("down")
                else:
                    rev = self._disk_load(os.path.join(REPORT_DIR, f"review_{prev}.json")) or {}
                    r_br = rev.get("breadth") or {}
                    if r_br.get("available"):
                        prev_up_ratio = r_br.get("up_ratio")
                        prev_up = r_br.get("up")
                        prev_down = r_br.get("down")

        cur["prev_available"] = prev_up_ratio is not None
        cur["prev_up_ratio"] = prev_up_ratio
        cur["prev_up"] = prev_up
        cur["prev_down"] = prev_down
        cur["prev_flat"] = prev_flat
        cur["prev_gt5"] = prev_gt5
        cur["prev_lt5"] = prev_lt5
        cur["prev_median_pct_est"] = prev_median
        cur["prev_distribution"] = prev_dist
        cur["prev_distribution_available"] = bool(prev_dist)
        return cur

    # ---------- 3. 全A实时涨跌分布 + 昨日存档 ----------
    def fetch_breadth(self, today: str, prev: Optional[str], is_replay: bool = False) -> Dict[str, Any]:
        if is_replay:
            arc = self._disk_load(self._disk_path(f"prev_close_{today}.json")) or {}
            cur = dict(arc.get("breadth") or {})
            if not cur.get("available"):
                snap = self._disk_load(os.path.join(REPORT_DIR, f"snapshot_{today}.json")) or {}
                if snap.get("available"):
                    cur = {
                        "available": True,
                        "up": snap.get("up"),
                        "down": snap.get("down"),
                        "flat": snap.get("flat"),
                        "up_ratio": snap.get("up_ratio"),
                        "gt5": snap.get("gt5"),
                        "lt5": snap.get("lt5"),
                        "median_pct_est": snap.get("median_pct"),
                        "distribution": snap.get("distribution") or [],
                    }
            if not cur.get("available"):
                rev = self._disk_load(os.path.join(REPORT_DIR, f"review_{today}.json")) or {}
                r_br = rev.get("breadth") or {}
                if r_br.get("available"):
                    cur = dict(r_br)
            if not cur.get("available"):
                return {"available": False, "reason": f"历史日 {today} 未存档全A涨跌分布"}
            return self._attach_prev_breadth(cur, prev)

        js = self._get_json(f"https://push2ex.eastmoney.com/getTopicZDFenBu?{UT}", timeout=8)
        fb = ((js or {}).get("data") or {}).get("fenbu") or []
        cur = parse_zdfenbu(fb)
        if not cur.get("available"):
            return cur
        return self._attach_prev_breadth(cur, prev)

    # ---------- 4. 大盘主力资金分时 & 昨日对比 ----------
    def fetch_capital_flow(self, today: str, prev: Optional[str], is_replay: bool = False) -> Dict[str, Any]:
        if is_replay:
            arc = self._disk_load(self._disk_path(f"prev_close_{today}.json")) or {}
            arc_cf = arc.get("capital_flow") or {}
            day_js = self._get_json(
                "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
                "?lmt=60&klt=101&secid=1.000001&secid2=0.399001&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56",
                timeout=8.0,
            )
            day_lines = ((day_js or {}).get("data") or {}).get("klines") or []
            cur_row: Dict[str, Any] = {}
            prev_row: Dict[str, Any] = {}
            for line in day_lines:
                p = str(line).split(",")
                if len(p) < 6:
                    continue
                d_s = p[0].strip()[:10]
                vals = [_f(x) for x in p[1:6]]
                if vals[0] is None:
                    continue
                item = {
                    "date": d_s,
                    "main_yi": _r(vals[0] / 1e8, 2),
                    "small_yi": _r(vals[1] / 1e8, 2) if vals[1] is not None else None,
                    "medium_yi": _r(vals[2] / 1e8, 2) if vals[2] is not None else None,
                    "large_yi": _r(vals[3] / 1e8, 2) if vals[3] is not None else None,
                    "super_yi": _r(vals[4] / 1e8, 2) if vals[4] is not None else None,
                }
                if d_s == today:
                    cur_row = item
                elif (prev and d_s == prev) or (d_s < today and (not prev or prev_row.get("date") != prev)):
                    prev_row = item
            if not cur_row and arc_cf.get("main_yi") is not None:
                cur_row = {
                    "date": today,
                    "main_yi": arc_cf.get("main_yi"),
                    "super_yi": arc_cf.get("super_yi"),
                    "small_yi": arc_cf.get("small_yi"),
                }
            if not cur_row:
                cf_fb = self._fallback_core_capital_flow(today, is_replay=True)
                if cf_fb:
                    return cf_fb
                return {"available": False, "prev_main_yi": prev_row.get("main_yi"), "series": []}
            return {
                "available": True,
                "time": "15:00",
                "main_yi": cur_row.get("main_yi"),
                "super_yi": cur_row.get("super_yi"),
                "large_yi": cur_row.get("large_yi"),
                "medium_yi": cur_row.get("medium_yi"),
                "small_yi": cur_row.get("small_yi"),
                "prev_date": prev_row.get("date"),
                "prev_main_yi": prev_row.get("main_yi"),
                "prev_super_yi": prev_row.get("super_yi"),
                "prev_small_yi": prev_row.get("small_yi"),
                "series": [],
            }

        with ThreadPoolExecutor(2) as ex:
            f_min = ex.submit(
                self._get_json,
                "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
                "?lmt=0&klt=1&secid=1.000001&secid2=0.399001&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56",
                8.0,
            )
            f_day = ex.submit(
                self._get_json,
                "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
                "?lmt=6&klt=101&secid=1.000001&secid2=0.399001&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56",
                8.0,
            )
            min_js, day_js = f_min.result(), f_day.result()

        min_lines = ((min_js or {}).get("data") or {}).get("klines") or []
        parsed_min = []
        for line in min_lines:
            p = str(line).split(",")
            if len(p) < 6:
                continue
            dt_s = p[0].strip()
            hm = dt_s.split(" ", 1)[1][:5] if " " in dt_s else dt_s[:5]
            vals = [_f(x) for x in p[1:6]]
            if vals[0] is None:
                continue
            parsed_min.append({
                "time": hm,
                "main_yi": _r(vals[0] / 1e8, 2),
                "small_yi": _r(vals[1] / 1e8, 2) if vals[1] is not None else None,
                "medium_yi": _r(vals[2] / 1e8, 2) if vals[2] is not None else None,
                "large_yi": _r(vals[3] / 1e8, 2) if vals[3] is not None else None,
                "super_yi": _r(vals[4] / 1e8, 2) if vals[4] is not None else None,
            })

        day_lines = ((day_js or {}).get("data") or {}).get("klines") or []
        prev_row: Dict[str, Any] = {}
        for line in day_lines:
            p = str(line).split(",")
            if len(p) < 6:
                continue
            d_s = p[0].strip()[:10]
            if (prev and d_s == prev) or (not prev and d_s < today) or (prev and d_s < today and not prev_row):
                vals = [_f(x) for x in p[1:6]]
                if vals[0] is not None:
                    prev_row = {
                        "date": d_s,
                        "main_yi": _r(vals[0] / 1e8, 2),
                        "small_yi": _r(vals[1] / 1e8, 2) if vals[1] is not None else None,
                        "super_yi": _r(vals[4] / 1e8, 2) if vals[4] is not None else None,
                    }

        if not parsed_min:
            cf_fb = self._fallback_core_capital_flow(today, is_replay=False)
            if cf_fb:
                if not cf_fb.get("prev_main_yi") and prev_row.get("main_yi") is not None:
                    cf_fb["prev_main_yi"] = prev_row.get("main_yi")
                return cf_fb
            return {"available": False, "prev_main_yi": prev_row.get("main_yi")}

        last = parsed_min[-1]
        series = [pt for idx, pt in enumerate(parsed_min) if pt["time"].endswith(("0", "5")) or idx == len(parsed_min) - 1]
        return {
            "available": True,
            "time": last["time"],
            "main_yi": last["main_yi"],
            "super_yi": last["super_yi"],
            "large_yi": last["large_yi"],
            "medium_yi": last["medium_yi"],
            "small_yi": last["small_yi"],
            "prev_date": prev_row.get("date"),
            "prev_main_yi": prev_row.get("main_yi"),
            "prev_super_yi": prev_row.get("super_yi"),
            "prev_small_yi": prev_row.get("small_yi"),
            "series": series,
        }

    def _fallback_core_capital_flow(self, today: str, is_replay: bool = False) -> Optional[Dict[str, Any]]:
        """东财 push2/push2his 断连时，优先回退至同花顺全A 90行业全覆盖资金流汇总（消除新浪正向偏差）"""
        sm = getattr(self, "smart_money_engine", None)
        if sm is None:
            return None
        try:
            cf = sm.get_market_core_flow(target_date=today if is_replay else None)
            if not cf or not cf.get("available"):
                return None
            if is_replay and cf.get("trade_date") != today:
                return None
            ths = cf.get("ths_flow") or {}
            if ths.get("available"):
                return {
                    "available": True,
                    "source": "ths_full",
                    "time": cf.get("realtime_time") or ("15:00" if is_replay else "日内汇总"),
                    "main_yi": ths.get("total_net_yi"),
                    "super_yi": None,
                    "in_yi": ths.get("total_in_yi"),
                    "out_yi": ths.get("total_out_yi"),
                    "prev_date": cf.get("prev_date"),
                    "prev_main_yi": cf.get("prev_ths_net_yi"),
                    "prev_super_yi": None,
                    "sample_count": ths.get("total_stocks"),
                    "series": [],
                }
            em = cf.get("em_flow") or {}
            if em.get("main_yi") is not None or em.get("total_net_yi") is not None:
                return {
                    "available": True,
                    "source": "em_full",
                    "time": "15:00" if is_replay else "日内汇总",
                    "main_yi": em.get("main_yi") if em.get("main_yi") is not None else em.get("total_net_yi"),
                    "super_yi": em.get("super_yi"),
                    "small_yi": em.get("small_yi"),
                    "prev_date": cf.get("prev_date"),
                    "prev_main_yi": cf.get("prev_ths_net_yi"),
                    "prev_super_yi": None,
                    "series": [],
                }
            return None
        except Exception as e:
            logger.debug("core capital flow fallback failed: %s", e)
            return None

    def _fetch_board_kline_65(self, sym: str) -> List[List[Any]]:
        if not sym:
            return []
        def _load():
            qjs = self._get_json(
                f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,66,qfq",
                timeout=6.0, attempts=2, headers={"Referer": "https://gu.qq.com/"},
            )
            return (((qjs or {}).get("data") or {}).get(sym) or {}).get("day") or None
        return self._cached(f"bk_kline:{sym}", 180, _load) or []

    def _fetch_board_members(self, board_code: str, stock_count: Optional[int] = None) -> List[Dict[str, Any]]:
        if not board_code or not str(board_code).startswith("pt"):
            return []
        def _load():
            qq_headers = {"Referer": "https://gu.qq.com/"}
            u_turn = f"https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList?board_code={board_code}&sort_type=turnover&direct=down&offset=0&count=120"
            r1 = self._get_json(u_turn, timeout=6.0, attempts=2, headers=qq_headers)
            rows = list(((r1 or {}).get("data") or {}).get("rank_list") or [])
            if stock_count and stock_count > 120:
                u_pct = f"https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList?board_code={board_code}&sort_type=priceRatio&direct=down&offset=0&count=40"
                r2 = self._get_json(u_pct, timeout=5.0, attempts=1, headers=qq_headers)
                seen_c = {str(x.get("code") or "") for x in rows if isinstance(x, dict)}
                for item in ((r2 or {}).get("data") or {}).get("rank_list") or []:
                    if isinstance(item, dict) and str(item.get("code") or "") not in seen_c:
                        rows.append(item)
            return rows or None
        return self._cached(f"bk_members:{board_code}", 90, _load) or []

    # ---------- 5. 热点题材 / 资金净流入 / 主力主攻方向 ----------
    def fetch_themes_and_main_attack(
        self,
        prev: Optional[str],
        zt_ind_today: List[Dict[str, Any]],
        zt_stocks_today: Optional[List[str]] = None,
        zt_stock_map: Optional[Dict[str, Dict[str, Any]]] = None,
        market_turnover_yi: Optional[float] = None,
        total_zt_count: int = 0,
        target_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        if target_date:
            arc = self._disk_load(self._disk_path(f"prev_close_{target_date}.json")) or {}
            arc_th = arc.get("themes")
            if isinstance(arc_th, dict) and any(len(arc_th.get(k) or []) > 0 for k in ("main_attack", "concept_inflow", "industry_inflow")):
                prev_archive = self._disk_load(self._disk_path(f"prev_close_{prev}.json")) if prev else None
                out = identify_main_attack(
                    arc_th.get("concept_inflow") or [],
                    arc_th.get("concept_hot") or [],
                    arc_th.get("industry_inflow") or [],
                    arc_th.get("industry_hot") or [],
                    zt_ind_today,
                    prev_archive=prev_archive,
                    zt_stocks_today=zt_stocks_today,
                )
                if arc_th.get("main_attack"):
                    out["main_attack"] = arc_th["main_attack"]
                for k in ("concept_inflow", "concept_hot", "concept_outflow", "industry_inflow", "industry_hot", "industry_outflow"):
                    out[k] = arc_th.get(k) or []
                out["available"] = True
                out["prev_theme_note"] = f"已从 {target_date} 收盘快照还原当日主攻题材与大资金龙头结构。"
                return out

            return {
                "available": False,
                "main_attack": [],
                "concept_inflow": [],
                "concept_hot": [],
                "concept_outflow": [],
                "industry_inflow": [],
                "industry_hot": [],
                "industry_outflow": [],
                "prev_hot_tracking": [],
                "prev_theme_archive_available": False,
                "prev_theme_note": f"历史日 {target_date} 未存档当日板块与概念实时资金快照，以下严格隔离今日热点数据以免混淆。",
            }

        raw: Dict[str, List[Dict[str, Any]]] = {
            "concept_inflow": [], "concept_hot": [], "concept_outflow": [],
            "industry_inflow": [], "industry_hot": [], "industry_outflow": [],
        }
        qq_base = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
        qq_headers = {"Referer": "https://gu.qq.com/"}
        with ThreadPoolExecutor(3) as ex:
            f_hy2 = ex.submit(self._get_json, f"{qq_base}?board_type=hy2&sort_type=turnover&direct=down&offset=0&count=150", 6.0, 2, qq_headers)
            f_gn_t = ex.submit(self._get_json, f"{qq_base}?board_type=gn&sort_type=turnover&direct=down&offset=0&count=220", 6.0, 2, qq_headers)
            f_gn_p = ex.submit(self._get_json, f"{qq_base}?board_type=gn&sort_type=priceRatio&direct=down&offset=0&count=120", 6.0, 2, qq_headers)
            hy2_js = f_hy2.result()
            gn_t_js = f_gn_t.result()
            gn_p_js = f_gn_p.result()

        hy2_rows = _parse_qq_boards(((hy2_js or {}).get("data") or {}).get("rank_list") or [], "行业")
        gn_seen = set()
        gn_rows: List[Dict[str, Any]] = []
        for src in (gn_t_js, gn_p_js):
            for x in _parse_qq_boards(((src or {}).get("data") or {}).get("rank_list") or [], "概念"):
                c = x.get("code") or x.get("name")
                if c in gn_seen or _is_noise_concept(x.get("name", "")):
                    continue
                sc = x.get("stock_count")
                if sc is not None and (sc < 8 or sc > 350):
                    continue
                gn_seen.add(c)
                gn_rows.append(x)

        if hy2_rows or gn_rows:
            raw["industry_inflow"] = sorted(hy2_rows, key=lambda x: -(x.get("net_yi") if x.get("net_yi") is not None else -1e9))[:25]
            raw["industry_hot"] = sorted(hy2_rows, key=lambda x: -(x.get("pct") if x.get("pct") is not None else -1e9))[:25]
            raw["industry_outflow"] = sorted(hy2_rows, key=lambda x: (x.get("net_yi") if x.get("net_yi") is not None else 1e9))[:15]
            raw["concept_inflow"] = sorted(gn_rows, key=lambda x: -(x.get("net_yi") if x.get("net_yi") is not None else -1e9))[:40]
            raw["concept_hot"] = sorted(gn_rows, key=lambda x: -(x.get("pct") if x.get("pct") is not None else -1e9))[:40]
            raw["concept_outflow"] = sorted(gn_rows, key=lambda x: (x.get("net_yi") if x.get("net_yi") is not None else 1e9))[:12]
        else:
            base = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk"
            specs = {
                "concept_inflow": (f"{base}?page=1&num=45&sort=netamount&asc=0&fenlei=1", "概念"),
                "concept_hot": (f"{base}?page=1&num=45&sort=avg_changeratio&asc=0&fenlei=1", "概念"),
                "concept_outflow": (f"{base}?page=1&num=20&sort=netamount&asc=1&fenlei=1", "概念"),
                "industry_inflow": (f"{base}?page=1&num=25&sort=netamount&asc=0&fenlei=0", "行业"),
                "industry_hot": (f"{base}?page=1&num=25&sort=avg_changeratio&asc=0&fenlei=0", "行业"),
                "industry_outflow": (f"{base}?page=1&num=15&sort=netamount&asc=1&fenlei=0", "行业"),
            }
            with ThreadPoolExecutor(6) as ex:
                futs = {k: ex.submit(self._get_json, url, 8.0, 2, {"Referer": "https://finance.sina.com.cn/"}) for k, (url, _) in specs.items()}
                for k, fut in futs.items():
                    data = fut.result()
                    raw[k] = _parse_sina_boards(data if isinstance(data, list) else [], specs[k][1])

        prev_archive = self._disk_load(self._disk_path(f"prev_close_{prev}.json")) if prev else None
        out = identify_main_attack(
            raw["concept_inflow"],
            raw["concept_hot"],
            raw["industry_inflow"],
            raw["industry_hot"],
            zt_ind_today,
            prev_archive=prev_archive,
            zt_stocks_today=zt_stocks_today,
        )

        ma_list = out.get("main_attack") or []
        qq_boards = [b for b in ma_list if str(b.get("code") or "").startswith("pt")]
        if qq_boards:
            bench_klines: List[List[Any]] = []
            bk_klines: Dict[str, List[List[Any]]] = {}
            bk_members: Dict[str, List[Dict[str, Any]]] = {}
            with ThreadPoolExecutor(max_workers=6) as ex:
                f_bench = ex.submit(self._fetch_board_kline_65, "sh000001")
                f_kl = {b["code"]: ex.submit(self._fetch_board_kline_65, b["code"]) for b in qq_boards}
                f_mb = {b["code"]: ex.submit(self._fetch_board_members, b["code"], b.get("stock_count")) for b in qq_boards}
                bench_klines = f_bench.result()
                for c, fut in f_kl.items():
                    bk_klines[c] = fut.result()
                for c, fut in f_mb.items():
                    bk_members[c] = fut.result()

            enriched_ma: List[Dict[str, Any]] = []
            for b in ma_list:
                c = b.get("code") or ""
                roles = build_board_leadership_roles(bk_members.get(c, []), zt_stock_map=zt_stock_map)
                hist_stats = analyze_board_history_and_excess(
                    bk_klines.get(c, []),
                    bench_klines,
                    b,
                    market_turnover_yi=market_turnover_yi,
                    total_zt_count=total_zt_count,
                    early_zt_count=roles.get("early_zt_count", 0),
                    first_seal_time=roles.get("first_seal_time"),
                )
                merged_b = {**b, **hist_stats, **roles}
                enriched_ma.append(merged_b)
            out["main_attack"] = enriched_ma

        out["concept_outflow"] = [x for x in raw["concept_outflow"] if not _is_noise_concept(x.get("name", ""))][:12]
        out["industry_outflow"] = raw["industry_outflow"]
        out["available"] = any(len(raw[k]) > 0 for k in raw)
        if not out["prev_theme_archive_available"]:
            out["prev_theme_note"] = "板块昨日对比将在每日收盘自动存档后次日呈现；已实时加载近5日板块超额、放量环比与大资金龙头角色（过滤小微盘跟风）。"
        else:
            out["prev_theme_note"] = f"已加载昨日（{prev}）收盘板块基线，并实时结合近5日板块超额与大资金龙头角色（已屏蔽小票跟风）。"
        return out

    # ---------- 6. 核心指数与风格剪刀差 ----------
    def fetch_indices_and_style(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        if target_date:
            def _one(sym_name: Tuple[str, str]) -> Optional[Dict[str, Any]]:
                sym, cname = sym_name
                secid = ("1." if sym.startswith("sh") else "0.") + sym[2:]
                rows = [r for r in self._index_daily_kline(secid, 60) if r.get("date") and r["date"] <= target_date]
                if not rows or rows[-1]["date"] != target_date:
                    return None
                last = rows[-1]
                amt = last.get("amount")
                return {
                    "symbol": sym,
                    "name": cname,
                    "price": _r(last.get("close"), 2),
                    "pct": _r(last.get("pct"), 2),
                    "amount_yi": _r(amt / 1e8, 1) if amt is not None else None,
                }

            with ThreadPoolExecutor(4) as ex:
                indices = [r for r in ex.map(_one, INTRADAY_INDEX_CODES) if r is not None]
        else:
            codes = ",".join(c for c, _ in INTRADAY_INDEX_CODES)
            txt = self._get_text(f"https://qt.gtimg.cn/q={codes}", timeout=8.0, encoding="gbk")
            if not txt:
                return {"available": False, "indices": []}

            name_map = dict(INTRADAY_INDEX_CODES)
            indices = []
            for line in txt.strip().splitlines():
                if "=" not in line or "~" not in line:
                    continue
                var, body = line.split("=", 1)
                sym = var.replace("v_", "").strip()
                parts = body.strip('"; ').split("~")
                if len(parts) < 38:
                    continue
                price = _f(parts[3])
                pct = _f(parts[32])
                amt_wan = _f(parts[37])
                if price is None:
                    continue
                indices.append({
                    "symbol": sym,
                    "name": name_map.get(sym, parts[1]),
                    "price": _r(price, 2),
                    "pct": _r(pct, 2),
                    "amount_yi": _r(amt_wan / 1e4, 1) if amt_wan is not None else None,
                })

        imap = {x["symbol"]: x for x in indices}
        small = (imap.get("sh000852") or {}).get("pct")
        large = (imap.get("sh000016") or {}).get("pct")
        cyb = (imap.get("sz399006") or {}).get("pct")
        red = (imap.get("sh000922") or {}).get("pct")
        sh = (imap.get("sh000001") or {}).get("pct")

        small_vs_large = _r(small - large, 2) if (small is not None and large is not None) else None
        growth_vs_def = _r(cyb - red, 2) if (cyb is not None and red is not None) else None
        return {
            "available": len(indices) > 0,
            "indices": indices,
            "sh_pct": sh,
            "small_vs_large": small_vs_large,
            "small_vs_large_label": (
                "小盘题材占优" if small_vs_large is not None and small_vs_large > 0.5
                else ("大盘权重占优" if small_vs_large is not None and small_vs_large < -0.5 else "大小盘均衡")
            ),
            "growth_vs_def": growth_vs_def,
            "growth_vs_def_label": (
                "成长进攻占优" if growth_vs_def is not None and growth_vs_def > 0.5
                else ("红利防御占优" if growth_vs_def is not None and growth_vs_def < -0.5 else "风格均衡")
            ),
        }

    # ---------- 轨迹读写 & 收盘存档 ----------
    def load_timeline(self, d: str) -> List[Dict[str, Any]]:
        data = self._disk_load(self._disk_path(f"timeline_{d}.json"))
        return data if isinstance(data, list) else []

    @staticmethod
    def _slot_5m(hm: str) -> str:
        try:
            hh, mm = hm.split(":")
            m = int(mm) // 5 * 5
            return f"{int(hh):02d}:{m:02d}"
        except Exception:
            return hm

    def record_timeline_point(self, d: str, payload: Dict[str, Any], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        now = now or now_cn()
        phase = payload.get("phase")
        if phase not in ("trading_am", "trading_pm"):
            return self.load_timeline(d)
        slot = self._slot_5m(now.strftime("%H:%M"))
        sc = (payload.get("sentiment") or {}).get("score")
        lim = (payload.get("limits") or {}).get("today") or {}
        br = payload.get("breadth") or {}
        cf = payload.get("capital_flow") or {}
        tv = payload.get("turnover") or {}
        pt = {
            "time": slot,
            "score": sc,
            "up_ratio": br.get("up_ratio"),
            "limit_up": lim.get("limit_up"),
            "limit_down": lim.get("limit_down"),
            "broken": lim.get("broken"),
            "seal_rate": lim.get("seal_rate"),
            "prev_zt_avg_pct": lim.get("prev_zt_avg_pct"),
            "same_time_ratio": tv.get("same_time_ratio"),
            "main_yi": cf.get("main_yi"),
        }
        path = self._disk_path(f"timeline_{d}.json")
        with self._disk_lock:
            pts = self.load_timeline(d)
            if pts and pts[-1].get("time") == slot:
                pts[-1] = pt
            else:
                pts = [x for x in pts if x.get("time") != slot]
                pts.append(pt)
                pts.sort(key=lambda x: x.get("time") or "")
            self._disk_save(path, pts)
        return pts

    def archived_intraday_dates(self) -> Dict[str, List[str]]:
        if not os.path.isdir(self.cache_dir):
            return {"full": [], "prev_close": [], "timeline": []}
        names = os.listdir(self.cache_dir)

        def _pick(prefix: str) -> List[str]:
            return sorted(
                (f[len(prefix):len(prefix) + 10] for f in names if f.startswith(prefix) and f.endswith(".json") and len(f) >= len(prefix) + 15),
                reverse=True,
            )

        return {"full": _pick("full_"), "prev_close": _pick("prev_close_"), "timeline": _pick("timeline_")}

    def archive_close_snapshot(self, force: bool = False, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """收盘后归档当日热点/资金/宽度/情绪基线及完整全貌, 供次日对比与历史复盘"""
        now = now or now_cn()
        cal = self.resolve_dates(now)
        d = cal["today"]
        if not force and d == now.strftime("%Y-%m-%d") and now.time() < dtime(15, 2):
            return None
        path = self._disk_path(f"prev_close_{d}.json")
        full_path = self._disk_path(f"full_{d}.json")
        if not force and os.path.exists(path) and os.path.exists(full_path):
            return self._disk_load(path)
        rep = self.build_intraday(force=True, now=now)
        snap = {
            "date": d,
            "archived_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "breadth": rep.get("breadth"),
            "sentiment": rep.get("sentiment"),
            "capital_flow": {k: (rep.get("capital_flow") or {}).get(k) for k in ("main_yi", "super_yi", "small_yi")},
            "themes": {
                k: (rep.get("themes") or {}).get(k) or []
                for k in ("main_attack", "concept_inflow", "concept_hot", "concept_outflow", "industry_inflow", "industry_hot", "industry_outflow")
            },
            "limits_today": rep.get("limits", {}).get("today"),
        }
        self._disk_save(path, snap)
        self._disk_save(full_path, rep)
        return snap

    # ---------- 主装配入口 ----------
    def build_intraday(
        self,
        force: bool = False,
        now: Optional[datetime] = None,
        target_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_orig = now
        is_live_call = (now_orig is None and target_date is None)
        # 实时快路径：先检查内存/磁盘 SWR 快照，绝不在 SWR 命中前同步调用 resolve_dates() 打东财网络！
        if is_live_call and not force:
            now_fast = now_cn()
            now_ts = time.time()
            # 根据上海时间与A股交易日历快速判定盘中/盘后 TTL（与 _phase_info 保持一致）
            t_hm = now_fast.time()
            in_session_fast = (
                is_cn_trading_day(now_fast.date())
                and (dtime(9, 25) <= t_hm <= dtime(11, 35) or dtime(12, 55) <= t_hm <= dtime(15, 5))
            )
            fast_ttl = 20.0 if in_session_fast else 180.0
            latest_mem: Optional[Tuple[float, Dict[str, Any]]] = None
            with self._mem_lock:
                for mk, mv in self._mem.items():
                    if mk.startswith("intraday:") and isinstance(mv[1], dict):
                        if latest_mem is None or mv[0] > latest_mem[0]:
                            latest_mem = mv
            if latest_mem is not None and (now_ts - latest_mem[0]) < fast_ttl:
                return latest_mem[1]
            stale_snap = latest_mem[1] if latest_mem is not None else self._disk_load(self._disk_path("live_latest.json"))
            if isinstance(stale_snap, dict) and stale_snap.get("type") == "intraday":
                self._trigger_live_swr_refresh()
                out = dict(stale_snap)
                out["stale_refreshing"] = True
                return out

        now = now or now_cn()
        cal = self.resolve_dates(now)
        if target_date and target_date != cal["today"]:
            datetime.strptime(target_date, "%Y-%m-%d")
            if target_date < cal["today"]:
                return self._build_intraday_replay(target_date, cal, force=force, now=now)

        today, prev, phase = cal["today"], cal["prev"], cal["phase"]
        ttl = 20.0 if phase in ("trading_am", "trading_pm") else 180.0
        key = f"intraday:{today}"

        def _compute() -> Dict[str, Any]:
            t0 = time.time()
            prio = get_request_priority()

            def _p(fn, *args):
                with request_priority(prio):
                    return fn(*args)

            with ThreadPoolExecutor(5) as ex:
                f_tv = ex.submit(_p, self.fetch_turnover_comparison, today, prev)
                f_lim = ex.submit(_p, self.fetch_limit_comparison, today, prev)
                f_br = ex.submit(_p, self.fetch_breadth, today, prev)
                f_cf = ex.submit(_p, self.fetch_capital_flow, today, prev)
                f_idx = ex.submit(_p, self.fetch_indices_and_style)
                turnover = f_tv.result()
                limits = f_lim.result()
                breadth = f_br.result()
                capital_flow = f_cf.result()
                indices_style = f_idx.result()

            lim_today = limits.get("today") or {}
            lim_prev = limits.get("prev") or {}
            zt_names = [s.get("name") for g in (lim_today.get("ladder") or []) for s in (g.get("stocks") or []) if s.get("name")]
            themes = self.fetch_themes_and_main_attack(
                prev,
                lim_today.get("industries") or [],
                zt_stocks_today=zt_names,
                zt_stock_map=lim_today.get("zt_stock_map"),
                market_turnover_yi=turnover.get("today_cum_yi"),
                total_zt_count=int(lim_today.get("limit_up") or 0),
            )

            score_today = compute_sentiment_score(lim_today, breadth, turnover, capital_flow, themes, is_prev=False)
            # 昨日对照分优先读取昨日收盘完整归档的 6 维同口径得分，无归档再降级重算
            prev_full_arc = self._disk_load(self._disk_path(f"full_{prev}.json")) if prev else None
            if isinstance(prev_full_arc, dict) and (prev_full_arc.get("sentiment") or {}).get("available"):
                score_prev = prev_full_arc["sentiment"]
            else:
                score_prev = compute_sentiment_score(lim_prev, breadth, turnover, capital_flow, themes, is_prev=True)

            timeline = self.load_timeline(today)
            prev_timeline = self.load_timeline(prev) if prev else []
            prelim = {
                "phase": phase,
                "sentiment": score_today,
                "limits": limits,
                "breadth": breadth,
                "capital_flow": capital_flow,
                "turnover": turnover,
            }
            if phase in ("trading_am", "trading_pm"):
                timeline = self.record_timeline_point(today, prelim, now=now)

            decision = evaluate_participation_decision(
                turnover, lim_today, lim_prev, breadth, capital_flow, indices_style,
                themes, score_today, score_prev, timeline,
            )
            compare_rows = _build_compare_rows(
                turnover, lim_today, lim_prev, breadth, capital_flow, score_today, score_prev,
            )

            return {
                "type": "intraday",
                "version": "4.1.0",
                "is_replay": False,
                "date": today,
                "weekday": _weekday(today),
                "prev_date": prev,
                "prev_weekday": _weekday(prev) if prev else None,
                "phase": phase,
                "phase_label": cal["phase_label"],
                "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "color_rule": "红涨绿跌",
                "decision": decision,
                "sentiment": {
                    **score_today,
                    "prev_score": score_prev.get("score"),
                    "prev_label": score_prev.get("label"),
                    "prev_used_dims": score_prev.get("used_dims"),
                    "delta": decision.get("delta_score"),
                },
                "compare_rows": compare_rows,
                "turnover": turnover,
                "limits": limits,
                "breadth": breadth,
                "capital_flow": capital_flow,
                "themes": themes,
                "indices_style": indices_style,
                "timeline": timeline,
                "prev_timeline": prev_timeline,
                "elapsed_sec": round(time.time() - t0, 2),
                "disclaimer": "本页面所有情绪温度分、风控闸门与参与建议均为盘面客观指标规则评估，不构成未来涨跌概率预测或投资建议。",
            }

        with self._build_lock:
            res = self._cached(key, ttl, _compute, force=force)
        if is_live_call and isinstance(res, dict) and res.get("type") == "intraday":
            self._disk_save(self._disk_path("live_latest.json"), res)
            realtime_hub.publish("intraday", updated_at=res.get("generated_at"))
        return res

    def _trigger_live_swr_refresh(self) -> None:
        with self._swr_refresh_lock:
            if self._swr_refreshing:
                return
            self._swr_refreshing = True

        def _worker() -> None:
            try:
                with request_priority("background"):
                    self.build_intraday(force=True)
            except Exception as exc:
                logger.warning("intraday SWR background refresh failed: %s", exc)
            finally:
                with self._swr_refresh_lock:
                    self._swr_refreshing = False

        threading.Thread(target=_worker, daemon=True, name="intraday-swr-refresh").start()

    def _resolve_prev_for_replay(self, target_date: str, cal: Dict[str, Any]) -> Optional[str]:
        dates = list(cal.get("dates") or [])
        prev_list = [d for d in dates if d < target_date]
        if prev_list:
            return prev_list[-1]
        rows = self._index_daily_kline("1.000001", 120)
        longer = [r["date"] for r in rows if r.get("date") and r["date"] < target_date]
        return longer[-1] if longer else None

    def _build_intraday_replay(
        self,
        target_date: str,
        cal: Dict[str, Any],
        force: bool = False,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        now = now or now_cn()
        key = f"intraday_replay:{target_date}"

        def _load() -> Dict[str, Any]:
            if not force:
                full_disk = self._disk_load(self._disk_path(f"full_{target_date}.json"))
                if isinstance(full_disk, dict) and full_disk.get("date") == target_date:
                    rep = dict(full_disk)
                    rep["is_replay"] = True
                    rep["replay_source"] = "full_archive"
                    rep["phase"] = "replay"
                    rep["phase_label"] = "历史完整归档复盘"
                    rep["replay_coverage"] = {
                        "source": "full_archive",
                        "label": "100% 完整收盘归档回放（全维度含盘中分时曲线、宽度、资金与主攻题材）",
                    }
                    return rep

            t0 = time.time()
            prev = self._resolve_prev_for_replay(target_date, cal)
            with ThreadPoolExecutor(5) as ex:
                f_tv = ex.submit(self.fetch_turnover_comparison, target_date, prev, True)
                f_lim = ex.submit(self.fetch_limit_comparison, target_date, prev, True)
                f_br = ex.submit(self.fetch_breadth, target_date, prev, True)
                f_cf = ex.submit(self.fetch_capital_flow, target_date, prev, True)
                f_idx = ex.submit(self.fetch_indices_and_style, target_date)
                turnover = f_tv.result()
                limits = f_lim.result()
                breadth = f_br.result()
                capital_flow = f_cf.result()
                indices_style = f_idx.result()

            lim_today = limits.get("today") or {}
            lim_prev = limits.get("prev") or {}
            zt_names = [s.get("name") for g in (lim_today.get("ladder") or []) for s in (g.get("stocks") or []) if s.get("name")]
            themes = self.fetch_themes_and_main_attack(
                prev,
                lim_today.get("industries") or [],
                zt_stocks_today=zt_names,
                zt_stock_map=lim_today.get("zt_stock_map"),
                market_turnover_yi=turnover.get("today_cum_yi"),
                total_zt_count=int(lim_today.get("limit_up") or 0),
                target_date=target_date,
            )

            score_today = compute_sentiment_score(lim_today, breadth, turnover, capital_flow, themes, is_prev=False)
            # 昨日对照分优先读取昨日收盘完整归档的 6 维同口径得分，无归档再降级重算
            prev_full_arc = self._disk_load(self._disk_path(f"full_{prev}.json")) if prev else None
            if isinstance(prev_full_arc, dict) and (prev_full_arc.get("sentiment") or {}).get("available"):
                score_prev = prev_full_arc["sentiment"]
            else:
                score_prev = compute_sentiment_score(lim_prev, breadth, turnover, capital_flow, themes, is_prev=True)

            timeline = self.load_timeline(target_date)
            prev_timeline = self.load_timeline(prev) if prev else []

            decision = evaluate_participation_decision(
                turnover, lim_today, lim_prev, breadth, capital_flow, indices_style,
                themes, score_today, score_prev, timeline,
            )
            compare_rows = _build_compare_rows(
                turnover, lim_today, lim_prev, breadth, capital_flow, score_today, score_prev,
            )

            has_tv_series = bool(turnover.get("series"))
            has_br = bool(breadth.get("available"))
            has_cf = bool(capital_flow.get("available"))
            has_th = bool(themes.get("available"))
            cov_parts = ["涨跌停/连板/昨涨停池:已回溯", "指数风格:已回溯"]
            cov_parts.append("成交额:" + ("分时对齐" if has_tv_series else "日度汇总"))
            cov_parts.append("涨跌分布:" + ("已还原" if has_br else "未存档"))
            cov_parts.append("主力资金:" + ("日频已还原" if has_cf else "未存档"))
            cov_parts.append("主攻题材:" + ("已还原" if has_th else "未存档"))

            return {
                "type": "intraday",
                "version": "4.1.0",
                "is_replay": True,
                "replay_source": "reconstructed",
                "replay_coverage": {
                    "source": "reconstructed",
                    "label": " · ".join(cov_parts),
                    "has_turnover_series": has_tv_series,
                    "has_breadth": has_br,
                    "has_capital_flow": has_cf,
                    "has_themes": has_th,
                },
                "date": target_date,
                "weekday": _weekday(target_date),
                "prev_date": prev,
                "prev_weekday": _weekday(prev) if prev else None,
                "phase": "replay",
                "phase_label": "历史收盘复盘",
                "generated_at": f"{target_date} 收盘复盘（还原于 {now.strftime('%H:%M:%S')}）",
                "color_rule": "红涨绿跌",
                "decision": decision,
                "sentiment": {
                    **score_today,
                    "prev_score": score_prev.get("score"),
                    "prev_label": score_prev.get("label"),
                    "prev_used_dims": score_prev.get("used_dims"),
                    "delta": decision.get("delta_score"),
                },
                "compare_rows": compare_rows,
                "turnover": turnover,
                "limits": limits,
                "breadth": breadth,
                "capital_flow": capital_flow,
                "themes": themes,
                "indices_style": indices_style,
                "timeline": timeline,
                "prev_timeline": prev_timeline,
                "elapsed_sec": round(time.time() - t0, 2),
                "disclaimer": "历史复盘模式：严格隔离未来数据，未存档维度的情绪权重已自动重归一化，不保证与盘中瞬间完全一致。",
            }

        with self._build_lock:
            return self._cached(key, 1800.0, _load, force=force)

    def sample_intraday(self) -> Optional[Dict[str, Any]]:
        """供调度器盘中定时保活并采样轨迹点（25s 内已有新算结果时直接复用，避免连续双算）"""
        try:
            with self._mem_lock:
                for k, (ts, val) in self._mem.items():
                    if k.startswith("intraday:") and (time.time() - ts) < 25.0 and isinstance(val, dict):
                        return val
            return self.build_intraday(force=True)
        except Exception as e:
            logger.warning("sample_intraday failed: %s", e)
            return None

