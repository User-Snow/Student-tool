"""导航：从登录后的首页进入『练习七 → 编程题2』题目页。

两条路径：
manual（默认，最稳）
    登录后把浏览器交给你，你点进题目页，回终端按 Enter。
auto（已按真实 DOM 验证）
    选择课程 → 课程首页作业卡片 → 作业页编程题第 N 题。
    若站点改版，会自动降级为明确错误，并提示用 --probe 重新抓选择器。
"""

from __future__ import annotations

import logging
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator

from config.selectors import NAV, QUESTION_READY_SELECTORS
from config.settings import Settings
from core.browser import BrowserSession
from core.errors import NavigationError


class Navigator:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.nav")

    # ------------------------------------------------------------------
    def open_assignment(self) -> None:
        """只进入作业页，不点具体题目（批量模式用）。"""
        page = self.session.require_page()
        if "assignment/index.jsp" in page.url:
            self.logger.info("[nav] 已经在作业页：%s", page.url)
            return
        self._select_course()
        self._click_exercise()
        self.logger.info("[nav] 作业页已打开：%s", page.url)

    def goto_question(self) -> None:
        if self.settings.nav_mode == "auto":
            self._auto_navigate()
        else:
            self._manual_navigate()
        self._wait_until_question_ready()

    # ------------------------------------------------------------------
    # manual
    # ------------------------------------------------------------------
    def _manual_navigate(self) -> None:
        page = self.session.require_page()
        self.logger.info("")
        self.logger.info("=" * 68)
        self.logger.info("  请手动进入目标题目")
        self.logger.info("  课程：%s", self.settings.course_name)
        self.logger.info("  练习：%s", self.settings.exercise_name)
        self.logger.info("  题目：%s（编程题第 %d 题）", self.settings.question_name, self.settings.question_index)
        self.logger.info("  在浏览器里点进题目页面（能看到代码提交框）后，")
        self.logger.info("  回到这个终端，按 Enter 继续。")
        self.logger.info("=" * 68)
        self.session.bring_to_front()
        try:
            input("\n>>> 已到达题目页，按 Enter 继续……")
        except EOFError as exc:
            raise NavigationError(
                "当前终端无法交互输入。请在终端里运行，或改用 --mode auto。"
            ) from exc
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except PlaywrightError:
            pass
        self.logger.info("[nav] 当前题目页：%s", page.title())
        self.logger.info("[nav] URL：%s", page.url)

    # ------------------------------------------------------------------
    # auto
    # ------------------------------------------------------------------
    def _wait_dom(self, timeout: int = 15_000) -> None:
        page = self.session.require_page()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=timeout)
        except PlaywrightError:
            pass
        page.wait_for_timeout(1_200)

    def _select_course(self) -> None:
        """登录后会出现『选择课程』弹层，点课程名进入 main.jsp。"""
        page = self.session.require_page()
        if "main.jsp" in page.url:
            self.logger.info("[nav] 已经在课程首页，跳过选课。")
            return
        course = self.settings.course_name
        candidates: list[tuple[str, Locator]] = [
            ("get_by_text", page.get_by_text(course, exact=True)),
            ("has-text", page.locator(f"text={course}")),
        ]
        for label, locator in candidates:
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(min(count, 5)):
                item = locator.nth(index)
                try:
                    if item.is_visible():
                        item.click(timeout=8_000)
                        self._wait_dom()
                        self.logger.info("[nav] 已选择课程『%s』（%s）", course, label)
                        self.logger.info("[nav] 当前 URL：%s", page.url)
                        return
                except PlaywrightError:
                    continue
        # 有些账号只会有一门课，登录后可能直接进 main.jsp
        if "main.jsp" in page.url:
            return
        self.session.capture_debug("nav_course_not_found")
        raise NavigationError(
            f"找不到课程『{course}』。请确认 .env 的 CG_COURSE_NAME，"
            "或改用 --mode manual。当前 URL：" + page.url
        )

    def _click_exercise(self) -> None:
        """课程首页：在 div.main-zy 卡片里找练习名，点『进入作业』。"""
        page = self.session.require_page()
        name = self.settings.exercise_name
        card = page.locator(NAV["exercise_card"]).filter(has_text=name)
        try:
            card_count = card.count()
        except PlaywrightError:
            card_count = 0

        if card_count == 0:
            # 放宽：只用练习名的一部分（例如 '练习七'）再试一次
            short = name.split()[0] if name.split() else name
            card = page.locator(NAV["exercise_card"]).filter(has_text=short)
            card_count = card.count()
            if card_count:
                self.logger.warning(
                    "[nav] 完整练习名没匹配到，改用短名『%s』匹配。", short
                )

        if card_count == 0:
            self.session.capture_debug("nav_exercise_not_found")
            raise NavigationError(
                f"课程首页找不到练习『{name}』。当前 URL：{page.url}\n"
                "请运行 `python main.py --probe` 检查课程页 DOM，或改用 --mode manual。"
            )

        target = card.first.locator(NAV["exercise_enter"]).first
        try:
            target.scroll_into_view_if_needed(timeout=3_000)
            target.click(timeout=8_000)
        except PlaywrightError as exc:
            self.session.capture_debug("nav_exercise_click_failed")
            raise NavigationError(f"点击『进入作业』失败：{exc}") from exc

        self._wait_dom()
        self.logger.info("[nav] 已进入练习：%s", name)
        self.logger.info("[nav] 当前 URL：%s", page.url)

    def _click_question(self) -> None:
        """作业页：优先按编程题序号点，其次按题目名点。"""
        page = self.session.require_page()
        index = self.settings.question_index
        name = self.settings.question_name
        clicked = False

        if index > 0:
            link = page.locator(
                NAV["question_link_by_index"].format(index=index)
            ).first
            try:
                if link.count() and link.is_visible():
                    link.scroll_into_view_if_needed(timeout=3_000)
                    link.click(timeout=8_000)
                    clicked = True
                    self.logger.info(
                        "[nav] 已点击编程题第 %d 题：%s", index, name
                    )
            except PlaywrightError as exc:
                self.logger.warning("[nav] 按序号点击失败：%s", exc)

        if not clicked:
            by_name = page.locator(
                NAV["question_link_by_name"].format(name=name)
            ).first
            try:
                if by_name.count() and by_name.is_visible():
                    by_name.scroll_into_view_if_needed(timeout=3_000)
                    by_name.click(timeout=8_000)
                    clicked = True
                    self.logger.info("[nav] 已按题目名点击：%s", name)
            except PlaywrightError as exc:
                self.logger.warning("[nav] 按题目名点击失败：%s", exc)

        if not clicked:
            self.session.capture_debug("nav_question_not_found")
            raise NavigationError(
                f"作业页找不到题目『{name}』（序号 {index}）。当前 URL：{page.url}\n"
                "请用 --probe 检查作业页 DOM，或改用 --mode manual。"
            )
        self._wait_dom()
        self.logger.info("[nav] 题目页 URL：%s", page.url)

    def _auto_navigate(self) -> None:
        self.open_assignment()
        self._click_question()

    # ------------------------------------------------------------------
    def _wait_until_question_ready(self, timeout_s: int = 20) -> None:
        page = self.session.require_page()
        deadline = time.monotonic() + timeout_s
        found: str | None = None
        while time.monotonic() < deadline:
            for selector in QUESTION_READY_SELECTORS:
                try:
                    if page.locator(selector).count() > 0:
                        found = selector
                        break
                except PlaywrightError:
                    continue
            if found:
                break
            page.wait_for_timeout(500)

        if found:
            self.logger.info("[nav] 题目页就绪（发现 %s）", found)
        else:
            self.logger.warning(
                "[nav] 没有发现提交按钮/文件输入框。仍继续尝试提取题目；"
                "若失败，请运行 `python main.py --probe` 检查页面结构。"
            )
        self.session.screenshot("question_page")
