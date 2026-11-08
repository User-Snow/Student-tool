"""登录：自动填账号密码；验证码由人在浏览器里输入。

关键事实（已从真实页面确认）：
1. 登录页的验证码输入框 `#captchaCode` 是 `required`，且验证码图片始终存在
   （/cgjiaoyan），所以这个系统没法"完全无人工"登录；
2. 密码不是明文提交：表单 onsubmit 调用 `cgStuLoginSubmit()`，用 AES
   把 #password 的值加密后再 POST。因此必须让页面自己的 submit 流程跑起来，
   不能用 `form.submit()` 绕过 onsubmit。
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError

from config.selectors import LOGGED_IN_MARKERS, LOGIN
from config.settings import Settings
from core.browser import BrowserSession
from core.errors import LoginError


class LoginManager:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.login")

    # ------------------------------------------------------------------
    # 页面状态判断
    # ------------------------------------------------------------------
    def _login_form_visible(self) -> bool:
        page = self.session.require_page()
        try:
            form = page.locator(LOGIN["form"])
            return form.count() > 0 and form.first.is_visible()
        except PlaywrightError:
            return False

    def _captcha_visible(self) -> bool:
        page = self.session.require_page()
        try:
            captcha = page.locator(LOGIN["captcha_input"])
            return captcha.count() > 0 and captcha.first.is_visible()
        except PlaywrightError:
            return False

    def is_logged_in(self) -> bool:
        """登录表单消失 + 已经离开登录 URL => 视为登录成功。"""
        page = self.session.require_page()
        if page.is_closed():
            return False
        try:
            if self._login_form_visible():
                return False
            path = urlparse(page.url).path
            if path.endswith("simple.jsp") or "loginproc" in path:
                return False
            for marker in LOGGED_IN_MARKERS:
                locator = page.locator(marker)
                if locator.count() > 0 and locator.first.is_visible():
                    return True
            # 已经跳到别的页面，且没有登录表单
            return True
        except PlaywrightError:
            # 页面正在导航，等下一轮再判断
            return False

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------
    def _fill_credentials(self) -> None:
        page = self.session.require_page()
        page.locator(LOGIN["username"]).fill(self.settings.username)
        page.locator(LOGIN["password"]).fill(self.settings.password)
        self.logger.info("[login] 已自动填入账号：%s", self.settings.masked_account())

    def _refill_empty_fields(self) -> None:
        """验证码输错时页面会重载、账号密码被清空，这里静默补填。"""
        page = self.session.require_page()
        try:
            user = page.locator(LOGIN["username"])
            pwd = page.locator(LOGIN["password"])
            if user.count() and user.first.input_value() == "":
                user.first.fill(self.settings.username)
            if pwd.count() and pwd.first.input_value() == "":
                pwd.first.fill(self.settings.password)
        except PlaywrightError:
            pass

    def _wait_for_login_result(self, timeout_s: int) -> None:
        page = self.session.require_page()
        deadline = time.monotonic() + timeout_s
        last_notice = time.monotonic()
        seen_errors: set[str] = set()

        while time.monotonic() < deadline:
            page.wait_for_timeout(800)
            if self.is_logged_in():
                return
            if self._login_form_visible():
                self._refill_empty_fields()
                # 把页面上的错误提示（验证码错误/密码错误）打出来，方便排查
                try:
                    message = page.locator("#cgmessagecards").inner_text(timeout=500).strip()
                    if message and message not in seen_errors:
                        seen_errors.add(message)
                        self.logger.warning("[login] 页面提示：%s", message)
                except PlaywrightError:
                    pass
            now = time.monotonic()
            if now - last_notice >= 20:
                last_notice = now
                self.logger.info(
                    "[login] 仍在等待登录完成……剩余约 %d 秒",
                    max(0, int(deadline - now)),
                )
        raise LoginError(
            "等待登录超时。请在浏览器中完成：\n"
            "  1) 输入验证码（图片看不清就点一下图片刷新）；\n"
            "  2) 点击『登 录』；\n"
            f"  3) 最多等待 {timeout_s} 秒。\n"
            "如果一直失败，请确认账号密码是否正确、是否需要校园网/VPN。"
        )

    # ------------------------------------------------------------------
    def ensure_logged_in(self) -> None:
        page = self.session.require_page()
        self.session.goto(self.settings.login_url)
        try:
            page.wait_for_load_state("load", timeout=15_000)
        except PlaywrightError:
            pass
        page.wait_for_timeout(1_000)

        if self.is_logged_in():
            self.logger.info("[login] 检测到已保存的登录态，跳过登录。")
            self.logger.info("[login] 当前页面：%s", page.title())
            self.session.save_storage_state()
            return

        try:
            page.locator(LOGIN["form"]).wait_for(state="visible", timeout=15_000)
        except PlaywrightError as exc:
            self.session.capture_debug("login_form_missing")
            raise LoginError(
                "登录页没有出现登录表单。可能是网络不通、站点改版，或需要校园网。"
                "已保存截图/HTML 到 workspace/artifacts。"
            ) from exc

        self._fill_credentials()

        has_captcha = self._captcha_visible()
        if has_captcha:
            self.logger.info("")
            self.logger.info("=" * 68)
            self.logger.info("  需要你手动输入验证码")
            self.logger.info("  浏览器窗口已经打开，账号密码已自动填好。")
            self.logger.info("  请：1) 看浏览器里的验证码  2) 输入  3) 点『登 录』")
            self.logger.info("  程序会自动检测登录成功，然后继续。")
            self.logger.info("=" * 68)
            self.logger.info("")
            self.session.bring_to_front()
            try:
                page.locator(LOGIN["captcha_input"]).click(timeout=3_000)
            except PlaywrightError:
                pass
            self._wait_for_login_result(self.settings.login_timeout_s)
        else:
            # 没有验证码的备用分支：直接点登录
            self.logger.info("[login] 未检测到验证码，尝试自动登录。")
            try:
                page.wait_for_function(
                    "typeof cgStuLoginSubmit === 'function'", timeout=10_000
                )
            except PlaywrightError:
                self.logger.warning(
                    "[login] 警告：页面加密脚本未就绪，登录可能失败。"
                )
            page.locator(LOGIN["submit"]).click()
            self._wait_for_login_result(30)

        try:
            page.wait_for_load_state("domcontentloaded", timeout=15_000)
        except PlaywrightError:
            pass
        page.wait_for_timeout(1_000)
        self.logger.info("[login] 登录成功 ✅  当前页面：%s", page.title())
        self.logger.info("[login] URL：%s", page.url)
        self.session.screenshot("login_ok")
        self.session.save_storage_state()
