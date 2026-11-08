"""浏览器生命周期：用持久化上下文保存登录态，避免每次重新登录。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from config.settings import Settings
from core.errors import BrowserError


class BrowserSession:
    """with BrowserSession(settings) as session: session.page ..."""

    def __init__(self, settings: Settings, logger: logging.Logger | None = None) -> None:
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.browser")
        self._playwright: Playwright | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None

    # ------------------------------------------------------------------
    def __enter__(self) -> "BrowserSession":
        self.settings.ensure_dirs()
        try:
            self._playwright = sync_playwright().start()
            self.context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.settings.user_data_dir),
                headless=self.settings.headless,
                slow_mo=self.settings.slow_mo_ms,
                viewport={"width": 1440, "height": 1000},
                locale="zh-CN",
                accept_downloads=False,
                args=["--start-maximized"],
            )
            self.context.set_default_timeout(self.settings.page_timeout_ms)
            self._restore_storage_state()
            self.page = (
                self.context.pages[0] if self.context.pages else self.context.new_page()
            )
            self.page.set_default_timeout(self.settings.page_timeout_ms)
            self.logger.info(
                "[browser] 已启动 Chromium（%s），资料目录：%s",
                "headless" if self.settings.headless else "有头",
                self.settings.user_data_dir,
            )
            return self
        except Exception as exc:  # noqa: BLE001 - 统一转换成可读错误
            self._close_quietly()
            raise BrowserError(
                "Chromium 启动失败。若提示浏览器不存在，请先执行："
                "`python -m playwright install chromium`。原始错误："
                f"{exc}"
            ) from exc

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.settings.keep_browser_open and not self.settings.headless:
            try:
                input("\n[browser] 按 Enter 关闭浏览器……")
            except (EOFError, KeyboardInterrupt):
                pass
        self._close_quietly()

    def _close_quietly(self) -> None:
        if self.context is not None:
            try:
                self.context.close()
            except Exception:  # noqa: BLE001
                pass
            self.context = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:  # noqa: BLE001
                pass
            self._playwright = None

    # ------------------------------------------------------------------
    def _restore_storage_state(self) -> None:
        """恢复上次保存的 cookies。

        关键点：CG 的 JSESSIONID 是 session cookie（expires=-1），
        Chromium 的用户资料目录不会持久化它，所以必须额外保存/注入
        storage_state，否则每次启动都算"未登录"。
        """
        path = self.settings.storage_state_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning("[browser] 登录态文件损坏，忽略：%s", exc)
            return
        cookies = data.get("cookies") or []
        if not cookies:
            return
        try:
            self.context.add_cookies(cookies)  # type: ignore[union-attr]
            self.logger.info("[browser] 已恢复 %d 个登录 cookie。", len(cookies))
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[browser] 恢复登录态失败：%s", exc)

    def save_storage_state(self) -> None:
        if self.context is None:
            return
        path = self.settings.storage_state_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.context.storage_state(path=str(path))
            self.logger.info("[browser] 登录态已保存：%s", path)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[browser] 保存登录态失败：%s", exc)

    def require_page(self) -> Page:
        if self.page is None or self.page.is_closed():
            raise BrowserError("浏览器页面已关闭，无法继续操作。")
        return self.page

    def goto(self, url: str) -> Any:
        page = self.require_page()
        self.logger.info("[browser] 打开：%s", url)
        response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        if response is not None and response.status >= 400:
            self.logger.warning("[browser] HTTP 状态码：%s", response.status)
        return response

    def bring_to_front(self) -> None:
        try:
            self.require_page().bring_to_front()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    def _artifact_path(self, name: str, suffix: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)
        return self.settings.artifacts_dir / f"{stamp}_{safe}{suffix}"

    def screenshot(self, name: str, full_page: bool = False) -> Path | None:
        page = self.page
        if page is None or page.is_closed():
            return None
        path = self._artifact_path(name, ".png")
        try:
            page.screenshot(path=str(path), full_page=full_page)
            self.logger.debug("[browser] 截图：%s", path)
            return path
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[browser] 截图失败：%s", exc)
            return None

    def save_html(self, name: str) -> Path | None:
        page = self.page
        if page is None or page.is_closed():
            return None
        path = self._artifact_path(name, ".html")
        try:
            path.write_text(page.content(), encoding="utf-8")
            self.logger.debug("[browser] HTML：%s", path)
            return path
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[browser] 保存 HTML 失败：%s", exc)
            return None

    def capture_debug(self, name: str) -> dict[str, Path | None]:
        """出错时同时留截图和 HTML，方便复盘。"""
        return {"screenshot": self.screenshot(name), "html": self.save_html(name)}
