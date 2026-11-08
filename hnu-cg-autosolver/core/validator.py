"""代码检查：提交前用本机 g++ 做一次语法检查。"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class CompileResult:
    ok: bool
    skipped: bool
    output: str

    @property
    def toolchain_issue(self) -> bool:
        """老版 MinGW 的 libstdc++ 可能自己编译不过 <filesystem>。

        这种错误不是用户代码的错，不能因此阻止提交。
        """
        text = self.output or ""
        return "include/c++" in text and "filesystem" in text


def check_cpp_syntax(path: Path, timeout_s: int = 30) -> CompileResult:
    compiler = shutil.which("g++") or shutil.which("clang++")
    if not compiler:
        return CompileResult(ok=True, skipped=True, output="未找到 g++/clang++")

    try:
        completed = subprocess.run(
            [compiler, "-std=c++17", "-O2", "-fsyntax-only", str(path)],
            cwd=str(path.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CompileResult(ok=False, skipped=False, output=f"编译检查失败：{exc}")

    output = (completed.stdout + "\n" + completed.stderr).strip()
    return CompileResult(
        ok=completed.returncode == 0,
        skipped=False,
        output=output or "无输出",
    )
