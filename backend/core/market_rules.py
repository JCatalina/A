"""A股市场交易规则（代码归一化、ST识别、板幅涨跌停判定）。"""
import math
import re
from typing import Optional

_CODE_PREFIX_RE = re.compile(r"^(?:sh|sz|bj)", re.IGNORECASE)
_CODE_SUFFIX_RE = re.compile(r"\.(?:sh|sz|bj)$", re.IGNORECASE)


def normalize_a_share_code(code: str) -> str:
    """去除前后空白与 sh/sz/bj 市场前缀或后缀，返回纯数字代码。"""
    s = str(code or "").strip()
    s = _CODE_PREFIX_RE.sub("", s)
    s = _CODE_SUFFIX_RE.sub("", s)
    return s.strip()


def is_st_name(name: str = "") -> bool:
    """识别主板 ST / *ST / SST / S*ST 标的。"""
    s = re.sub(r"\s+", "", str(name or "")).upper()
    return s.startswith(("ST", "*ST", "S*ST", "SST"))


def get_limit_pct(code: str, name: str = "") -> float:
    """返回 A 股对应板幅涨跌幅限制百分比（30/20/10/5）。"""
    norm = normalize_a_share_code(code)
    if norm.startswith(("4", "8", "92")):
        return 30.0
    if norm.startswith(("30", "68")):
        return 20.0
    if is_st_name(name):
        return 5.0
    return 10.0


def _default_limit_margin(limit_pct: float) -> float:
    if limit_pct >= 29.0:
        return 0.8
    if limit_pct >= 19.0:
        return 0.8
    if limit_pct <= 6.0:
        return 0.3
    return 0.5


def is_limit_up_pct(
    pct: Optional[float],
    code: str,
    name: str = "",
    margin: Optional[float] = None,
) -> bool:
    """判断涨跌幅 pct(%) 是否达到或接近涨停板。"""
    if pct is None:
        return False
    try:
        val = float(pct)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(val):
        return False
    limit = get_limit_pct(code, name)
    tol = _default_limit_margin(limit) if margin is None else float(margin)
    return val >= (limit - tol)


def is_limit_down_pct(
    pct: Optional[float],
    code: str,
    name: str = "",
    margin: Optional[float] = None,
) -> bool:
    """判断涨跌幅 pct(%) 是否达到或接近跌停板。"""
    if pct is None:
        return False
    try:
        val = float(pct)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(val):
        return False
    limit = get_limit_pct(code, name)
    tol = _default_limit_margin(limit) if margin is None else float(margin)
    return val <= -(limit - tol)

