"""个股名称多级解析、持久化缓存与占位名修正离线回归测试"""
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class TestStockNavRegressions(unittest.TestCase):
    def test_is_placeholder_stock_name(self):
        from data_fetcher import is_placeholder_stock_name

        self.assertTrue(is_placeholder_stock_name("", "600584"))
        self.assertTrue(is_placeholder_stock_name(None, "600584"))
        self.assertTrue(is_placeholder_stock_name("600584", "600584"))
        self.assertTrue(is_placeholder_stock_name("标的600584", "600584"))
        self.assertTrue(is_placeholder_stock_name("标的 600584", "600584"))
        self.assertTrue(is_placeholder_stock_name("未知", "600584"))
        self.assertFalse(is_placeholder_stock_name("长电科技", "600584"))
        self.assertFalse(is_placeholder_stock_name("万科A", "000002"))

    def test_data_fetcher_name_learning_persistence_and_remote_fallback(self):
        import data_fetcher as df_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "stock_names.json")
            with patch.object(df_mod, "STOCK_NAMES_CACHE_PATH", cache_file):
                fetcher = df_mod.DataFetcher()
                # 拒收占位名
                self.assertEqual(fetcher.remember_stock_name("688777", "标的688777", flush=True), "")
                self.assertEqual(fetcher.remember_stock_name("688777", "688777", flush=True), "")
                # 正常学习并持久化
                self.assertEqual(fetcher.remember_stock_name("688777", "中控技术", flush=True), "中控技术")
                self.assertTrue(os.path.exists(cache_file))

                # 新实例启动自动加载持久化字典，且遇占位 fallback 仍返回真实中文名
                fetcher2 = df_mod.DataFetcher()
                with patch.object(fetcher2, "_lookup_stock_name_from_pit", return_value=""):
                    self.assertEqual(fetcher2.get_stock_name("688777", fallback="标的688777"), "中控技术")

                # 腾讯 s_ 极简接口反查冷门股名称并写入缓存
                fake_resp = MagicMock()
                fake_resp.text = 'v_s_sh603019="1~中科曙光~603019~65.20~1.20~1.88~500000~320000~";'
                fake_resp.encoding = "gbk"
                with patch.object(fetcher2, "_lookup_stock_name_from_pit", return_value=""), \
                     patch.object(fetcher2, "_http_get", return_value=fake_resp):
                    self.assertEqual(fetcher2.resolve_stock_name("603019"), "中科曙光")
                    self.assertEqual(fetcher2.get_stock_name("603019"), "中科曙光")

    def test_scanner_cache_heals_placeholder_name(self):
        from scanner_engine import ScannerEngine

        fetcher = MagicMock()
        fetcher.get_stock_name.return_value = "长电科技"
        engine = ScannerEngine(data_fetcher=fetcher)
        ck = ("600584", "daily", "live")
        engine._single_cache[ck] = (time.time(), {"code": "600584", "name": "标的600584", "price": 40.0})

        res = engine.analyze_single_stock("600584", period="daily")
        self.assertIsNotNone(res)
        self.assertEqual(res["name"], "长电科技")
        fetcher.get_stock_name.assert_called_with("600584", allow_remote=True)


if __name__ == "__main__":
    unittest.main()
