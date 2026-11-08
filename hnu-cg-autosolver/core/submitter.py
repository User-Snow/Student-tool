"""编程题提交：注入隐藏文件框 → 触发事件 → force 点击 → 读 iframe 结果。"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Dialog, Page
from playwright.sync_api import Error as PlaywrightError

from config.selectors import SUBMIT
from config.settings import Settings
from core.browser import BrowserSession
from core.errors import SubmissionError
from core.models import SubmitResult
from core.result_parser import (
    classify_result,
    collect_result_text,
    extract_score,
    wait_for_new_result,
)

_SETTLE_AFTER_SET_MS = 1_500
_SETTLE_AFTER_CLICK_MS = 800

_DISPATCH_EVENTS_JS = """
(selector) => {
    const input = document.querySelector(selector);
    if (!input) return 0;
    // JSP 老页面常把 onchange 绑在 jQuery 上，手动补发事件更稳
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return input.files ? input.files.length : 0;
}
"""


class Submitter:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.submit")

    # ------------------------------------------------------------------
    def _inject_file(self, page: Page, answer_path: Path) -> None:
        if not answer_path.exists():
            raise SubmissionError(f"答案文件不存在：{answer_path}")

        file_input = page.locator(SUBMIT["file_input"]).first
        print("[提交] 正在等待详情页的 #CGFILE ……", flush=True)
        try:
            file_input.wait_for(state="attached", timeout=15_000)
        except PlaywrightError as exc:
            self.session.capture_debug("submit_no_file_input")
            print(
                f"[提交] [FAIL] 找不到 #CGFILE；当前页面：{page.url}",
                flush=True,
            )
            raise SubmissionError(
                "页面里找不到 #CGFILE 文件输入框。请确认已进入题目详情页，"
                "并运行 `python main.py --probe` 检查 DOM。"
            ) from exc

        print("[提交] 已找到 #CGFILE，正在注入代码文件 ……", flush=True)
        self.logger.info("[submit] 注入文件：%s", answer_path)
        try:
            file_input.set_input_files(str(answer_path))
        except PlaywrightError as exc:
            self.session.capture_debug("submit_set_input_failed")
            print(f"[提交] [FAIL] set_input_files 失败：{exc}", flush=True)
            raise SubmissionError(f"set_input_files 失败：{exc}") from exc
        print(f"[提交] [OK] 上传代码成功：{answer_path.name}", flush=True)

        try:
            file_count = page.evaluate(_DISPATCH_EVENTS_JS, SUBMIT["file_input"])
        except PlaywrightError as exc:
            self.logger.warning("[submit] 补发 change/input 事件失败：%s", exc)
            file_count = -1
        self.logger.info("[submit] 已触发 change/input，input.files=%s", file_count)
        print(f"[提交] 已触发 change/input，input.files={file_count}", flush=True)
        page.wait_for_timeout(_SETTLE_AFTER_SET_MS)

    # ------------------------------------------------------------------
    def _find_judge_detail_url(self, page: Page) -> str | None:
        for frame in page.frames:
            if not (
                frame.name in ("showmessage", "showmessageFRAME")
                or "longtimerun" in frame.url
            ):
                continue
            try:
                link = frame.locator("a[href*='judgeDetailsRedirect']").first
                if link.count():
                    href = link.get_attribute("href")
                    if href:
                        return urljoin(page.url, href)
            except PlaywrightError:
                continue
        return None

    @staticmethod
    def _strip_html(value: str) -> str:
        text = re.sub(r"<[^>]+>", "", value or "")
        text = html.unescape(text).replace("\xa0", " ")
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    def _parse_judge_details(self, html_text: str) -> str:
        """从 judgeDetails.jsp 里提取每个失败用例的实际输出/期望输出。"""
        blocks = re.findall(
            r'id="wrongContent(\d+)"[^>]*>(.*?)</pre>.*?'
            r'id="rightContent\1"[^>]*>(.*?)</pre>',
            html_text,
            flags=re.DOTALL,
        )
        if not blocks:
            return ""
        lines = ["详细评测用例（实际输出 vs 期望输出）："]
        for index, wrong, right in blocks[:12]:
            actual = self._strip_html(wrong)
            expected = self._strip_html(right)
            lines.append(
                f"- 测试数据{index}: 实际输出={actual!r}；期望输出={expected!r}"
            )
        return "\n".join(lines)[:8000]

    def _fetch_detailed_feedback(self, page: Page) -> str:
        if not self.settings.fetch_judge_details:
            return ""
        url = self._find_judge_detail_url(page)
        if not url:
            return ""
        detail_page = None
        try:
            print("[提交] 正在抓取“详细评判结果”里的失败用例……", flush=True)
            detail_page = page.context.new_page()
            detail_page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            detail_page.wait_for_timeout(2500)
            body = detail_page.locator("body").inner_text(timeout=3_000)
            if "系统正在处理" in body or "judgeDetails.jsp" not in detail_page.url:
                direct = url.replace("judgeDetailsRedirect.jsp", "judgeDetails.jsp")
                detail_page.goto(direct, wait_until="domcontentloaded", timeout=30_000)
                detail_page.wait_for_timeout(2500)
            content = detail_page.content()
            feedback = self._parse_judge_details(content)
            if feedback:
                print("[提交] [OK] 已获取失败用例的实际/期望输出。", flush=True)
            else:
                print("[提交] 未解析到具体用例，继续使用评测摘要。", flush=True)
            return feedback
        except Exception as exc:  # noqa: BLE001 - 详情抓取失败不能影响主流程
            self.logger.warning("[submit] 抓取详细评判结果失败：%s", exc)
            return ""
        finally:
            if detail_page is not None:
                try:
                    detail_page.close()
                except PlaywrightError:
                    pass

    # ------------------------------------------------------------------
    def submit(
        self, answer_path: Path | None = None, max_score: float | None = None
    ) -> SubmitResult:
        page = self.session.require_page()
        answer_path = answer_path or self.settings.answer_path

        before_text = collect_result_text(page)
        dialogs: list[str] = []
        click_error: PlaywrightError | None = None

        def on_dialog(dialog: Dialog) -> None:
            dialogs.append(dialog.message)
            self.logger.info("[submit] 弹窗：%s", dialog.message)
            try:
                dialog.accept()
            except PlaywrightError:
                pass

        page.on("dialog", on_dialog)
        result_text = ""
        try:
            self._inject_file(page, answer_path)

            button = page.locator(SUBMIT["button"]).first
            try:
                button.wait_for(state="attached", timeout=10_000)
            except PlaywrightError as exc:
                self.session.capture_debug("submit_no_button")
                raise SubmissionError(
                    f"找不到提交按钮 {SUBMIT['button']}。请用 --probe 确认。"
                ) from exc

            self.session.screenshot("submit_before")
            self.logger.info("[submit] 点击提交按钮 %s（force=True）", SUBMIT["button"])
            print(f"[提交] 正在点击 {SUBMIT['button']} ……", flush=True)
            try:
                # force=True 跳过 visible/stable/receives-events 等 actionability 检查，
                # 用来对付被浮层遮住、或尺寸为 0 的老式按钮。
                button.click(force=True, timeout=15_000)
                print("[提交] 点击提交完毕，等待评测结果……", flush=True)
            except PlaywrightError as exc:
                click_error = exc
                print(f"[提交] [FAIL] 点击提交失败：{exc}", flush=True)
                self.logger.warning("[submit] 点击失败：%s", exc)

            if click_error is None:
                page.wait_for_timeout(_SETTLE_AFTER_CLICK_MS)
                result_text = wait_for_new_result(
                    page,
                    before_text,
                    dialogs,
                    self.settings.result_timeout_s,
                    logger=self.logger,
                )
        finally:
            try:
                page.remove_listener("dialog", on_dialog)
            except PlaywrightError:
                pass

        screenshot = self.session.screenshot("submit_after")
        if click_error is not None:
            raise SubmissionError(
                f"提交按钮点击失败：{click_error}。已保留截图，请人工检查。"
            )

        if result_text:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            try:
                (self.settings.artifacts_dir / f"{stamp}_submit_result.txt").write_text(
                    result_text, encoding="utf-8"
                )
            except OSError:
                pass

        confirmed, detail = classify_result(result_text, dialogs)
        score = extract_score(result_text + "\n" + "\n".join(dialogs))
        detailed_feedback = ""
        if (
            score is not None
            and (max_score is None or score < max_score - 0.001)
        ):
            detailed_feedback = self._fetch_detailed_feedback(page)

        self.logger.info("[submit] 判定：%s（%s），得分：%s", confirmed, detail, score)
        print(
            f"[提交] 评测结果判定：{confirmed}（{detail}），解析分数：{score}",
            flush=True,
        )
        if screenshot:
            self.logger.info("[submit] 提交后截图：%s", screenshot)
        return SubmitResult(
            confirmed=confirmed,
            detail=detail,
            dialogs=dialogs,
            screenshot=screenshot,
            score=score,
            raw_result=result_text,
            detailed_feedback=detailed_feedback,
        )

    # 保留这个方法名，兼容旧单测/调用
    def _classify(
        self, result_text: str, dialogs: list[str]
    ) -> tuple[bool | None, str]:
        return classify_result(result_text, dialogs)
