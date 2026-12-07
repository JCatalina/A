"""
盘中情绪监控与主攻识别公共常量及工具函数 (从 intraday_engine.py 无损拆出)
"""
from __future__ import annotations

import math
import os
import statistics
from datetime import datetime, time as dtime
from core.cn_calendar import now_cn
from typing import Any, List, Optional, Tuple

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INTRADAY_DIR = os.path.join(BACKEND_DIR, "cache", "intraday")
REPORT_DIR = os.path.join(BACKEND_DIR, "cache", "reports")
UT = "ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt"
WEEKDAY_CN = "一二三四五六日"

INTRADAY_INDEX_CODES = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("sh000300", "沪深300"),
    ("sh000852", "中证1000"),
    ("sh000016", "上证50"),
    ("sh000922", "中证红利"),
]

# 宽基/财务/交易属性类"伪题材"黑名单: 这些标签包含上千只股票导致净流入虚高, 不代表盘中真实炒作主线
_BROAD_NOISE_CONCEPTS = frozenset({
    "融资融券", "转融券标的", "深股通", "沪股通", "陆股通", "MSCI", "MSCI中国", "MSCI大盘",
    "标普道琼斯", "富时罗素", "中证500", "沪深300", "上证180", "上证380", "上证50", "深证100",
    "央视50", "HS300_", "股权激励", "员工持股", "业绩预升", "业绩预降", "业绩预增", "业绩预亏",
    "破净股", "高送转", "ST板块", "次新股", "机构重仓", "基金重仓", "社保重仓", "QFII重仓",
    "证金持股", "汇金概念", "证金汇金", "昨日涨停", "昨日连板", "昨日触板", "参股金融", "参股券商",
    "参股银行", "参股保险", "重组概念", "股权转让", "定增", "专精特新", "百元股", "低价股",
    "高价股", "微盘股", "超跌股", "含可转债", "AH股", "B股", "分拆上市", "举牌", "创业板综", "科创板",
    "高质押", "解禁股", "送转预期", "拟减持", "大宗交易", "独角兽", "行业龙头",
    "TMT", "核心资产", "北向重仓", "中特估", "央企改革", "地方国资", "国企改革", "海峡两岸",
})

# 狭义等价同族词簇: 同一主线下的泛称与细分行业避免在主攻 Top6 中重复占坑
_DEDUP_FAMILY_GROUPS = (
    ("半导体", "芯片", "集成电路", "大基金", "国家大基金持股", "存储器", "MCU芯片"),
    ("华为", "华为海思", "华为昇腾", "华为手机", "鸿蒙"),
    ("光模块", "共封装光模块", "CPO", "光通信"),
    ("电子器件", "电子元件", "元件", "电子信息"),
    ("通信设备", "5G", "6G"),
    ("消费电子", "消费电子产业"),
    ("软件开发", "IT服务", "国产软件", "信创"),
)

# 东财涨停池行业(hybk) -> 题材/行业同义关键词簇, 解决新浪概念名与东财细分行业名不一致导致涨停数为0的问题
_THEME_SYNONYM_CLUSTERS = (
    ("半导体", "芯片", "集成电路", "海思", "电子器件", "电子元件", "光刻", "存储", "封测", "电子信息", "元件", "光学光电子", "消费电子"),
    ("软件", "国产软件", "信创", "华为", "鸿蒙", "云计算", "大数据", "算力", "人工智能", "大模型", "IT服务", "计算机", "互联网", "数据要素", "东数西算"),
    ("通信", "光模块", "CPO", "5G", "6G", "卫星", "通信设备", "通信服务"),
    ("军工", "国防军工", "军民融合", "航天", "商业航天", "航空", "航母", "无人机", "低空", "航天航空", "军工电子", "航海装备"),
    ("光伏", "光伏概念", "TOPCon", "HJT", "风电", "储能", "锂电", "固态电池", "新能源", "光伏设备", "电池", "电网设备", "电力设备"),
    ("汽车", "特斯拉", "新能源车", "智能驾驶", "无人驾驶", "汽车整车", "汽车零部件", "汽车服务", "飞行汽车"),
    ("机器人", "人形机器人", "减速器", "工业母机", "自动化", "机械", "专用设备", "通用设备", "电机"),
    ("医药", "创新药", "中药", "医疗器械", "生物制品", "化学制药", "医药商业", "CRO", "减肥药"),
    ("金融", "券商", "证券", "银行", "保险", "多元金融", "互联网金融", "金融科技"),
    ("消费", "白酒", "食品", "零售", "旅游", "酒店", "纺织", "美容", "影视", "传媒", "游戏"),
    ("周期", "有色", "黄金", "稀土", "煤炭", "石油", "化工", "化学制品", "钢铁", "水泥", "建材", "地产", "房地产"),
)

# 23档互斥分布桶边界 (东财 getTopicZDFenBu: -11~11 键对应的估算中位涨幅%)
_FENBU_MID = {
    -11: -10.0, -10: -9.5, -9: -8.5, -8: -7.5, -7: -6.5, -6: -5.5,
    -5: -4.5, -4: -3.5, -3: -2.5, -2: -1.5, -1: -0.5, 0: 0.0,
    1: 0.5, 2: 1.5, 3: 2.5, 4: 3.5, 5: 4.5,
    6: 5.5, 7: 6.5, 8: 7.5, 9: 8.5, 10: 9.5, 11: 10.5,
}

# 情绪温度 6 维度权重与口径说明
SENTIMENT_DIMENSIONS = (
    ("relay_premium", "接力溢价", 0.25, "昨涨停均涨(-3%~+5%) + 红盘率(20%~85%) + 昨连板均涨(-4%~+6%)"),
    ("breadth", "市场宽度", 0.20, "全A上涨家数占比(15%~85%) + 大涨/大跌剪刀差"),
    ("limit_ecology", "涨停生态", 0.20, "涨停家数(15~100) + 封板率(45%~90%) + 连板高度(2~8板) + 晋级率(5%~35%)"),
    ("loss_control", "亏钱抑制", 0.15, "跌停家数(0~30家反向) + 昨涨停大面率(0%~35%反向)"),
    ("volume_flow", "量能与资金", 0.10, "同刻量比(0.70~1.35) + 大盘主力净流入(-400~+300亿)"),
    ("theme_cohesion", "主线凝聚度", 0.10, "Top3涨停行业集中度 + 主攻方向平均净流入/涨幅共振"),
)


def _is_noise_concept(name: str) -> bool:
    nm = str(name or "").strip()
    if not nm:
        return True
    if nm in _BROAD_NOISE_CONCEPTS:
        return True
    for kw in ("MSCI", "标普", "罗素", "深股通", "沪股通", "融券", "重仓", "昨日", "预升", "预降", "预增", "预亏", "成分"):
        if kw in nm:
            return True
    return False


def _clean_theme_root(name: str) -> str:
    """去除罗马数字与'概念'/'板块'/'行业'后缀用于近义去重 (如 '光伏' 与 '光伏概念', 'IT服务Ⅱ' 与 'IT服务')"""
    s = str(name or "").replace("Ⅱ", "").replace("Ⅰ", "").strip()
    for suf in ("概念", "板块", "题材", "行业"):
        if len(s) > len(suf) + 1 and s.endswith(suf):
            s = s[: -len(suf)]
    return s


def _same_theme_family(name_a: str, name_b: str) -> bool:
    """判断两板块是否属同一狭义主题族 (同词根/前缀包含/狭义同义簇)"""
    ra, rb = _clean_theme_root(name_a), _clean_theme_root(name_b)
    if not ra or not rb:
        return False
    if ra == rb:
        return True
    if min(len(ra), len(rb)) >= 2 and (ra.startswith(rb) or rb.startswith(ra)):
        return True
    for grp in _DEDUP_FAMILY_GROUPS:
        ha = any(k in ra or ra in k for k in grp)
        hb = any(k in rb or rb in k for k in grp)
        if ha and hb:
            return True
    return False


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(x: Optional[float], n: int = 2) -> Optional[float]:
    return None if x is None else round(x, n)


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return round((a / b - 1) * 100, 2)


def _clamp_score(val: Optional[float], lo: float, hi: float, invert: bool = False) -> Optional[float]:
    if val is None or hi == lo:
        return None
    ratio = (val - lo) / (hi - lo)
    ratio = max(0.0, min(1.0, ratio))
    if invert:
        ratio = 1.0 - ratio
    return round(ratio * 100, 1)


def _mean_valid(vals: List[Optional[float]]) -> Optional[float]:
    clean = [v for v in vals if v is not None]
    return statistics.mean(clean) if clean else None


def _ymd(d: str) -> str:
    return d.replace("-", "")


def _weekday(d: str) -> str:
    return "周" + WEEKDAY_CN[datetime.strptime(d, "%Y-%m-%d").weekday()]


def _fmt_hhmm(raw_fbt: Any) -> str:
    try:
        v = int(raw_fbt)
    except (TypeError, ValueError):
        return "--"
    if v <= 0:
        return "--"
    s = f"{v:06d}"
    return f"{s[:2]}:{s[2:4]}"


def _is_20cm(code: Any) -> bool:
    return str(code or "").startswith(("30", "68"))


def _phase_info(today: str, now: Optional[datetime] = None) -> Tuple[str, str]:
    now = now or now_cn()
    now_str = now.strftime("%Y-%m-%d")
    if now.weekday() >= 5 or now_str != today:
        return "closed", "非交易时段 · 最近交易日收盘"
    t = now.time()
    if t < dtime(9, 25):
        return "pre_open", "盘前准备 · 展示上一交易日"
    if t <= dtime(11, 32):
        return "trading_am", "早盘实时交易中"
    if t < dtime(13, 0):
        return "noon_break", "午间休市 · 截至上午收盘"
    if t <= dtime(15, 2):
        return "trading_pm", "午盘实时交易中"
    return "closed", "今日已收盘 · 对比前一日"

