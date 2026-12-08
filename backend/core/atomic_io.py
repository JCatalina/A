"""
原子文件写入工具（防崩溃/并发写盘产生半截或损坏 JSON/文本文件）。
"""
from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Optional


def atomic_write_text(
    path: str,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: Optional[int] = None,
) -> None:
    """在目标目录写入临时文件后通过 os.replace 原子替换目标路径。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".part", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, abs_path)
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def atomic_write_json(
    path: str,
    payload: Any,
    *,
    indent: Optional[int] = None,
    ensure_ascii: bool = False,
    default: Any = None,
    mode: Optional[int] = None,
) -> None:
    """原子序列化并写入 JSON 文件。"""
    text = json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent, default=default)
    atomic_write_text(path, text, encoding="utf-8", mode=mode)
