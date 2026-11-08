"""一次运行的代码归档目录。

命名规范：
    workspace/submissions/20261108_153000_练习七_指针与字符串/
        03_小数化分数.cpp
        07_加密与解密.cpp
        batch_report.json

并发/中断安全：
- 目录名带秒级时间戳，若同一秒重复创建则自动加 _2、_3；
- 文件用"临时文件 + os.replace"原子写入，进程中断不会留下半截 .cpp；
- 每个题目文件按题号命名，重新运行不会覆盖上一次归档。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config.settings import Settings


_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}


def sanitize_filename(text: str, max_len: int = 60, fallback: str = "untitled") -> str:
    """把标题变成 Windows/Linux/macOS 都能用的文件名片段。"""
    value = unicodedata.normalize("NFKC", text or "")
    value = _ILLEGAL.sub("_", value)
    value = re.sub(r"\s+", "_", value)      # 空格统一换成下划线
    value = re.sub(r"_+", "_", value)       # 合并连续下划线
    value = value.strip("._ ")
    if not value:
        return fallback
    if value.upper() in _WINDOWS_RESERVED:
        value = f"_{value}"
    return value[:max_len].rstrip("._ ") or fallback


@dataclass
class SubmissionWorkspace:
    root: Path
    exercise_name: str
    created_at: datetime

    # ------------------------------------------------------------------
    @classmethod
    def create(
        cls,
        settings: Settings,
        exercise_name: str,
        now: datetime | None = None,
    ) -> "SubmissionWorkspace":
        now = now or datetime.now()
        name = sanitize_filename(
            exercise_name or settings.exercise_name or "作业",
            max_len=40,
            fallback="作业",
        )
        stamp = now.strftime("%Y%m%d_%H%M%S")
        base = settings.submissions_dir
        base.mkdir(parents=True, exist_ok=True)

        candidate = base / f"{stamp}_{name}"
        suffix = 2
        while candidate.exists():
            candidate = base / f"{stamp}_{name}_{suffix}"
            suffix += 1
        candidate.mkdir(parents=True, exist_ok=False)
        return cls(root=candidate, exercise_name=exercise_name, created_at=now)

    # ------------------------------------------------------------------
    def path_for(self, problem, revision: int = 0) -> Path:  # problem: ProblemLink
        """revision=0 是初版，revision=1..N 是模型第 N 次修改版。"""
        number = f"{problem.order:02d}" if getattr(problem, "order", 0) else "00"
        title = sanitize_filename(
            getattr(problem, "title", "") or "problem",
            max_len=60,
            fallback="problem",
        )
        suffix = "" if revision <= 0 else f"_rev{revision}"
        return self.root / f"{number}_{title}{suffix}.cpp"

    @property
    def report_path(self) -> Path:
        return self.root / "batch_report.json"

    # ------------------------------------------------------------------
    def open_folder(self) -> bool:
        """在资源管理器/Finder 中打开；失败只返回 False，不抛异常。"""
        if not self.root.exists():
            return False
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(self.root))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(self.root)])
            else:
                subprocess.Popen(["xdg-open", str(self.root)])
            return True
        except OSError:
            return False

    def __str__(self) -> str:
        return str(self.root)
