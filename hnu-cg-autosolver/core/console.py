"""控制台高亮：把归档路径打印得醒目一点。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return bool(sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False


def highlight(text: str, color: str = "36", bold: bool = True) -> str:
    """ANSI 颜色；不支持颜色时原样返回。"""
    if not supports_color():
        return text
    code = f"{color};1" if bold else color
    return f"\033[{code}m{text}\033[0m"


def print_path(label: str, path: Path | str) -> str:
    """打印绝对路径并高亮，同时返回纯文本（方便写日志）。"""
    resolved = str(Path(path).expanduser().resolve())
    print(highlight(f"{label}: {resolved}"), flush=True)
    return resolved
