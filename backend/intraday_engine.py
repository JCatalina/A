"""
A股盘中数据分析与情绪监控引擎 — 兼容外观层 (v4.0.0)

核心职责已模块化拆分为 `engines/intraday/` 下的 6 个内聚子模块:
- utils: 常量、噪声过滤、主题族匹配与数值工具
- turnover: 同刻成交额对比与腾讯多日1m差分
- ecology: 23档涨跌分布与涨跌停/连板/昨涨停池统计
- themes: 申万/概念解析、5日超额、大资金角色分层与主攻三因子识别
- decision: 6维情绪温度、6大风控闸门与结构化对比表
- engine: IntradaySentimentEngine 主类
"""
from engines.intraday.decision import _build_compare_rows, compute_sentiment_score, evaluate_participation_decision
from engines.intraday.ecology import compare_zt_themes, parse_zdfenbu, summarize_limit_pools
from engines.intraday.engine import IntradaySentimentEngine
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
    SENTIMENT_DIMENSIONS,
    UT,
    WEEKDAY_CN,
    _BROAD_NOISE_CONCEPTS,
    _DEDUP_FAMILY_GROUPS,
    _FENBU_MID,
    _THEME_SYNONYM_CLUSTERS,
    _clamp_score,
    _clean_theme_root,
    _f,
    _fmt_hhmm,
    _is_20cm,
    _is_noise_concept,
    _mean_valid,
    _pct,
    _phase_info,
    _r,
    _same_theme_family,
    _weekday,
    _ymd,
)

__all__ = [
    "INTRADAY_DIR",
    "REPORT_DIR",
    "UT",
    "WEEKDAY_CN",
    "INTRADAY_INDEX_CODES",
    "SENTIMENT_DIMENSIONS",
    "_BROAD_NOISE_CONCEPTS",
    "_DEDUP_FAMILY_GROUPS",
    "_THEME_SYNONYM_CLUSTERS",
    "_FENBU_MID",
    "_is_noise_concept",
    "_clean_theme_root",
    "_same_theme_family",
    "_f",
    "_r",
    "_pct",
    "_clamp_score",
    "_mean_valid",
    "_ymd",
    "_weekday",
    "_fmt_hhmm",
    "_is_20cm",
    "_phase_info",
    "qq_multiday_to_trends",
    "compute_turnover_comparison",
    "parse_zdfenbu",
    "summarize_limit_pools",
    "compare_zt_themes",
    "_parse_sina_boards",
    "_parse_qq_boards",
    "analyze_board_history_and_excess",
    "build_board_leadership_roles",
    "identify_main_attack",
    "compute_sentiment_score",
    "evaluate_participation_decision",
    "_build_compare_rows",
    "IntradaySentimentEngine",
]
