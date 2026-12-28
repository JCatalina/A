"""
通用磁盘快照 + SWR（Stale-While-Revalidate）+ 单飞合并（Single-Flight）缓存组件。

用于解决重启冷启动或多面板并发拉取时：
1. 重启后命中本地磁盘快照可毫秒级秒开，同时后台单飞静默刷新最新数据；
2. 首次完全冷启动（无磁盘快照）时，多路并发请求合并为单次计算，避免惊群打爆外网限流桶；
3. 刷新完成后通过 atomic_write_json 原子落盘，防半截损坏文件。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from core.atomic_io import atomic_write_json
from core.http_client import request_priority
from core.realtime_hub import realtime_hub

logger = logging.getLogger(__name__)


class DiskSWRCache:
    """线程安全的单键内存 + 磁盘 SWR 缓存（含并发单飞合并 + 实时版本广播）。"""

    def __init__(
        self,
        name: str,
        snapshot_path: Optional[str],
        ttl_fn: Callable[[], float],
        compute_fn: Callable[[], Dict[str, Any]],
        validator_fn: Optional[Callable[[Any], bool]] = None,
        max_disk_age_sec: float = 7 * 86400.0,
        singleflight_timeout: float = 90.0,
        channel: Optional[str] = None,
        on_update: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.name = str(name)
        self.snapshot_path = snapshot_path
        self._ttl_fn = ttl_fn
        self._compute_fn = compute_fn
        self._validator_fn = validator_fn or (lambda x: isinstance(x, dict) and bool(x))
        self._max_disk_age_sec = max(60.0, float(max_disk_age_sec))
        self._singleflight_timeout = max(5.0, float(singleflight_timeout))
        self._channel = channel or self.name
        self._on_update = on_update

        self._lock = threading.Lock()
        self._cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._building = False
        self._build_event: Optional[threading.Event] = None
        self._hydrate_from_disk()

    def _hydrate_from_disk(self) -> None:
        if not self.snapshot_path or not os.path.exists(self.snapshot_path):
            return
        try:
            age = time.time() - os.path.getmtime(self.snapshot_path)
            if age > self._max_disk_age_sec:
                return
            with open(self.snapshot_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if self._validator_fn(payload):
                # ts=0.0 标记为冷启动磁盘旧快照：首次请求立即秒返，并异步单飞刷新
                self._cache = (0.0, payload)
        except Exception as exc:
            logger.debug("DiskSWRCache[%s] hydrate skipped: %s", self.name, exc)

    def _save_to_disk(self, payload: Dict[str, Any]) -> None:
        if not self.snapshot_path:
            return
        try:
            atomic_write_json(self.snapshot_path, payload, ensure_ascii=False)
        except Exception as exc:
            logger.warning("DiskSWRCache[%s] disk save failed: %s", self.name, exc)

    def _notify_updated(self, res: Dict[str, Any]) -> None:
        updated_at = res.get("generated_at") or res.get("updated_at") or res.get("update_time")
        try:
            if self._channel:
                realtime_hub.publish(self._channel, updated_at=str(updated_at) if updated_at else None)
        except Exception:
            pass
        if self._on_update is not None:
            try:
                self._on_update(res)
            except Exception:
                pass

    def _trigger_bg_refresh(self) -> None:
        my_ev: Optional[threading.Event] = None
        with self._lock:
            if self._building:
                return
            self._building = True
            my_ev = threading.Event()
            self._build_event = my_ev

        def _worker() -> None:
            try:
                with request_priority("background"):
                    res = self._compute_fn()
                if self._validator_fn(res):
                    with self._lock:
                        self._cache = (time.time(), res)
                    self._save_to_disk(res)
                    self._notify_updated(res)
            except Exception as exc:
                logger.warning("DiskSWRCache[%s] background refresh failed: %s", self.name, exc)
            finally:
                with self._lock:
                    self._building = False
                    if self._build_event is my_ev:
                        self._build_event = None
                if my_ev is not None:
                    my_ev.set()

        threading.Thread(
            target=_worker,
            daemon=True,
            name=f"swr-refresh-{self.name}",
        ).start()

    def get_if_cached(self) -> Optional[Dict[str, Any]]:
        """非阻塞只读获取当前内存/冷启动快照，无缓存返回 None。"""
        with self._lock:
            return self._cache[1] if self._cache is not None else None

    def get(self, force: bool = False, allow_swr: bool = True) -> Dict[str, Any]:
        ttl = max(0.0, float(self._ttl_fn()))
        now = time.time()

        with self._lock:
            cached = self._cache
            if cached is not None and not force:
                if cached[0] > 0.0 and (now - cached[0]) < ttl:
                    return cached[1]
                if allow_swr:
                    stale_copy = dict(cached[1])
                    stale_copy["stale_refreshing"] = True
                    need_bg = True
                else:
                    stale_copy = None
                    need_bg = False
            else:
                stale_copy = None
                need_bg = False

        if stale_copy is not None:
            if need_bg:
                self._trigger_bg_refresh()
            return stale_copy

        # 同步单飞路径（force=True 或完全无缓存的首次冷启动）
        wait_ev: Optional[threading.Event] = None
        my_ev: Optional[threading.Event] = None
        with self._lock:
            if self._building and self._build_event is not None:
                wait_ev = self._build_event
            else:
                self._building = True
                my_ev = threading.Event()
                self._build_event = my_ev

        if wait_ev is not None:
            wait_ev.wait(timeout=self._singleflight_timeout)
            with self._lock:
                after = self._cache
            if after is not None and (not force or after[0] > now - 1.0):
                return after[1]
            # 兜底重算（前一个构建失败或超时）
            res = self._compute_fn()
            if self._validator_fn(res):
                with self._lock:
                    self._cache = (time.time(), res)
                self._save_to_disk(res)
                self._notify_updated(res)
            return res

        try:
            res = self._compute_fn()
            if self._validator_fn(res):
                with self._lock:
                    self._cache = (time.time(), res)
                self._save_to_disk(res)
                self._notify_updated(res)
            return res
        finally:
            with self._lock:
                self._building = False
                if self._build_event is my_ev:
                    self._build_event = None
            if my_ev is not None:
                my_ev.set()

    def seed(self, payload: Dict[str, Any], save_disk: bool = True) -> None:
        """外部已算好结果时直接写入内存与磁盘快照。"""
        if not self._validator_fn(payload):
            return
        with self._lock:
            self._cache = (time.time(), payload)
        if save_disk:
            self._save_to_disk(payload)
        self._notify_updated(payload)

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
