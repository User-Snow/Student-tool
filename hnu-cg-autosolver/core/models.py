"""跨模块传递的数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Question:
    """一道题目的快照。"""

    title: str
    text: str
    url: str
    captured_at: str
    html_path: Path | None = None
    used_fallback_selector: bool = False

    @property
    def char_count(self) -> int:
        return len(self.text)


@dataclass
class SolveResult:
    """LLM 返回并解析后的结果。"""

    code: str
    model: str
    raw_response: str
    answer_path: Path
    usage: dict = field(default_factory=dict)


@dataclass
class SubmitResult:
    """提交结果。

    confirmed:
      True  -> 页面/弹窗出现了成功文案
      False -> 出现了失败文案
      None  -> 没有捕捉到明确文案，需要人工看截图
    """

    confirmed: bool | None
    detail: str
    dialogs: list[str] = field(default_factory=list)
    screenshot: Path | None = None
    score: float | None = None
    raw_result: str = ""
    detailed_feedback: str = ""
