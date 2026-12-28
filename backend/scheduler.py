"""
后台数据保活与定时任务调度器 — v4.0 (任务注册表模式)

保留全部盘中/非交易时段/盘后定时行为，消除各引擎重复 try/except 样板。
"""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.cache_maintenance import prune_expired_snapshots
from core.cn_calendar import CN_HOLIDAYS, is_cn_trading_day, now_cn, to_cn_naive
from core.http_client import request_priority
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)

INDEX_SYMBOLS = ("sh000001", "sz399001", "sz399006", "sh000688")
INDEX_WARM_COUNTS = {"30": 100, "60": 130, "240": 250, "1200": 260}

TRADING_SESSIONS = ((dtime(9, 25), dtime(11, 35)), (dtime(12, 55), dtime(15, 5)))
POST_CLOSE_TIME = dtime(15, 5)
TICK_INTERVAL = 15
INTRADAY_FAST_QUOTE_INTERVAL = 20
INTRADAY_WARM_INTERVAL = 60
INTRADAY_IDLE_SLOW_INTERVAL = 240
OFFHOURS_WARM_INTERVAL = 600
AUTO_SCAN_LIMIT = 240
POSTCLOSE_CALIB_RETRY_BACKOFF = 600
POSTCLOSE_DEFAULT_RETRY_BACKOFF = 300
POSTCLOSE_MAX_RETRIES = 3
HOLIDAYS = CN_HOLIDAYS
NEWS_WARM_INTERVAL = 180

JobEntry = Tuple[str, Callable[[], None]]


class RefreshScheduler(threading.Thread):
    """常驻后台调度器: 保活 + 盘后自动任务, 所有失败仅记日志, 不影响正常接口"""

    def __init__(self, data_fetcher, scanner_engine, index_engine, ice_engine,
                 factor_engine=None, news_engine=None, market_report=None, intraday_engine=None,
                 prediction_journal=None, resonance_engine=None, rebound_picks_engine=None,
                 volume_pulse_engine=None, atlas_picker_engine=None, startup_grace_seconds: float = 90.0,
                 bottom_signal_engine=None, smart_money_engine=None,
                 signal_journal=None, cache_root: Optional[str] = None,
                 global_style_engine=None, volume_surge_engine=None):
        super().__init__(daemon=True, name="refresh-scheduler")
        self.fetcher = data_fetcher
        self.scanner = scanner_engine
        self.index = index_engine
        self.ice = ice_engine
        self.factor = factor_engine
        self.news = news_engine
        self.report = market_report
        self.intraday = intraday_engine
        self.journal = prediction_journal
        self.resonance = resonance_engine
        self.rebound_picks = rebound_picks_engine
        self.volume_pulse = volume_pulse_engine
        self.atlas_picker = atlas_picker_engine
        self.bottom_signal = bottom_signal_engine
        self.smart_money = smart_money_engine
        self.signal_journal = signal_journal
        self.global_style = global_style_engine
        self.volume_surge = volume_surge_engine
        self.cache_root = cache_root or os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
        self.startup_grace_seconds = max(0.0, float(startup_grace_seconds))
        self._started_at = time.monotonic()
        self._last_fast_quote_ts = 0.0
        self._last_intraday_ts = 0.0
        self._last_offhours_ts = 0.0
        self._last_news_ts = 0.0
        self._scan_date: Optional[date] = None
        self._calib_date: Optional[date] = None
        self._report_date: Optional[date] = None
        self._smart_money_date: Optional[date] = None
        self._maintenance_date: Optional[date] = None
        self._preopen_journal_date: Optional[date] = None
        self._pit_gap_date: Optional[date] = None
        self._calib_fail_ts = 0.0
        self._state_lock = threading.Lock()
        self._postclose_fail_meta: Dict[str, Tuple[date, float, int]] = {}
        self._stop = threading.Event()
        self._intraday_jobs: List[JobEntry] = []
        self._intraday_slow_jobs: List[JobEntry] = []
        self._offhours_jobs: List[JobEntry] = []
        self._slow_intraday_lock = threading.Lock()
        self._slow_intraday_running = False
        self._lane_lock = threading.Lock()
        self._running_lanes: set = set()
        self._job_last_run: Dict[str, float] = {}
        self._secondary_idx_cursor: int = 0
        self._register_default_jobs()

    def _register_default_jobs(self) -> None:
        # 盘中高频核心：仅保留单次 intraday_sample（避免旧版 intraday_build + intraday_sample 连续双算）
        if self.intraday is not None:
            self.register_intraday_job("intraday_sample", lambda: self.intraday.sample_intraday())
            self.register_offhours_job("intraday_build", lambda: self.intraday.build_intraday())
        if self.volume_pulse is not None:
            self.register_slow_intraday_job("volume_pulse_build", lambda: self.volume_pulse.build())
            self.register_offhours_job("volume_pulse_build", lambda: self.volume_pulse.build())
        if self.resonance is not None:
            self.register_slow_intraday_job("resonance_build", lambda: self.resonance.build())
            self.register_offhours_job("resonance_build", lambda: self.resonance.build())
        # 复盘日报与预判台账在盘中只读上一交易日收盘数据，无需盘中每分钟重算，仅在非交易时段与盘后/盘前更新
        if self.report is not None:
            def _warm_report() -> None:
                self.report.build_review()
                self.report.build_focus()
            self.register_offhours_job("report_build", _warm_report)
        if self.journal is not None:
            self.register_offhours_job("journal_sync", lambda: self.journal.sync_and_verify_all())
        # 慢车道重 IO 任务：按活跃 Tab 感知驱动，绝不阻塞高频采样与前台切 Tab
        if self.rebound_picks is not None:
            self.register_slow_intraday_job("rebound_picks_build", lambda: self.rebound_picks.build())
            self.register_offhours_job("rebound_picks_build", lambda: self.rebound_picks.build())
        if self.bottom_signal is not None:
            self.register_slow_intraday_job("bottom_signal_build", lambda: self.bottom_signal.build())
            self.register_offhours_job("bottom_signal_build", lambda: self.bottom_signal.build())
        if self.smart_money is not None:
            # 严禁在盘中定时任务使用 force=True 暴力穿透 240 股新浪资金流，改为遵循 SWR 缓存
            self.register_slow_intraday_job("smart_money_core_flow", lambda: self.smart_money.get_market_core_flow(force=False))
        if self.atlas_picker is not None:
            self.register_slow_intraday_job("atlas_build", lambda: self.atlas_picker.build(force=False))
        if self.volume_surge is not None:
            self.register_slow_intraday_job("volume_surge_scan", lambda: self.volume_surge.scan())

    # 慢车道任务 -> 对应实时频道映射（活跃时每 60s 刷新，未浏览时降频至 240s）
    _SLOW_JOB_CHANNELS: Dict[str, str] = {
        "volume_pulse_build": "volume_pulse",
        "resonance_build": "resonance",
        "rebound_picks_build": "rebound_picks",
        "bottom_signal_build": "bottom_signal",
        "smart_money_core_flow": "core_flow",
        "atlas_build": "atlas",
        "volume_surge_scan": "volume_surge",
    }

    def register_intraday_job(self, name: str, fn: Callable[[], None]) -> None:
        self._intraday_jobs.append((name, fn))

    def register_slow_intraday_job(self, name: str, fn: Callable[[], None]) -> None:
        self._intraday_slow_jobs.append((name, fn))

    def register_offhours_job(self, name: str, fn: Callable[[], None]) -> None:
        self._offhours_jobs.append((name, fn))

    @staticmethod
    def _run_jobs(jobs: List[JobEntry], phase: str) -> None:
        for name, fn in jobs:
            try:
                fn()
            except Exception as e:
                logger.warning("Scheduler %s job '%s' failed: %s", phase, name, e)

    def run(self) -> None:
        logger.info("RefreshScheduler started (tick=%ss, intraday=%ss, offhours=%ss)",
                    TICK_INTERVAL, INTRADAY_WARM_INTERVAL, OFFHOURS_WARM_INTERVAL)
        while not self._stop.wait(TICK_INTERVAL):
            try:
                self._tick()
            except Exception as e:
                logger.warning(f"RefreshScheduler tick error: {e}")

    def stop(self) -> None:
        self._stop.set()

    def _tick(self, now: Optional[datetime] = None) -> None:
        in_startup_grace = (
            now is None
            and self.startup_grace_seconds > 0
            and (time.monotonic() - self._started_at) < self.startup_grace_seconds
        )
        now = to_cn_naive(now)
        if not in_startup_grace:
            self._warm_news_if_due()

        if now.weekday() >= 5:
            return
        today = now.date()
        if today.isoformat() in HOLIDAYS or not is_cn_trading_day(today):
            return

        if now.time() >= POST_CLOSE_TIME and not in_startup_grace:
            if self._can_launch_postclose("scan", "_scan_date", today, POSTCLOSE_DEFAULT_RETRY_BACKOFF):
                self._launch_auto_scan(today)
            if self._can_launch_postclose("calib", "_calib_date", today, POSTCLOSE_CALIB_RETRY_BACKOFF):
                self._launch_postclose_calib(today)
            if self._can_launch_postclose("report", "_report_date", today, POSTCLOSE_DEFAULT_RETRY_BACKOFF):
                self._launch_postclose_report(today)
            if self._can_launch_postclose("smart_money", "_smart_money_date", today, POSTCLOSE_DEFAULT_RETRY_BACKOFF):
                self._launch_postclose_smart_money(today)
            if now.time() >= dtime(18, 5) and self._can_launch_postclose("pit_gap", "_pit_gap_date", today, POSTCLOSE_DEFAULT_RETRY_BACKOFF):
                self._launch_pit_gap_fill(today)
            with self._state_lock:
                should_maint = (
                    self.report is None
                    and self.signal_journal is not None
                    and self._maintenance_date != today
                )
                if should_maint:
                    self._maintenance_date = today
            if should_maint:
                threading.Thread(
                    target=lambda d=today: self._run_postclose_maintenance(d),
                    name="postclose-maintenance",
                    daemon=True,
                ).start()

        session = self._session(now)
        if session:
            now_epoch = time.time()
            if now_epoch - self._last_fast_quote_ts >= INTRADAY_FAST_QUOTE_INTERVAL:
                self._last_fast_quote_ts = now_epoch
                self._dispatch_lane("fast-quotes", self._warm_fast_quotes)
            if now_epoch - self._last_intraday_ts >= INTRADAY_WARM_INTERVAL:
                self._last_intraday_ts = now_epoch
                self.warm_intraday()
        elif time.time() - self._last_offhours_ts >= OFFHOURS_WARM_INTERVAL:
            self._last_offhours_ts = time.time()
            self._dispatch_lane("offhours-warm", self.warm_offhours)
            if self.report is not None and now.time() < dtime(9, 30):
                try:
                    with request_priority("background"):
                        self.report.build_focus()
                except Exception as e:
                    logger.warning(f"Scheduler focus rebuild failed: {e}")
            if (self.journal is not None and dtime(5, 30) <= now.time() < dtime(9, 25)
                    and self._preopen_journal_date != today):
                try:
                    with request_priority("background"):
                        self.journal.refresh_preopen_prediction(now=now)
                    self._preopen_journal_date = today
                    logger.info("Pre-open prediction refreshed with overnight US market")
                except Exception as e:
                    logger.warning(f"Scheduler preopen prediction failed: {e}")

    def _warm_news_if_due(self) -> None:
        if self.news is None or time.time() - self._last_news_ts < NEWS_WARM_INTERVAL:
            return
        self._last_news_ts = time.time()
        try:
            self.news.refresh_async()
        except Exception as e:
            logger.warning(f"Scheduler news refresh failed: {e}")

    @staticmethod
    def _session(now: datetime) -> Optional[str]:
        t = now.time()
        for i, (start, end) in enumerate(TRADING_SESSIONS):
            if start <= t <= end:
                return "morning" if i == 0 else "afternoon"
        return None

    def _dispatch_lane(self, lane_name: str, fn: Callable[[], None]) -> bool:
        """单飞异步车道派发：若同车道仍在执行则静默跳过，彻底杜绝定时任务堆积阻塞。"""
        with self._lane_lock:
            if lane_name in self._running_lanes:
                return False
            self._running_lanes.add(lane_name)

        def _worker() -> None:
            try:
                with request_priority("background"):
                    fn()
            except Exception as exc:
                logger.warning("Scheduler lane '%s' failed: %s", lane_name, exc)
            finally:
                with self._lane_lock:
                    self._running_lanes.discard(lane_name)

        threading.Thread(target=_worker, name=f"sched-{lane_name}", daemon=True).start()
        return True

    def _warm_fast_quotes(self) -> None:
        """极速轻量报价车道（每 20s）：仅刷新指数条与外围风格，低 QPS 并即时推送 SSE。"""
        with request_priority("background"):
            try:
                self.fetcher.get_market_indices(force=True)
            except TypeError:
                try:
                    self.fetcher.get_market_indices()
                except Exception as e:
                    logger.warning(f"Scheduler warm indices failed: {e}")
            except Exception as e:
                logger.warning(f"Scheduler warm indices failed: {e}")

            if self.global_style is not None:
                try:
                    self.global_style.get_snapshot(force=True)
                except Exception as e:
                    logger.warning(f"Scheduler warm global style failed: {e}")

    def _warm_intraday_macro_lane(self) -> None:
        """
        盘中大盘多周期并发保活车道：
        - 优先并发刷新主指数 sh000001 + 轮换 1 个次要指数（每 3 分钟全覆盖 4 指数，削减 50%+ 上游 K 线 QPS）
        - 全程标记 background 优先级，绝不抢占前台用户切换 Tab 的 VIP 通道。
        """
        with request_priority("background"):
            secondary = [s for s in INDEX_SYMBOLS if s != "sh000001"]
            picked = ["sh000001"]
            if secondary:
                picked.append(secondary[self._secondary_idx_cursor % len(secondary)])
                self._secondary_idx_cursor = (self._secondary_idx_cursor + 1) % len(secondary)
            for s in secondary:
                if s not in picked and realtime_hub.is_channel_active(f"macro:{s}", window_sec=180.0):
                    picked.append(s)

            def _warm_sym(sym: str) -> None:
                with request_priority("background"):
                    try:
                        self.index.analyze_index_macro(sym, scale="240")
                    except Exception as e:
                        logger.warning(f"Scheduler warm macro failed {sym}: {e}")
                    if self.ice is not None:
                        try:
                            self.ice.predict(sym)
                        except Exception as e:
                            logger.warning(f"Scheduler warm ice failed {sym}: {e}")

            with ThreadPoolExecutor(max_workers=min(3, len(picked))) as ex:
                list(ex.map(_warm_sym, picked))

    def warm_intraday(self) -> None:
        """
        盘中高频保活总入口（非阻塞错峰分车道，告别旧版 51 秒单线程瀑布）：
        1) 轻量报价与大盘多周期研判异步派发至独立车道（均标 background 优先级）；
        2) 核心盘中采样任务（如 intraday_sample 及外部注册任务）在独立非重叠线程执行；
        3) 慢车道重 IO 任务按前台活跃 Tab 需求驱动（活跃 60s / 未浏览 240s 降频）。
        """
        self._dispatch_lane("fast-quotes", self._warm_fast_quotes)
        self._dispatch_lane("intraday-macro", self._warm_intraday_macro_lane)

        if self._intraday_jobs:
            jobs_copy = list(self._intraday_jobs)
            has_only_builtin = all(name in ("intraday_sample", "intraday_build") for name, _ in jobs_copy)
            if has_only_builtin:
                self._dispatch_lane("intraday-core", lambda: self._run_jobs(jobs_copy, "intraday"))
            else:
                with request_priority("background"):
                    self._run_jobs(jobs_copy, "intraday")

        self._dispatch_slow_intraday_jobs()

    def _dispatch_slow_intraday_jobs(self) -> None:
        if not self._intraday_slow_jobs:
            return
        with self._slow_intraday_lock:
            if self._slow_intraday_running:
                return
            now_ts = time.time()
            due_jobs: List[JobEntry] = []
            for name, fn in self._intraday_slow_jobs:
                ch = self._SLOW_JOB_CHANNELS.get(name)
                is_active = (ch is None) or realtime_hub.is_channel_active(ch, window_sec=300.0)
                min_interval = INTRADAY_WARM_INTERVAL if is_active else INTRADAY_IDLE_SLOW_INTERVAL
                last_run = self._job_last_run.get(name, 0.0)
                if (now_ts - last_run) >= min_interval:
                    due_jobs.append((name, fn))
            if not due_jobs:
                return
            self._slow_intraday_running = True

        def _worker() -> None:
            try:
                with request_priority("background"):
                    for idx, (name, fn) in enumerate(due_jobs):
                        if self._stop.is_set():
                            break
                        if idx > 0:
                            if self._stop.wait(0.5):
                                break
                        try:
                            fn()
                            self._job_last_run[name] = time.time()
                        except Exception as e:
                            logger.warning("Scheduler intraday-slow job '%s' failed: %s", name, e)
            finally:
                with self._slow_intraday_lock:
                    self._slow_intraday_running = False

        threading.Thread(target=_worker, name="intraday-slow-lane", daemon=True).start()

    def warm_offhours(self) -> None:
        """非交易时段低频保活: 日/周K + 快照 + 研判/冰点结果"""
        with request_priority("background"):
            self._warm_headline()
            for sym in INDEX_SYMBOLS:
                for scale, count in (("240", 250), ("1200", 260)):
                    try:
                        self.index.fetch_index_kline(sym, scale=scale, count=count)
                    except Exception as e:
                        logger.warning(f"Scheduler offhours kline failed {sym}:{scale}: {e}")
            self._warm_analysis_results()
            self._run_jobs(self._offhours_jobs, "offhours")

    def _warm_headline(self) -> None:
        try:
            self.fetcher.get_market_indices()
        except Exception as e:
            logger.warning(f"Scheduler warm indices failed: {e}")

    def _warm_analysis_results(self) -> None:
        for sym in INDEX_SYMBOLS:
            try:
                self.index.analyze_index_macro(sym, scale="240")
            except Exception as e:
                logger.warning(f"Scheduler warm macro failed {sym}: {e}")
            try:
                self.ice.predict(sym)
            except Exception as e:
                logger.warning(f"Scheduler warm ice failed {sym}: {e}")

    def _can_launch_postclose(self, task_key: str, attr_name: str, target_day: date, backoff: float) -> bool:
        now_ts = time.time()
        with self._state_lock:
            if getattr(self, attr_name) == target_day:
                return False
            if task_key == "calib" and (now_ts - self._calib_fail_ts) < backoff:
                return False
            meta = self._postclose_fail_meta.get(task_key)
            if meta is not None:
                f_day, f_ts, f_cnt = meta
                if f_day == target_day:
                    if f_cnt >= POSTCLOSE_MAX_RETRIES:
                        return False
                    if (now_ts - f_ts) < backoff:
                        return False
            return True

    def _mark_postclose_failure(self, task_key: str, attr_name: str, target_day: date) -> None:
        now_ts = time.time()
        with self._state_lock:
            if getattr(self, attr_name) == target_day:
                setattr(self, attr_name, None)
            prev = self._postclose_fail_meta.get(task_key)
            prev_cnt = prev[2] if (prev is not None and prev[0] == target_day) else 0
            self._postclose_fail_meta[task_key] = (target_day, now_ts, prev_cnt + 1)
            if task_key == "calib":
                self._calib_fail_ts = now_ts

    def _launch_pit_gap_fill(self, target_day: date) -> None:
        """18:05 后（BaoStock 收盘数据就绪）检测本地 PIT 库缺口并自动增量补齐，未初始化 PIT 库时静默跳过。"""
        with self._state_lock:
            self._pit_gap_date = target_day

        def _run() -> None:
            try:
                if self._stop.is_set():
                    return
                from core.pit_baostock import run_incremental_gap_fill
                from core.pit_store import get_default_pit_store
                store = get_default_pit_store()
                if not store.exists():
                    return
                res = run_incremental_gap_fill(store, end_date=target_day.isoformat())
                status = res.get("status")
                if status == "ok":
                    logger.info(
                        "PIT incremental gap-fill finished: dates=%s rows=%s",
                        res.get("missing_dates"), res.get("rows_written"),
                    )
                    if int(res.get("rows_written") or 0) > 0 and self.factor_engine is not None:
                        try:
                            self.factor_engine.rebuild(incremental=True)
                            logger.info("Factor panel & atlas seed refreshed locally from PITStore after post-close sync")
                        except Exception as fe_exc:
                            logger.warning("Post-PIT factor panel refresh skipped: %s", fe_exc)
                elif status in ("partial_error", "error"):
                    logger.warning("PIT incremental gap-fill incomplete (status=%s); scheduling backoff retry", status)
                    self._mark_postclose_failure("pit_gap", "_pit_gap_date", target_day)
            except Exception as e:
                logger.warning("PIT incremental gap-fill failed: %s", e)
                self._mark_postclose_failure("pit_gap", "_pit_gap_date", target_day)

        threading.Thread(target=_run, name="pit-gap-fill", daemon=True).start()

    def _launch_auto_scan(self, scan_day: date) -> None:
        with self._state_lock:
            self._scan_date = scan_day

        def _run():
            try:
                if self._stop.is_set():
                    return
                logger.info(f"Auto market scan start (date={scan_day}, limit={AUTO_SCAN_LIMIT})")
                self.scanner.scan_market("ALL", limit_stocks=AUTO_SCAN_LIMIT)
                logger.info("Auto market scan finished")
            except Exception as e:
                logger.warning(f"Auto market scan failed: {e}")
                self._mark_postclose_failure("scan", "_scan_date", scan_day)

        threading.Thread(target=_run, name="auto-scan", daemon=True).start()

    def _launch_postclose_calib(self, calib_day: date) -> None:
        with self._state_lock:
            self._calib_date = calib_day

        def _run():
            failed = False

            def _note_failure(what: str, exc: Exception) -> None:
                nonlocal failed
                failed = True
                logger.warning("%s failed: %s", what, exc)

            try:
                if self._stop.is_set():
                    return
                logger.info(f"Post-close ice calibration start (date={calib_day})")
                for sym in INDEX_SYMBOLS:
                    if self._stop.is_set():
                        return
                    try:
                        self.ice.calibrate(sym)
                    except Exception as e:
                        _note_failure(f"Ice calibration {sym}", e)
                if self.factor is not None and not self._stop.is_set():
                    try:
                        # 确保盘后 15:15 之后再执行增量补拉，避免 15:05 上游日K未落全抢跑
                        cur_cn = now_cn()
                        if calib_day == cur_cn.date():
                            ready_dt = datetime.combine(calib_day, dtime(15, 15))
                            wait_s = (ready_dt - cur_cn).total_seconds()
                            if wait_s > 0:
                                if self._stop.wait(min(wait_s, 900.0)):
                                    return
                        if self._stop.is_set():
                            return
                        rep = self.factor.rebuild()
                        panel_obj = getattr(self.factor, "panel", None)
                        last_d = str(panel_obj.dates[-1])[:10] if (panel_obj is not None and len(panel_obj.dates) > 0) else ""
                        if calib_day == now_cn().date() and last_d and last_d < calib_day.isoformat():
                            raise RuntimeError(f"incremental panel lagging: last_date={last_d} < {calib_day.isoformat()}")
                        logger.info("Post-close factor rebuild finished: status=%s, last_date=%s", rep.get("status"), last_d)
                        if self.atlas_picker is not None and not self._stop.is_set():
                            threading.Thread(
                                target=lambda: self.atlas_picker.warm_recent_history_snapshots(
                                    days=5, pause_sec=1.5, yield_during_trading=False
                                ),
                                daemon=True,
                                name="postclose-atlas-history",
                            ).start()
                    except Exception as e:
                        _note_failure("Post-close factor rebuild", e)
            except Exception as e:
                _note_failure("Post-close calibration orchestration", e)
            if failed:
                self._mark_postclose_failure("calib", "_calib_date", calib_day)

        threading.Thread(target=_run, name="postclose-calib", daemon=True).start()

    def _launch_postclose_report(self, report_day: date) -> None:
        with self._state_lock:
            self._report_date = report_day
            if self.report is None:
                return

        def _run():
            try:
                if self._stop.is_set():
                    return
                logger.info(f"Post-close market report start (date={report_day})")
                try:
                    snap = self.report.archive_snapshot(force=True)
                    logger.info("Snapshot archived: %s", (snap or {}).get("date"))
                except Exception as e:
                    logger.warning(f"Snapshot archive failed: {e}")
                ready = datetime.combine(report_day, dtime(15, 30))
                wait = (ready - now_cn()).total_seconds()
                if wait > 0:
                    if self._stop.wait(min(wait, 30 * 60)):
                        return
                if self._stop.is_set():
                    return
                try:
                    self.report.build_review()
                    self.report.build_focus()
                    if self.intraday is not None:
                        self.intraday.archive_close_snapshot(force=True)
                    if self.volume_pulse is not None:
                        self.volume_pulse.archive_daily_snapshot(force=True)
                    if self.journal is not None:
                        self.journal.sync_and_verify_all()
                    self._run_postclose_maintenance(report_day)
                    logger.info("Post-close market report finished")
                except Exception as e:
                    logger.warning(f"Market report build failed: {e}")
                    self._mark_postclose_failure("report", "_report_date", report_day)
            except Exception as e:
                logger.warning(f"Post-close market report failed: {e}")
                self._mark_postclose_failure("report", "_report_date", report_day)

        threading.Thread(target=_run, name="postclose-report", daemon=True).start()

    def _launch_postclose_smart_money(self, sm_day: date) -> None:
        with self._state_lock:
            self._smart_money_date = sm_day
            if self.smart_money is None:
                return

        def _run():
            try:
                cur_cn = now_cn()
                if sm_day == cur_cn.date():
                    ready_dt = datetime.combine(sm_day, dtime(15, 10))
                    wait_s = (ready_dt - cur_cn).total_seconds()
                    if wait_s > 0:
                        if self._stop.wait(min(wait_s, 600.0)):
                            return
                if self._stop.is_set():
                    return
                res = self.smart_money.archive_postclose_market_flow(force=True)
                try:
                    self.smart_money.sync_eastmoney_market_history(force=False)
                except Exception:
                    pass
                if not res or not (res.get("archived") or res.get("available")):
                    raise RuntimeError("postclose smart money archive unavailable")
                logger.info(
                    "Post-close smart money archived: date=%s net=%s亿 locked=%s",
                    res.get("trade_date"), res.get("total_net_yi"), res.get("is_final_close"),
                )
            except Exception as e:
                logger.warning("Post-close smart money archive failed: %s", e)
                self._mark_postclose_failure("smart_money", "_smart_money_date", sm_day)

        threading.Thread(target=_run, name="postclose-smart-money", daemon=True).start()

    def _run_postclose_maintenance(self, trade_day: date) -> Dict[str, Any]:
        """盘后信号台账自动归档、历史信号回填验真与过期缓存快照清理"""
        day_str = trade_day.isoformat()
        self._maintenance_date = trade_day
        recorded = 0
        verify_res: Dict[str, Any] = {"checked": 0, "updated": 0, "completed": 0}
        prune_res: Dict[str, Any] = {"removed_count": 0}

        if self.signal_journal is not None:
            batch: List[Dict[str, Any]] = []
            # 1) 从内存已就绪的图谱选股结果收集主图谱命中信号（零额外网络请求）
            if self.atlas_picker is not None and hasattr(self.atlas_picker, "_get_cached_base"):
                try:
                    base = self.atlas_picker._get_cached_base()
                    if isinstance(base, dict):
                        sig_date = str(base.get("target_date") or day_str)[:10]
                        for c in (base.get("pool") or []):
                            pat = c.get("primary_pattern")
                            if pat and c.get("code"):
                                batch.append({
                                    "signal_date": sig_date,
                                    "module": "atlas",
                                    "code": str(c["code"]),
                                    "name": str(c.get("name") or c["code"]),
                                    "signal_type": str(pat),
                                    "score": c.get("score"),
                                    "entry_price": c.get("price"),
                                    "meta": {"board": c.get("board_name")},
                                })
                                if len(batch) >= 30:
                                    break
                except Exception as e:
                    logger.debug("Collect atlas signals failed: %s", e)

            # 2) 从选股雷达收集非演示的策略命中标的
            if self.scanner is not None and isinstance(getattr(self.scanner, "last_results", None), dict):
                try:
                    scan_items = [
                        r for r in (self.scanner.last_results.get("ALL") or [])
                        if isinstance(r, dict) and not r.get("is_demo") and (r.get("matched_strategies") or [])
                    ]
                    for r in scan_items[:30]:
                        pred = r.get("prediction") or {}
                        batch.append({
                            "signal_date": day_str,
                            "module": "scanner",
                            "code": str(r.get("code") or ""),
                            "name": str(r.get("name") or r.get("code") or ""),
                            "signal_type": str(r["matched_strategies"][0]),
                            "score": pred.get("bullish_score"),
                            "entry_price": r.get("price"),
                            "meta": {"strategies": r.get("matched_strategies")},
                        })
                except Exception as e:
                    logger.debug("Collect scanner signals failed: %s", e)

            if batch:
                try:
                    recorded = self.signal_journal.record_signals(batch)
                except Exception as e:
                    logger.warning("Signal journal record failed: %s", e)

            if self.fetcher is not None:
                try:
                    verify_res = self.signal_journal.verify_pending(
                        lambda c: self.fetcher.get_kline(c, period="daily", count=60),
                        max_items=200,
                    )
                except Exception as e:
                    logger.warning("Signal journal verify failed: %s", e)

        if self.cache_root and os.path.isdir(self.cache_root):
            try:
                prune_res = prune_expired_snapshots(self.cache_root, retention_days=180)
                if prune_res.get("removed_count"):
                    logger.info("Pruned %s expired cache snapshots", prune_res["removed_count"])
            except Exception as e:
                logger.warning("Cache maintenance failed: %s", e)

        return {"recorded": recorded, "verify": verify_res, "prune": prune_res}
