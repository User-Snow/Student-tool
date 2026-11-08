"""题型分流器：进去一题，判断题型，调用对应解题/提交逻辑。

题型判断优先级：
1. #CGFILE / input[type=file]  → 编程题（文件上传）
2. input[type=radio|checkbox] → 选择题
3. textarea / input.cloze / input[type=text] → 填空题 / 程序片段题
4. 以上都没有 → 按扫描器给的 kind 兜底，仍不认识则报 Unsupported
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Dialog, Page
from playwright.sync_api import Error as PlaywrightError

from config.selectors import SUBMIT
from config.settings import Settings
from core.browser import BrowserSession
from core.console import print_path
from core.errors import AutomationError, ExtractionError, SubmissionError
from core.extractor import QuestionExtractor
from core.models import SubmitResult
from core.objective import (
    apply_choice_answer,
    ask_blank_answers,
    ask_choice_answer,
    extract_blank_question,
    extract_choice_question,
    fill_blank_values,
    submit_inline_form,
)
from core.result_parser import (
    classify_result,
    collect_result_text,
    wait_for_new_result,
)
from core.scanner import ProblemLink
from core.solver import LLMSolver
from core.submissions import SubmissionWorkspace
from core.submitter import Submitter
from core.validator import check_cpp_syntax

BUTTON_SELECTORS = [
    "#cgSubmitBtn",
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('提交')",
    "button:has-text('提 交')",
]


@dataclass
class DispatchOutcome:
    status: str            # success / failed / unconfirmed / dry_run
    kind: str
    detail: str
    answer_path: Path | None = None
    result: SubmitResult | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("success", "dry_run")


def _safe_name(text: str, limit: int = 40) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)
    return cleaned[:limit] or "problem"


class ProblemDispatcher:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
        submission_workspace: SubmissionWorkspace | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.dispatch")
        self.solver = LLMSolver(settings, self.logger)
        self.submission_workspace = submission_workspace

    # ------------------------------------------------------------------
    def dispatch(
        self, problem: ProblemLink | str, dry_run: bool = False
    ) -> DispatchOutcome:
        if isinstance(problem, str):
            problem = ProblemLink(
                order=1,
                number="",
                title=problem,
                kind="unknown",
                url=problem,
                section="",
                max_score=None,
                score=None,
                submitted=False,
                full_score=False,
            )

        if problem.kind == "inline_fill":
            return self._solve_inline_fill(problem, dry_run)

        page = self.session.require_page()
        self.logger.info("")
        self.logger.info("-" * 70)
        self.logger.info("[dispatch] 第 %d 题：%s", problem.order, problem.display_name)
        self._goto_detail(problem)

        kind = self._detect_kind(page, problem)
        self.logger.info("[dispatch] DOM 判定题型：%s", kind)

        if kind == "program":
            return self._solve_program(problem, dry_run)
        if kind == "choice":
            return self._solve_choice(problem, dry_run)
        if kind in ("program_fill_gap", "fill", "inline_fill"):
            return self._solve_blank(problem, dry_run, kind)
        raise AutomationError(
            f"不支持的题型：{kind}。请用 --probe 查看页面 DOM。"
        )

    # ------------------------------------------------------------------
    def _goto_detail(self, problem: ProblemLink, phase: str = "打开") -> None:
        """从列表页点击题目标题进入答题详情页，并确认详情控件已出现。

        不能假设"作业列表页 == 答题详情页"：列表页只有表格和分数，
        #CGFILE / #cgSubmitBtn 都在点击题目标题后的详情页里。
        """
        page = self.session.require_page()
        if phase == "打开":
            print(
                f">>> 正在点击题目标题，跳转至答题页...（{problem.title}）",
                flush=True,
            )
        else:
            print(f">>> 正在重新打开答题页...（{problem.title}）", flush=True)
        self.logger.info("[dispatch] %s详情页：%s", phase, problem.url)

        clicked = False
        if "assignment/index.jsp" in page.url:
            clicked = self._click_title_on_list_page(problem)
            if clicked:
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15_000)
                except PlaywrightError:
                    pass
                page.wait_for_timeout(1_200)

        if not clicked or self._detail_marker_count(page) == 0:
            if clicked:
                print(
                    f"[第 {problem.order} 题] 点击后仍未出现详情控件，改用 URL 直接打开。",
                    flush=True,
                )
            elif "assignment/index.jsp" in page.url:
                print(
                    f"[第 {problem.order} 题] 列表页未点中标题，改用 URL 直接打开：{problem.url}",
                    flush=True,
                )
            else:
                print(
                    f"[第 {problem.order} 题] 当前不在列表页，直接打开详情 URL：{problem.url}",
                    flush=True,
                )
            self.session.goto(problem.url)
            page.wait_for_timeout(1_200)

        self._ensure_not_login_page(page)
        self._wait_detail_ready(problem)

    def _detail_marker_count(self, page: Page) -> int:
        total = 0
        for selector in (
            "#CGFILE",
            "input[type='file']",
            "#cgSubmitBtn",
            "input[type='radio']",
            "input[type='checkbox']",
            "textarea",
            "input.cloze",
        ):
            try:
                total += page.locator(selector).count()
            except PlaywrightError:
                continue
        return total

    def _click_title_on_list_page(self, problem: ProblemLink) -> bool:
        page = self.session.require_page()
        title = problem.title
        if not title:
            return False
        candidates = [
            page.get_by_role("link", name=title),
            page.locator("a").filter(has_text=title),
        ]
        for locator in candidates:
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(min(count, 5)):
                item = locator.nth(index)
                try:
                    if item.is_visible():
                        item.click(timeout=8_000)
                        page.wait_for_timeout(1_000)
                        print(
                            f">>> 已点击题目标题，正在等待答题页加载...（{title}）",
                            flush=True,
                        )
                        return True
                except PlaywrightError:
                    continue
        return False

    def _wait_detail_ready(self, problem: ProblemLink, timeout_ms: int = 15_000) -> None:
        page = self.session.require_page()
        selectors = [
            "#CGFILE",
            "input[type='file']",
            "#cgSubmitBtn",
            "input[type='radio']",
            "input[type='checkbox']",
            "textarea",
            "input.cloze",
        ]
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            for selector in selectors:
                try:
                    if page.locator(selector).count() > 0:
                        print(
                            f"[第 {problem.order} 题] 详情页已就绪（发现 {selector}）",
                            flush=True,
                        )
                        self.logger.info("[dispatch] 详情页就绪：%s", selector)
                        self._wait_question_container(problem)
                        return
                except PlaywrightError:
                    continue
            page.wait_for_timeout(500)

        self.session.capture_debug(f"detail_not_ready_{problem.order}")
        raise SubmissionError(
            "跳转后没有发现答题控件（#CGFILE / radio / textarea）。\n"
            f"题目 URL：{problem.url}\n"
            f"实际 URL：{page.url}\n"
            "可能原因：扫描到的链接不是详情页、登录态失效、或页面加载超时。"
        )

    def _wait_question_container(self, problem: ProblemLink) -> None:
        page = self.session.require_page()
        container = page.locator(".cgProblemContentClass").first
        try:
            container.wait_for(state="attached", timeout=15_000)
            print(
                ">>> 成功进入答题页，正在提取完整题干...",
                flush=True,
            )
            self.logger.info("[dispatch] .cgProblemContentClass 已加载")
        except PlaywrightError:
            print(
                "[dispatch] 警告：未检测到 .cgProblemContentClass，"
                "将使用标题/整页兜底提取。",
                flush=True,
            )

    def _ensure_program_detail(self, problem: ProblemLink) -> None:
        """代码生成后，提交前再次确认当前页就是带 #CGFILE 的详情页。"""
        page = self.session.require_page()
        if page.locator("#CGFILE").count() == 0:
            print(
                f"[第 {problem.order} 题] 当前页没有 #CGFILE，重新跳转详情页后提交。",
                flush=True,
            )
            self._goto_detail(problem, phase="重新打开")
        try:
            page.locator("#CGFILE").first.wait_for(
                state="attached", timeout=15_000
            )
            page.locator("#cgSubmitBtn").first.wait_for(
                state="attached", timeout=10_000
            )
        except PlaywrightError as exc:
            self.session.capture_debug(f"program_detail_missing_{problem.order}")
            raise SubmissionError(
                f"第 {problem.order} 题详情页缺少 #CGFILE 或 #cgSubmitBtn，无法提交。\n"
                f"题目 URL：{problem.url}\n实际 URL：{page.url}"
            ) from exc
        self._ensure_program_language(problem)
        print(
            f"[第 {problem.order} 题] 提交控件已确认：#CGFILE + #cgSubmitBtn",
            flush=True,
        )

    def _ensure_program_language(self, problem: ProblemLink) -> None:
        """不同作业的默认语言可能不同（有的默认 c，会拒绝 .cpp）。

        真实案例：练习八默认 progLanguage=c，提交 .cpp 会弹
        “文件格式不对，源文件后缀仅限于：.c”。这里统一切到 c++。
        """
        page = self.session.require_page()
        selector = "select[name='progLanguage']"
        select = page.locator(selector)
        if select.count() == 0:
            print(
                f"[第 {problem.order} 题] 未发现编程语言选择框，按页面默认语言提交。",
                flush=True,
            )
            return
        current = select.first.input_value()
        if current in ("c++", "cpp", "C++"):
            print(f"[第 {problem.order} 题] 编程语言已为 {current}。", flush=True)
            return
        print(
            f"[第 {problem.order} 题] 默认语言是 {current}，与 .cpp 不匹配，切换为 c++ ……",
            flush=True,
        )
        try:
            select.first.select_option("c++")
        except PlaywrightError:
            try:
                select.first.select_option(label="c++")
            except PlaywrightError as exc:
                raise SubmissionError(
                    f"第 {problem.order} 题无法切换编程语言为 c++：{exc}"
                ) from exc
        page.wait_for_timeout(300)
        print(
            f"[第 {problem.order} 题] 编程语言已切换为 {select.first.input_value()}。",
            flush=True,
        )

    # ------------------------------------------------------------------
    def _ensure_not_login_page(self, page: Page) -> None:
        try:
            form = page.locator("form[name='loginForm']")
            if form.count() and form.first.is_visible():
                raise AutomationError("登录态已失效，请先运行 `python main.py --login-only`。")
        except PlaywrightError:
            pass

    def _detect_kind(self, page: Page, problem: ProblemLink) -> str:
        checks = [
            ("program", "#CGFILE"),
            ("program", "input[type='file']"),
            ("choice", "input[type='radio']"),
            ("choice", "input[type='checkbox']"),
            ("fill", "textarea"),
            ("fill", "input.cloze"),
            ("fill", "input[type='text']"),
        ]
        for kind, selector in checks:
            try:
                if page.locator(selector).count() > 0:
                    if kind == "fill" and problem.kind == "program_fill_gap":
                        return "program_fill_gap"
                    return kind
            except PlaywrightError:
                continue
        if problem.kind in ("program", "program_fill_gap", "fill", "choice"):
            return problem.kind
        return "unknown"

    # ------------------------------------------------------------------
    # 编程题
    # ------------------------------------------------------------------
    def _answer_path(self, problem: ProblemLink, revision: int) -> Path:
        if self.submission_workspace is not None:
            return self.submission_workspace.path_for(problem, revision=revision)
        suffix = "" if revision <= 0 else f"_rev{revision}"
        return (
            self.settings.answers_dir
            / f"{problem.order:02d}_{_safe_name(problem.title)}{suffix}.cpp"
        )

    def _solve_program(
        self, problem: ProblemLink, dry_run: bool
    ) -> DispatchOutcome:
        question = QuestionExtractor(self.session, self.settings, self.logger).extract()
        max_score = problem.max_score
        max_revisions = max(0, self.settings.max_revisions)
        print(
            f"[第 {problem.order} 题] 满分：{max_score if max_score is not None else '未知'}；"
            f"未满分最多修改 {max_revisions} 次。",
            flush=True,
        )

        result = None
        submit_result = None
        score: float | None = None
        feedback = ""
        previous_code = ""

        for attempt in range(max_revisions + 1):
            answer_path = self._answer_path(problem, attempt)

            if attempt == 0:
                result = self.solver.solve(question, answer_path=answer_path)
                print_path("初版代码已保存", result.answer_path)
            else:
                print(
                    f">>> 当前得分 {score}/{max_score}，未满分，"
                    f"第 {attempt}/{max_revisions} 次让模型修改代码...",
                    flush=True,
                )
                result = self.solver.revise(
                    question=question,
                    previous_code=previous_code,
                    feedback=feedback,
                    score=score,
                    max_score=max_score,
                    revision=attempt,
                    answer_path=answer_path,
                )
                print_path(f"第 {attempt} 次修改版已保存", result.answer_path)

            previous_code = result.code
            print(
                f"[第 {problem.order} 题] 代码生成完成（{len(result.code.splitlines())} 行，"
                f"第 {attempt + 1} 次提交），准备提交。",
                flush=True,
            )

            if self.settings.compile_check:
                check = check_cpp_syntax(result.answer_path)
                if check.skipped:
                    print("[编译检查] 未找到 g++/clang++，跳过本地编译。", flush=True)
                elif check.ok:
                    print("[编译检查] [OK] 语法检查通过。", flush=True)
                elif check.toolchain_issue:
                    print(
                        "[编译检查] 本机 MinGW/libstdc++ 版本过旧，"
                        "无法编译 <filesystem>；跳过阻断，继续提交。",
                        flush=True,
                    )
                else:
                    print(
                        f"[编译检查] [FAIL] 代码未通过编译，错误：\n{check.output[:1200]}",
                        flush=True,
                    )
                    if dry_run:
                        return DispatchOutcome(
                            status="dry_run",
                            kind="program",
                            detail="本地编译失败（dry-run 不提交）",
                            answer_path=result.answer_path,
                        )
                    if attempt >= max_revisions:
                        return DispatchOutcome(
                            status="failed",
                            kind="program",
                            detail=f"本地编译失败，已修改 {max_revisions} 次",
                            answer_path=result.answer_path,
                        )
                    feedback = f"本地 g++ 编译错误：\n{check.output}"
                    print(
                        f">>> 编译失败，准备第 {attempt + 1} 次修改...",
                        flush=True,
                    )
                    time.sleep(1)
                    continue

            if dry_run:
                self.logger.info(
                    "[dispatch] [dry-run] 编程题已生成代码，未提交：%s",
                    result.answer_path,
                )
                print(
                    f"[第 {problem.order} 题] dry-run：只生成代码，不提交。",
                    flush=True,
                )
                return DispatchOutcome(
                    status="dry_run",
                    kind="program",
                    detail=f"生成 {len(result.code.splitlines())} 行代码，未提交",
                    answer_path=result.answer_path,
                )

            # 关键：生成代码期间页面可能已经变化；提交前重新跳一次详情页。
            print(
                ">>> 大模型代码生成成功，正在上传并提交...",
                flush=True,
            )
            self._goto_detail(problem, phase="提交前重新打开")
            self._ensure_program_detail(problem)
            submit_result = Submitter(
                self.session, self.settings, self.logger
            ).submit(
                answer_path=result.answer_path,
                max_score=max_score,
            )

            score = submit_result.score
            feedback = submit_result.raw_result or submit_result.detail
            if submit_result.detailed_feedback:
                feedback = f"{feedback}\n\n{submit_result.detailed_feedback}"

            if score is not None and max_score is not None and score >= max_score - 0.001:
                print(
                    f">>> 第 {problem.order} 题已满分：{score}/{max_score}"
                    f"（第 {attempt + 1} 次提交）",
                    flush=True,
                )
                return DispatchOutcome(
                    status="success",
                    kind="program",
                    detail=f"得分 {score:g}/{max_score:g}（第 {attempt + 1} 次提交）",
                    answer_path=result.answer_path,
                    result=submit_result,
                )

            if max_score is None:
                # 没有满分基准时无法判断，按原有 confirmed 结果返回，避免无限重试
                print(
                    f"[第 {problem.order} 题] 未知满分，停止自动修改。",
                    flush=True,
                )
                return self._outcome_from_result(
                    "program", submit_result, result.answer_path
                )

            if score is None and submit_result.confirmed is None:
                print(
                    f"[第 {problem.order} 题] 未解析到分数，停止自动修改，"
                    "请查看截图/日志。",
                    flush=True,
                )
                return self._outcome_from_result(
                    "program", submit_result, result.answer_path
                )

            if attempt >= max_revisions:
                print(
                    f">>> 第 {problem.order} 题达到最大修改次数 {max_revisions}，"
                    f"当前得分 {score}/{max_score}，不再重试。",
                    flush=True,
                )
                return DispatchOutcome(
                    status="failed",
                    kind="program",
                    detail=(
                        f"得分 {score}/{max_score}，已修改 {max_revisions} 次仍未满分"
                    ),
                    answer_path=result.answer_path,
                    result=submit_result,
                )

            print(
                f">>> 第 {problem.order} 题得分 {score}/{max_score}，未满分，"
                f"准备第 {attempt + 1} 次修改...",
                flush=True,
            )
            time.sleep(1)

        # 理论上不会走到这里
        return self._outcome_from_result(
            "program", submit_result, result.answer_path if result else None
        )

    # ------------------------------------------------------------------
    # 选择题
    # ------------------------------------------------------------------
    def _solve_choice(
        self, problem: ProblemLink, dry_run: bool
    ) -> DispatchOutcome:
        page = self.session.require_page()
        question = extract_choice_question(page)
        self.logger.info(
            "[dispatch] 选择题：%d 组，共 %d 个选项",
            question.group_count,
            sum(len(group.options) for group in question.groups),
        )
        selected = ask_choice_answer(self.solver, question)
        answer_brief = "; ".join(
            ",".join(
                f"{chr(ord('A') + index)}" for index in indices
            )
            for indices in selected
        )
        self.logger.info("[dispatch] 模型答案：%s", answer_brief)

        if dry_run:
            self.session.screenshot(f"choice_dryrun_{problem.order}")
            return DispatchOutcome(
                status="dry_run",
                kind="choice",
                detail=f"答案 {answer_brief}（未勾选/未提交）",
            )

        checked = apply_choice_answer(page, question, selected)
        self.logger.info("[dispatch] 已勾选 %d 个选项", checked)
        if checked == 0:
            raise ExtractionError("选项点击后没有变成 checked 状态。")

        submit_result = self._submit_page(page)
        return self._outcome_from_result("choice", submit_result)

    # ------------------------------------------------------------------
    # 填空题 / 程序片段题
    # ------------------------------------------------------------------
    def _solve_blank(
        self, problem: ProblemLink, dry_run: bool, kind: str
    ) -> DispatchOutcome:
        page = self.session.require_page()
        form_selector = f"#{problem.form_id}" if problem.form_id else None
        question = extract_blank_question(page, form_selector)
        self.logger.info(
            "[dispatch] 填空题：%d 个空，form=%s",
            question.blank_count,
            question.form_selector,
        )
        answers = ask_blank_answers(self.solver, question)
        for index, answer in enumerate(answers, start=1):
            self.logger.info("  [blank %d] %s", index, answer[:120])

        if dry_run:
            self.session.screenshot(f"blank_dryrun_{problem.order}")
            return DispatchOutcome(
                status="dry_run",
                kind=kind,
                detail=f"生成 {len(answers)} 个空答案，未填入/未提交",
            )

        filled = fill_blank_values(page, question, answers)
        if filled < 0:
            raise ExtractionError(
                f"填写空格失败（返回值 {filled}），表单可能已变化。"
            )
        self.logger.info("[dispatch] 已填写 %d 个空", filled)

        if question.form_id and kind == "inline_fill":
            # 作业页内联填空题：只提交一次
            submit_result = self._submit_page(
                page, form_id=question.form_id
            )
        else:
            submit_result = self._submit_page(page)
        return self._outcome_from_result(kind, submit_result)

    # ------------------------------------------------------------------
    def _solve_inline_fill(
        self, problem: ProblemLink, dry_run: bool
    ) -> DispatchOutcome:
        page = self.session.require_page()
        if "assignment/index.jsp" not in page.url:
            self.session.goto(problem.url)
            page.wait_for_timeout(1_000)
        self.logger.info("")
        self.logger.info("-" * 70)
        self.logger.info("[dispatch] 内联填空题：%s", problem.display_name)
        return self._solve_blank(problem, dry_run, "inline_fill")

    # ------------------------------------------------------------------
    def _find_submit_button(self, page: Page) -> Any | None:
        for selector in BUTTON_SELECTORS:
            locator = page.locator(selector)
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for index in range(min(count, 5)):
                item = locator.nth(index)
                try:
                    if item.is_visible():
                        return item
                except PlaywrightError:
                    continue
        return None

    def _submit_page(
        self, page: Page, form_id: str | None = None
    ) -> SubmitResult:
        before_text = collect_result_text(page, include_main=True)
        dialogs: list[str] = []

        def on_dialog(dialog: Dialog) -> None:
            dialogs.append(dialog.message)
            self.logger.info("[dispatch] 弹窗：%s", dialog.message)
            try:
                dialog.accept()
            except PlaywrightError:
                pass

        page.on("dialog", on_dialog)
        result_text = ""
        print(f"[提交] 当前页面：{page.url}", flush=True)
        try:
            if form_id:
                self.logger.info("[dispatch] 提交内联表单 #%s", form_id)
                print(f"[提交] 正在提交内联表单 #{form_id} ……", flush=True)
                if not submit_inline_form(page, form_id):
                    raise SubmissionError(f"找不到内联表单 #{form_id}")
                print("[提交] 表单提交动作已发出。", flush=True)
            else:
                button = self._find_submit_button(page)
                if button is None:
                    self.session.capture_debug("dispatch_no_submit_button")
                    raise SubmissionError(
                        "找不到提交按钮。请用 --probe 确认按钮选择器。"
                    )
                self.session.screenshot("dispatch_before_submit")
                self.logger.info("[dispatch] 点击提交按钮（force=True）")
                print("[提交] 找到提交按钮，正在点击……", flush=True)
                button.click(force=True, timeout=15_000)
                print("[提交] 点击提交完毕，等待评测结果……", flush=True)

            page.wait_for_timeout(800)
            result_text = wait_for_new_result(
                page,
                before_text,
                dialogs,
                self.settings.result_timeout_s,
                include_main=True,
                logger=self.logger,
            )
        finally:
            try:
                page.remove_listener("dialog", on_dialog)
            except PlaywrightError:
                pass

        screenshot = self.session.screenshot("dispatch_after_submit")
        if result_text:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            try:
                (self.settings.artifacts_dir / f"{stamp}_dispatch_result.txt").write_text(
                    result_text, encoding="utf-8"
                )
            except OSError:
                pass
        confirmed, detail = classify_result(result_text, dialogs)
        self.logger.info("[dispatch] 判定：%s（%s）", confirmed, detail)
        return SubmitResult(
            confirmed=confirmed,
            detail=detail,
            dialogs=dialogs,
            screenshot=screenshot,
        )

    # ------------------------------------------------------------------
    def _outcome_from_result(
        self,
        kind: str,
        result: SubmitResult,
        answer_path: Path | None = None,
    ) -> DispatchOutcome:
        if result.confirmed is True:
            status = "success"
        elif result.confirmed is False:
            status = "failed"
        else:
            status = "unconfirmed"
        return DispatchOutcome(
            status=status,
            kind=kind,
            detail=result.detail,
            answer_path=answer_path,
            result=result,
        )


# ---------------------------------------------------------------------------
# 用户要求的函数名：dispatch_and_solve(problem_url)
# ---------------------------------------------------------------------------
def dispatch_and_solve(
    problem_url: ProblemLink | str,
    *,
    session: BrowserSession,
    settings: Settings,
    logger: logging.Logger | None = None,
    dry_run: bool = False,
    submission_workspace: SubmissionWorkspace | None = None,
) -> DispatchOutcome:
    return ProblemDispatcher(
        session,
        settings,
        logger,
        submission_workspace=submission_workspace,
    ).dispatch(problem_url, dry_run=dry_run)
