"""
轻量级内存实时事件总线与活跃 Tab 需求追踪器（零重依赖）

核心职责：
1. 各引擎 SWR 后台单飞刷新或盘中调度产出新数据时，调用 `realtime_hub.publish(channel)`
   递增版本号，并在微秒内跨线程广播给所有在线 SSE 客户端；
2. 追踪前端最近活跃的 Tab 与数据频道（带活跃租约 TTL），供 `RefreshScheduler`
   实施“盘中按需高频保活、非活跃重型模块降频休眠”，彻底消除无用定时拉取风暴；
3. 客户端断开或服务 shutdown 时自动清理队列，绝不挂死事件循环。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

# Tab -> 关联数据频道映射，用于盘中按活跃页面精准保活
TAB_CHANNELS: Dict[str, Tuple[str, ...]] = {
    "index": ("macro", "ice", "resonance", "rebound_picks", "volume_pulse", "bottom_signal"),
    "us": ("us_macro",),
    "mrdi": ("macro",),
    "news": ("news",),
    "intraday": ("intraday", "core_flow", "org_leaderboard"),
    "review": ("review",),
    "focus": ("focus", "journal"),
    "stock": ("screener", "stock"),
    "atlas": ("atlas",),
    "volume_surge": ("volume_surge",),
    "guide": (),
}

# 频道前缀 -> 所属 Tab 反向索引
CHANNEL_TO_TAB: Dict[str, str] = {}
for _tab, _chs in TAB_CHANNELS.items():
    for _ch in _chs:
        CHANNEL_TO_TAB.setdefault(_ch, _tab)


class _Subscriber:
    __slots__ = ("loop", "queue", "created_at")

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: "asyncio.Queue[Optional[Dict[str, Any]]]") -> None:
        self.loop = loop
        self.queue = queue
        self.created_at = time.monotonic()


class RealtimeHub:
    """线程安全的版本号事件总线，桥接同步引擎刷新线程与 FastAPI asyncio SSE 流。"""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._lock = threading.Lock()
        self._versions: Dict[str, int] = {}
        self._meta: Dict[str, Dict[str, Any]] = {}
        self._subscribers: Set[_Subscriber] = set()
        self._active_tabs: Dict[str, float] = {"index": time.monotonic()}
        self._active_channels: Dict[str, float] = {}
        self._current_tab: str = "index"
        self._max_queue_size = max(16, int(max_queue_size))
        self._closed = False

    def touch_tab(self, tab: str) -> None:
        """记录前端正在浏览的工作区 Tab（带活跃租约）。"""
        t = str(tab or "").strip().lower()
        if not t:
            return
        now = time.monotonic()
        with self._lock:
            self._current_tab = t
            self._active_tabs[t] = now
            for ch in TAB_CHANNELS.get(t, ()):
                self._active_channels[ch] = now

    def touch_channel(self, channel: str) -> None:
        """记录某数据频道被前台访问（用于判断该频道是否需要盘中高频保活）。"""
        ch = str(channel or "").strip()
        if not ch:
            return
        base = ch.split(":", 1)[0]
        now = time.monotonic()
        with self._lock:
            self._active_channels[ch] = now
            self._active_channels[base] = now
            tab = CHANNEL_TO_TAB.get(base)
            if tab:
                self._active_tabs[tab] = now

    def is_tab_active(self, tab: str, window_sec: float = 300.0) -> bool:
        t = str(tab or "").strip().lower()
        now = time.monotonic()
        with self._lock:
            ts = self._active_tabs.get(t)
            return ts is not None and (now - ts) <= max(1.0, float(window_sec))

    def is_channel_active(self, channel: str, window_sec: float = 300.0) -> bool:
        ch = str(channel or "").strip()
        base = ch.split(":", 1)[0]
        now = time.monotonic()
        with self._lock:
            ts = self._active_channels.get(ch) or self._active_channels.get(base)
            if ts is not None and (now - ts) <= max(1.0, float(window_sec)):
                return True
            tab = CHANNEL_TO_TAB.get(base)
            if tab:
                tts = self._active_tabs.get(tab)
                if tts is not None and (now - tts) <= max(1.0, float(window_sec)):
                    return True
            return False

    def current_tab(self) -> str:
        with self._lock:
            return self._current_tab

    def publish(self, channel: str, updated_at: Optional[str] = None, extra: Optional[Dict[str, Any]] = None) -> int:
        """
        发布某频道新版本数据就绪通知（可由任意后台同步线程直接调用，微秒级非阻塞）。
        返回递增后的新版本号。
        """
        ch = str(channel or "").strip()
        if not ch:
            return 0
        now_ts = time.time()
        with self._lock:
            if self._closed:
                return self._versions.get(ch, 0)
            ver = self._versions.get(ch, 0) + 1
            self._versions[ch] = ver
            event: Dict[str, Any] = {
                "channel": ch,
                "version": ver,
                "ts": round(now_ts, 3),
            }
            if updated_at:
                event["updated_at"] = str(updated_at)
            if extra:
                event["meta"] = extra
            self._meta[ch] = event
            subs = list(self._subscribers)

        for sub in subs:
            self._enqueue_threadsafe(sub, event)
        return ver

    def _enqueue_threadsafe(self, sub: _Subscriber, event: Optional[Dict[str, Any]]) -> None:
        if sub.loop.is_closed():
            with self._lock:
                self._subscribers.discard(sub)
            return

        def _put() -> None:
            try:
                if sub.queue.full():
                    try:
                        sub.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                sub.queue.put_nowait(event)
            except Exception:
                pass

        try:
            sub.loop.call_soon_threadsafe(_put)
        except RuntimeError:
            with self._lock:
                self._subscribers.discard(sub)

    def subscribe(self) -> Tuple[_Subscriber, "asyncio.Queue[Optional[Dict[str, Any]]]"]:
        """在当前 asyncio 事件循环上注册一个 SSE 订阅者。"""
        loop = asyncio.get_running_loop()
        q: "asyncio.Queue[Optional[Dict[str, Any]]]" = asyncio.Queue(maxsize=self._max_queue_size)
        sub = _Subscriber(loop, q)
        with self._lock:
            if self._closed:
                q.put_nowait(None)
            else:
                self._subscribers.add(sub)
        return sub, q

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def snapshot_versions(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "versions": dict(self._versions),
                "current_tab": self._current_tab,
                "subscribers": len(self._subscribers),
            }

    def reopen(self) -> None:
        """服务启动或重载时重新开启事件总线，避免前次 shutdown 置位残留导致推送静默。"""
        with self._lock:
            self._closed = False

    def close_all(self) -> None:
        """服务关闭时唤醒并终止全部 SSE 连接，防止 shutdown 挂起。"""
        with self._lock:
            self._closed = True
            subs = list(self._subscribers)
            self._subscribers.clear()
        for sub in subs:
            self._enqueue_threadsafe(sub, None)

    def reset_for_tests(self) -> None:
        with self._lock:
            self._closed = False
            self._versions.clear()
            self._meta.clear()
            self._subscribers.clear()
            self._active_tabs = {"index": time.monotonic()}
            self._active_channels.clear()
            self._current_tab = "index"

    @staticmethod
    def format_sse(event_name: str, payload: Dict[str, Any]) -> str:
        return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


realtime_hub = RealtimeHub()
