"""
全局服务容器与启动后台预热编排 (core.runtime)
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Callable, List, Tuple

from atlas_picker_engine import AtlasPickerEngine
from bottom_signal_engine import BottomSignalEngine
from core.http_client import request_priority
from data_fetcher import DataFetcher
from factor_engine import FactorEngine
from global_style_engine import GlobalStyleEngine
from ice_engine import IceEngine
from index_engine import IndexEngine
from intraday_engine import IntradaySentimentEngine
from intraday_t_engine import IntradayTEngine
from market_report import MarketReportEngine
from news_engine import news_engine
from prediction_journal import PredictionJournalEngine
from rebound_picks_engine import ReboundPicksEngine
from resonance_engine import ResonanceEngine
from scanner_engine import ScannerEngine
from signal_journal import SignalJournal
from smart_money_engine import SmartMoneyEngine
from us_index_engine import USIndexEngine
from volume_pulse_engine import VolumePulseEngine
from volume_surge_engine import VolumeSurgeEngine
from watchlist_engine import WatchlistEngine

logger = logging.getLogger("A-Stock-Quant-Server")

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_DIR = os.path.join(BACKEND_DIR, "eval_reports")
FRONTEND_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "frontend"))


class ServiceContainer:
    """集中装配全部算法与数据引擎，供 routers 与 scheduler 共享"""

    def __init__(self) -> None:
        self.data_fetcher = DataFetcher()
        self.factor_engine = FactorEngine(self.data_fetcher)
        self.scanner_engine = ScannerEngine(self.data_fetcher, self.factor_engine)
        self.index_engine = IndexEngine()
        self.us_index_engine = USIndexEngine()
        self.ice_engine = IceEngine()
        self.news_engine = news_engine
        self.market_report = MarketReportEngine(index_engine=self.index_engine, news_engine=self.news_engine)
        self.intraday_engine = IntradaySentimentEngine(market_report=self.market_report)
        self.prediction_journal = PredictionJournalEngine(market_report=self.market_report, news_engine=self.news_engine)
        self.resonance_engine = ResonanceEngine(index_engine=self.index_engine, intraday_engine=self.intraday_engine)
        self.rebound_picks_engine = ReboundPicksEngine(
            intraday_engine=self.intraday_engine,
            resonance_engine=self.resonance_engine,
            data_fetcher=self.data_fetcher,
        )
        self.volume_pulse_engine = VolumePulseEngine()
        self.volume_surge_engine = VolumeSurgeEngine(data_fetcher=self.data_fetcher)
        self.global_style_engine = GlobalStyleEngine()
        self.atlas_picker_engine = AtlasPickerEngine(
            index_engine=self.index_engine,
            resonance_engine=self.resonance_engine,
            intraday_engine=self.intraday_engine,
            rebound_picks_engine=self.rebound_picks_engine,
            data_fetcher=self.data_fetcher,
        )
        self.watchlist_engine = WatchlistEngine()
        self.signal_journal = SignalJournal()
        self.smart_money_engine = SmartMoneyEngine(data_fetcher=self.data_fetcher)
        self.watchlist_engine.smart_money_engine = self.smart_money_engine
        self.intraday_engine.smart_money_engine = self.smart_money_engine
        self.intraday_t_engine = IntradayTEngine(
            data_fetcher=self.data_fetcher,
            scanner_engine=self.scanner_engine,
            atlas_picker_engine=self.atlas_picker_engine,
        )
        self.bottom_signal_engine = BottomSignalEngine(
            index_engine=self.index_engine,
            ice_engine=self.ice_engine,
            intraday_engine=self.intraday_engine,
            volume_pulse_engine=self.volume_pulse_engine,
            news_engine=self.news_engine,
            global_style_engine=self.global_style_engine,
            market_report=self.market_report,
            data_fetcher=self.data_fetcher,
            resonance_engine=self.resonance_engine,
        )


services = ServiceContainer()


def _safe_run(name: str, fn: Callable[[], None]) -> None:
    try:
        with request_priority("background"):
            fn()
        logger.info("%s prewarm finished", name)
    except Exception as e:
        logger.warning("%s prewarm failed: %s", name, e)


def start_prewarm_threads(
    container: ServiceContainer = services,
    stagger_delays: Tuple[float, float, float] = (0.0, 6.0, 15.0),
) -> None:
    """
    分级错峰启动非阻塞后台预热线程，避免启动瞬间 14 路并发打爆腾讯/东财数据源：
    - Tier 1 (0s): 核心指数、风格、新闻、演示池
    - Tier 2 (+6s): 美股指数、盘中情绪、量价脉搏、六指数共振
    - Tier 3 (+15s 逐项错峰): 冰点校准、复盘日报、台账、反抽选股、图谱选股、因子面板
    """
    def _warm_factor() -> None:
        if container.factor_engine.panel_is_fresh():
            return
        container.factor_engine.rebuild(progress=lambda m: logger.info(f"factor prewarm: {m}"))

    def _warm_report() -> None:
        container.market_report.build_review()
        container.market_report.build_focus()

    tier1: List[Tuple[str, Callable[[], None]]] = [
        ("index-prewarm", container.index_engine.warm_all),
        ("global-style-prewarm", container.global_style_engine.get_snapshot),
        ("news-prewarm", lambda: container.news_engine.refresh(force=True)),
    ]
    tier2: List[Tuple[str, Callable[[], None]]] = [
        ("us-index-prewarm", container.us_index_engine.warm_all),
        ("intraday-prewarm", container.intraday_engine.build_intraday),
        ("volume-pulse-prewarm", container.volume_pulse_engine.build),
        ("resonance-prewarm", container.resonance_engine.build),
        ("smart-money-lhb-prewarm", container.smart_money_engine.get_market_org_leaderboard),
    ]
    def _warm_smart_money_core() -> None:
        from datetime import time as _dt
        from core.cn_calendar import is_cn_trading_day as _is_td, now_cn as _now_cn
        n = _now_cn()
        if _is_td(n.date()) and n.time() >= _dt(15, 10):
            container.smart_money_engine.archive_postclose_market_flow(force=False)
        else:
            container.smart_money_engine.get_market_core_flow()
        try:
            container.smart_money_engine.sync_eastmoney_market_history(force=False)
        except Exception:
            pass

    tier3: List[Tuple[str, Callable[[], None]]] = [
        ("ice-prewarm", container.ice_engine.warm_all),
        ("report-prewarm", _warm_report),
        ("journal-prewarm", container.prediction_journal.sync_and_verify_all),
        ("rebound-picks-prewarm", container.rebound_picks_engine.build),
        ("atlas-prewarm", container.atlas_picker_engine.build),
        ("bottom-signal-prewarm", container.bottom_signal_engine.build),
        ("volume-surge-prewarm", container.volume_surge_engine.warm_default),
        ("demo-prewarm", container.scanner_engine.ensure_demo_results),
        ("smart-money-core-flow-prewarm", _warm_smart_money_core),
        ("factor-prewarm", _warm_factor),
    ]

    d1, d2, d3 = stagger_delays
    t2_wait = max(0.0, float(d2) - float(d1))
    t3_wait = max(0.0, float(d3) - float(d2))

    def _spawn_group(jobs: List[Tuple[str, Callable[[], None]]], gap: float = 0.0) -> None:
        for idx, (name, fn) in enumerate(jobs):
            if gap > 0 and idx > 0:
                import time as _t
                _t.sleep(gap)
            threading.Thread(
                target=_safe_run,
                args=(name, fn),
                daemon=True,
                name=name,
            ).start()

    def _orchestrate() -> None:
        import time as _t
        if d1 > 0:
            _t.sleep(d1)
        _spawn_group(tier1)
        if t2_wait > 0:
            _t.sleep(t2_wait)
        _spawn_group(tier2)
        if t3_wait > 0:
            _t.sleep(t3_wait)
        _spawn_group(tier3, gap=1.5 if d3 > 0 else 0.0)
        # Tier 4 (最低优先级): 在全部实时服务预热完成后再等待 45s，静默预热近 15 个交易日历史快照
        if d3 > 0:
            _t.sleep(45.0)
        _spawn_group([("atlas-history-warm", lambda: container.atlas_picker_engine.warm_recent_history_snapshots(days=15))])

    threading.Thread(target=_orchestrate, daemon=True, name="prewarm-orchestrator").start()

