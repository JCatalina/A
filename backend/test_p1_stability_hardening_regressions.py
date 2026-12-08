"""P1 稳定性与工程加固回归测试"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.atomic_io import atomic_write_json, atomic_write_text
from core.auth import is_using_default_weak_password
from core.http_client import (
    CircuitOpenError,
    HostCircuitBreaker,
    get_circuit_breaker,
    get_http_health_snapshot,
    get_http_health_tracker,
    throttled_request,
)
from scheduler import RefreshScheduler


class TestP1StabilityHardening(unittest.TestCase):
    def setUp(self):
        get_http_health_tracker().reset()
        get_circuit_breaker().reset()

    def tearDown(self):
        get_http_health_tracker().reset()
        get_circuit_breaker().reset()

    def test_p1_atomic_write_json_and_mode_no_leftover_tmp(self):
        """原子写盘成功后无残留 .part 临时文件，且支持 0o600 权限收紧。"""
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "sub", "data.json")
            atomic_write_json(target, {"ok": True, "v": 1}, indent=2)
            atomic_write_json(target, {"ok": True, "v": 2}, indent=2)
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"ok": True, "v": 2})
            files = os.listdir(os.path.dirname(target))
            self.assertEqual(files, ["data.json"])

            sec = os.path.join(td, ".secret")
            atomic_write_text(sec, "abc123", mode=0o600)
            if os.name == "posix":
                st_mode = stat.S_IMODE(os.stat(sec).st_mode)
                self.assertEqual(st_mode, 0o600)

    def test_p1_circuit_breaker_opens_fast_fails_and_recovers(self):
        """连续失败达到阈值后域名级熔断开启，throttled_request 立即抛 CircuitOpenError 并在快照中体现。"""
        cb = HostCircuitBreaker(failure_threshold=3, recovery_timeout=1.0)
        url = "https://push2.eastmoney.com/api/test"
        for _ in range(3):
            ok, _, _ = cb.allow_request(url)
            self.assertTrue(ok)
            cb.record_failure(url)
        ok, bucket, rem = cb.allow_request(url)
        self.assertFalse(ok)
        self.assertEqual(bucket, "eastmoney.com")
        self.assertGreater(rem, 0.0)

        # 验证全局 throttled_request 连续失败 5 次后快速熔断
        for _ in range(5):
            with self.assertRaises(RuntimeError):
                with throttled_request(url):
                    raise RuntimeError("boom")
        with self.assertRaises(CircuitOpenError):
            with throttled_request(url):
                pass
        snap = get_http_health_snapshot()
        self.assertEqual(snap["eastmoney.com"]["circuit_state"], "open")
        self.assertEqual(snap["eastmoney.com"]["status"], "down")

    def test_p1_scheduler_slow_lane_does_not_block_fast_lane_and_no_overlap(self):
        """盘中慢通道重 IO 任务不阻塞快通道返回，且并发 tick 不会重叠启动多个慢线程。"""
        gate = threading.Event()
        slow_calls = []
        fast_calls = []

        fetcher = MagicMock()
        index_eng = MagicMock()
        ice_eng = MagicMock()
        sched = RefreshScheduler(fetcher, MagicMock(), index_eng, ice_eng)
        sched._intraday_jobs = [("fast_job", lambda: fast_calls.append(1))]

        def _slow_job():
            slow_calls.append(1)
            gate.wait(timeout=2.0)

        sched._intraday_slow_jobs = [("slow_job", _slow_job)]

        t0 = time.monotonic()
        sched.warm_intraday()
        elapsed = time.monotonic() - t0
        self.assertEqual(len(fast_calls), 1)
        self.assertLess(elapsed, 0.5, "Slow intraday job must not block warm_intraday fast lane")

        # 短暂等待慢线程进入阻塞后再次触发，不应重叠启动第二个慢线程
        time.sleep(0.05)
        sched.warm_intraday()
        self.assertEqual(len(fast_calls), 2)
        self.assertEqual(len(slow_calls), 1)
        gate.set()

    def test_p1_auth_default_weak_password_detector(self):
        """未设置 APP_AUTH_PASSWORD/APP_AUTH_PASS_SALT 时应准确识别为默认弱口令。"""
        old_p = os.environ.pop("APP_AUTH_PASSWORD", None)
        old_s = os.environ.pop("APP_AUTH_PASS_SALT", None)
        try:
            self.assertTrue(is_using_default_weak_password())
            os.environ["APP_AUTH_PASS_SALT"] = "strong-random-salt"
            self.assertFalse(is_using_default_weak_password())
        finally:
            os.environ.pop("APP_AUTH_PASSWORD", None)
            os.environ.pop("APP_AUTH_PASS_SALT", None)
            if old_p is not None:
                os.environ["APP_AUTH_PASSWORD"] = old_p
            if old_s is not None:
                os.environ["APP_AUTH_PASS_SALT"] = old_s


if __name__ == "__main__":
    unittest.main()
