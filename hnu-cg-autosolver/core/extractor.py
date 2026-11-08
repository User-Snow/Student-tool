"""从题目页提取题面文本。

策略：按候选选择器逐个取 inner_text，选"非空且最长"的那个；
都失败时退回整页 body 文本（会带菜单，仅用于先跑通流程）。
真实选择器确认后，把 id/class 填到 config/selectors.py 的 QUESTION 里即可。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from config.selectors import QUESTION
from config.settings import Settings
from core.browser import BrowserSession
from core.errors import ExtractionError
from core.models import Question

_MIN_USEFUL_CHARS = 40


def normalize_question_text(text: str) -> str:
    """去掉 NBSP/零宽字符、行尾空白和多余空行，保留缩进与换行结构。"""
    text = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u00a0", " ")
        .replace("\u3000", " ")
        .replace("\u200b", "")
        .replace("\ufeff", "")
    )
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class QuestionExtractor:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.extract")

    # ------------------------------------------------------------------
    def _read_title(self) -> str:
        page = self.session.require_page()
        for selector in QUESTION["title_selectors"]:
            try:
                locator = page.locator(selector)
                if locator.count() == 0:
                    continue
                text = normalize_question_text(locator.first.inner_text(timeout=2_000))
                if text and len(text) <= 200:
                    return text
            except PlaywrightError:
                continue
        try:
            return page.title().strip() or "未命名题目"
        except PlaywrightError:
            return "未命名题目"

    def _read_content(self) -> tuple[str, bool]:
        """返回 (正文, 是否使用了 body 兜底)。"""
        page = self.session.require_page()
        selectors: list[str] = []
        if self.settings.question_content_selector:
            selectors.append(self.settings.question_content_selector)
        selectors.extend(QUESTION["content_selectors"])

        best_text = ""
        best_selector = ""
        for selector in selectors:
            try:
                locator = page.locator(selector)
                count = min(locator.count(), 5)
            except PlaywrightError:
                continue
            for index in range(count):
                try:
                    raw = locator.nth(index).inner_text(timeout=2_000)
                except PlaywrightError:
                    continue
                text = normalize_question_text(raw)
                if len(text) > len(best_text):
                    best_text = text
                    best_selector = selector

        if len(best_text) >= _MIN_USEFUL_CHARS:
            self.logger.info(
                "[extract] 使用选择器 %s（%d 字）", best_selector, len(best_text)
            )
            return best_text, False

        # 兜底：整页文本
        try:
            body_text = normalize_question_text(
                page.locator(QUESTION["fallback_body"]).first.inner_text(timeout=5_000)
            )
        except PlaywrightError as exc:
            raise ExtractionError(
                "无法读取页面正文。请确认已进入题目页面，并运行 "
                "`python main.py --probe` 检查 DOM。"
            ) from exc

        if len(body_text) < _MIN_USEFUL_CHARS:
            self.session.capture_debug("extract_failed")
            raise ExtractionError(
                "抓到的题目文本太短（<40 字），页面可能还没加载完，或者题目在 iframe 里。"
                "请运行 `python main.py --probe` 查看页面结构。"
            )
        self.logger.warning(
            "[extract] 没有命中题目容器，改用整页文本兜底（会混入菜单文字）。"
            "请用 --probe 找到真实容器后更新 config/selectors.py。"
        )
        return body_text, True

    # ------------------------------------------------------------------
    def extract(self) -> Question:
        page = self.session.require_page()
        title = self._read_title()
        text, used_fallback = self._read_content()

        html_path = self.session.save_html("question_page")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_title = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in title
        )[:40]
        txt_path: Path = self.settings.artifacts_dir / f"{stamp}_{safe_title}.txt"
        try:
            txt_path.write_text(text, encoding="utf-8")
        except OSError as exc:
            self.logger.warning("[extract] 题目文本保存失败：%s", exc)

        question = Question(
            title=title,
            text=text,
            url=page.url,
            captured_at=datetime.now().isoformat(timespec="seconds"),
            html_path=html_path,
            used_fallback_selector=used_fallback,
        )
        self.logger.info("[extract] 题目：%s（%d 字）", question.title, question.char_count)
        preview = question.text.replace("\n", " ")[:120]
        self.logger.info("[extract] 预览：%s……", preview)
        return question
