"""统一的"读结果 + 判分"工具。

为什么单独抽出来？
- 编程题结果在 showmessage iframe；
- 程序片段题结果在 showmessageFRAME；
- 填空题结果在 frame_problemhandler；
- 选择题可能直接刷新主页面。
提交方式不同，但"等结果 + 解析得分"是同一套逻辑，抽出来后三类题型复用。
"""

from __future__ import annotations

import logging
import re
import time

from playwright.sync_api import Page
from playwright.sync_api import Error as PlaywrightError

from config.selectors import SUBMIT

RESULT_HINTS = (
    "得分",
    "编译",
    "测试数据",
    "完全正确",
    "输出错误",
    "运行错误",
    "提交成功",
    "提交失败",
    "正在评测",
    "正在处理",
    "正确",
    "错误",
)

LOADING_HINTS = ("正在处理", "正在评测", "请稍候", "Loading", "评测中")


def is_result_frame(name: str, url: str) -> bool:
    names = SUBMIT.get("result_frame_names") or []
    return (
        name in names
        or "showProcessMsg" in url
        or "longtimerun" in url
        or "stuAnswerHandler" in url
    )


def collect_result_text(page: Page, include_main: bool = False) -> str:
    """读取结果 iframe；如果没有任何 iframe 文本，再可选地读主页面。"""
    parts: list[str] = []
    for frame in page.frames:
        try:
            name = frame.name
            url = frame.url
        except PlaywrightError:
            continue
        if not is_result_frame(name, url):
            continue
        try:
            text = frame.locator("body").inner_text(timeout=1_500)
        except PlaywrightError:
            continue
        if text.strip():
            parts.append(text)
    if parts:
        return "\n".join(parts).strip()

    if include_main:
        try:
            return page.locator("body").inner_text(timeout=3_000).strip()
        except PlaywrightError:
            return ""
    return ""


def is_loading(text: str) -> bool:
    return any(hint.lower() in text.lower() for hint in LOADING_HINTS)


def looks_like_result(text: str) -> bool:
    return any(hint in text for hint in RESULT_HINTS)


def extract_score(text: str) -> float | None:
    """从结果页/弹窗文本里提取“得分：3.33”这种分数。"""
    match = re.search(r"得分\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)", text or "")
    return float(match.group(1)) if match else None


def classify_result(
    result_text: str, dialogs: list[str] | None = None
) -> tuple[bool | None, str]:
    """返回 (confirmed, detail)。confirmed 为 None 表示无法自动判断。"""
    dialogs = dialogs or []
    haystack = result_text + "\n" + "\n".join(dialogs)
    if not haystack.strip():
        return None, "没有捕捉到 iframe 结果或弹窗，请查看截图确认。"

    failure_hits = [m for m in SUBMIT["failure_markers"] if m in haystack]
    success_hits = [m for m in SUBMIT["success_markers"] if m in haystack]

    score = extract_score(haystack)
    if score is not None:
        if score > 0:
            return True, f"得分 {score:g}（提交成功）"
        return False, "得分 0.00（提交已被评测，但没有拿到分）"

    if failure_hits:
        return False, f"检测到失败文案：{failure_hits}"
    if success_hits:
        return True, f"检测到成功文案：{success_hits}"
    if "正在" in haystack:
        return None, "结果页仍在评测中，请稍后刷新或查看截图。"
    return None, f"结果无法自动判定，摘录：{haystack[:160]}"


def wait_for_new_result(
    page: Page,
    before_text: str,
    dialogs: list[str],
    timeout_s: int,
    include_main: bool = False,
    logger: logging.Logger | None = None,
) -> str:
    """轮询到出现"新"结果；超时返回空字符串（避免把旧分数当新结果）。"""
    logger = logger or logging.getLogger("cg.result")
    deadline = time.monotonic() + max(10, timeout_s)
    last_notice = time.monotonic()
    latest = before_text

    while time.monotonic() < deadline:
        try:
            page.wait_for_timeout(1_500)
        except PlaywrightError:
            # 页面正在跳转
            pass

        if dialogs and any(
            ("成功" in message) or ("失败" in message) or ("文件" in message)
            for message in dialogs
        ):
            logger.warning("[result] 出现弹窗，停止等待 iframe 结果。")
            return ""

        latest = collect_result_text(page, include_main=include_main)
        if latest and latest != before_text:
            if looks_like_result(latest) and not is_loading(latest):
                logger.info("[result] 已捕捉到评测结果。")
                return latest

        now = time.monotonic()
        if now - last_notice >= 15:
            last_notice = now
            logger.info(
                "[result] 等待评测结果……剩余约 %d 秒", max(0, int(deadline - now))
            )

    logger.warning("[result] 等待 %.0f 秒仍没有拿到新结果。", timeout_s)
    return latest if latest != before_text else ""
