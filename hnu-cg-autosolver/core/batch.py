"""批量模式：扫描 → 过滤（满分/已提交）→ 逐题分流 → 随机延迟 → 汇总。

安全设计的核心：
- 单题失败只记录，不中断整个批次；
- 每题开始前检查登录态，session 过期就停止；
- 默认跳过满分题和"已提交但分数未知"的题，避免误重做；
- 正式提交前只做一次总确认（--yes 可跳过）。
"""

from __future__ import annotations

import json
import logging
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime

from playwright.sync_api import Error as PlaywrightError

from config.settings import Settings
from core.browser import BrowserSession
from core.console import print_path
from core.dispatcher import DispatchOutcome, dispatch_and_solve
from core.errors import AutomationError
from core.scanner import ProblemLink
from core.submissions import SubmissionWorkspace


@dataclass
class BatchItemResult:
    order: int
    title: str
    section: str
    kind: str
    status: str          # success / failed / unconfirmed / dry_run
    detail: str
    duration_s: float
    answer_path: str | None = None


@dataclass
class BatchSummary:
    total_scanned: int
    selected: int
    skipped: int
    cancelled: bool = False
    archive_dir: str | None = None
    results: list[BatchItemResult] = field(default_factory=list)

    @property
    def success(self) -> int:
        return sum(1 for item in self.results if item.status == "success")

    @property
    def failed(self) -> int:
        return sum(1 for item in self.results if item.status == "failed")

    @property
    def unconfirmed(self) -> int:
        return sum(1 for item in self.results if item.status == "unconfirmed")

    @property
    def dry_run(self) -> int:
        return sum(1 for item in self.results if item.status == "dry_run")


class BatchRunner:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.batch")

    # ------------------------------------------------------------------
    def select_problems(
        self,
        problems: list[ProblemLink],
        include_full_score: bool = False,
        include_submitted: bool = False,
        limit: int | None = None,
    ) -> tuple[list[ProblemLink], list[tuple[ProblemLink, str]]]:
        selected: list[ProblemLink] = []
        skipped: list[tuple[ProblemLink, str]] = []

        for problem in problems:
            if problem.kind == "unknown":
                skipped.append((problem, "未知题型，需 --probe 确认"))
                continue
            if problem.full_score and not include_full_score:
                skipped.append((problem, "已满分"))
                continue
            if (
                problem.submitted
                and problem.score is None
                and not include_submitted
            ):
                skipped.append((problem, "已提交但分数未知"))
                continue
            if limit is not None and len(selected) >= limit:
                skipped.append((problem, f"超出 --limit {limit}"))
                continue
            selected.append(problem)

        return selected, skipped

    # ------------------------------------------------------------------
    def _session_expired(self) -> bool:
        page = self.session.page
        if page is None or page.is_closed():
            return True
        try:
            form = page.locator("form[name='loginForm']")
            return form.count() > 0 and form.first.is_visible()
        except PlaywrightError:
            return False

    # ------------------------------------------------------------------
    def run(
        self,
        problems: list[ProblemLink],
        *,
        dry_run: bool,
        include_full_score: bool = False,
        include_submitted: bool = False,
        limit: int | None = None,
        auto_yes: bool = False,
        submission_workspace: SubmissionWorkspace | None = None,
        list_url: str | None = None,
    ) -> BatchSummary:
        selected, skipped = self.select_problems(
            problems,
            include_full_score=include_full_score,
            include_submitted=include_submitted,
            limit=limit,
        )
        summary = BatchSummary(
            total_scanned=len(problems),
            selected=len(selected),
            skipped=len(skipped),
            archive_dir=str(submission_workspace.root) if submission_workspace else None,
        )
        if submission_workspace is not None:
            print_path("本次代码归档目录", submission_workspace.root)

        if skipped:
            self.logger.info("")
            self.logger.info("跳过 %d 道题：", len(skipped))
            for problem, reason in skipped:
                self.logger.info(
                    "  ⏭️  [%02d] %-24s %s", problem.order, problem.title, reason
                )

        if not selected:
            self.logger.info("没有需要处理的题目。")
            return summary

        self.logger.info("")
        self.logger.info("=" * 72)
        self.logger.info(
            "准备处理 %d 道题（%s）",
            len(selected),
            "dry-run，不提交" if dry_run else "真实提交",
        )
        for problem in selected:
            self.logger.info(
                "  [%02d] %-6s %s", problem.order, problem.kind, problem.display_name
            )
        self.logger.info("=" * 72)

        if not dry_run and not auto_yes:
            if not sys.stdin.isatty():
                self.logger.error(
                    "非交互终端不会自动批量提交；确认无误后请加 --yes。"
                )
                summary.cancelled = True
                return summary
            answer = input(
                f"\n>>> 即将批量处理 {len(selected)} 道题并提交，输入 yes 继续，其他取消："
            )
            if answer.strip().lower() not in ("yes", "y", "是", "确认"):
                self.logger.warning("已取消批量任务。")
                summary.cancelled = True
                return summary

        for index, problem in enumerate(selected, start=1):
            if self._session_expired():
                self.logger.error("登录态已失效，停止批量任务。请重新 --login-only。")
                print("[batch] [FAIL] 登录态已失效，停止批量任务。", flush=True)
                break

            if index > 1 and not dry_run:
                delay = random.uniform(
                    self.settings.batch_delay_min_s,
                    self.settings.batch_delay_max_s,
                )
                self.logger.info("[batch] 随机等待 %.1f 秒，模拟真人操作……", delay)
                print(f"[batch] 随机等待 {delay:.1f} 秒……", flush=True)
                time.sleep(max(0.0, delay))

            print("")
            print(
                f">>> 准备处理第 {index}/{len(selected)} 题：《{problem.title}》",
                flush=True,
            )
            self.logger.info("")
            self.logger.info(
                "[batch] 进度 %d/%d：%s", index, len(selected), problem.display_name
            )
            started = time.monotonic()
            try:
                outcome: DispatchOutcome = dispatch_and_solve(
                    problem,
                    session=self.session,
                    settings=self.settings,
                    logger=self.logger,
                    dry_run=dry_run,
                    submission_workspace=submission_workspace,
                )
                elapsed = time.monotonic() - started
                item = BatchItemResult(
                    order=problem.order,
                    title=problem.title,
                    section=problem.section,
                    kind=outcome.kind,
                    status=outcome.status,
                    detail=outcome.detail,
                    duration_s=round(elapsed, 2),
                    answer_path=str(outcome.answer_path) if outcome.answer_path else None,
                )
                summary.results.append(item)
                if item.status == "success":
                    self.logger.info("[batch] [OK] 成功：%s（%.1fs）", problem.title, elapsed)
                    print(f"[batch] [OK] 提交成功：{problem.title}（{elapsed:.1f}s）", flush=True)
                elif item.status == "dry_run":
                    self.logger.info("[batch] [DRY-RUN]：%s（%.1fs）", problem.title, elapsed)
                    print(f"[batch] [DRY-RUN] 未提交：{problem.title}", flush=True)
                elif item.status == "failed":
                    self.logger.error(
                        "[batch] [FAIL] 失败：%s（%s），继续下一题。",
                        problem.title,
                        outcome.detail,
                    )
                    print(f"[batch] [FAIL] 提交失败：{problem.title}（{outcome.detail}）", flush=True)
                else:
                    self.logger.warning(
                        "[batch] [WARN] 未确认：%s（%s），继续下一题。",
                        problem.title,
                        outcome.detail,
                    )
                    print(f"[batch] [WARN] 结果未确认：{problem.title}", flush=True)
            except KeyboardInterrupt:
                raise
            except AutomationError as exc:
                elapsed = time.monotonic() - started
                self.session.capture_debug(f"batch_fail_{problem.order}")
                self.logger.error(
                    "[batch] [FAIL] 第 %d 题异常：%s；已跳过，继续下一题。",
                    problem.order,
                    exc,
                )
                print(
                    f"[batch] [FAIL] 第 {problem.order} 题失败：{exc}；继续下一题。",
                    flush=True,
                )
                self.logger.debug("异常堆栈：", exc_info=True)
                summary.results.append(
                    BatchItemResult(
                        order=problem.order,
                        title=problem.title,
                        section=problem.section,
                        kind=problem.kind,
                        status="failed",
                        detail=str(exc)[:500],
                        duration_s=round(elapsed, 2),
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 批量模式必须隔离单题异常
                elapsed = time.monotonic() - started
                self.session.capture_debug(f"batch_crash_{problem.order}")
                self.logger.exception(
                    "[batch] [FAIL] 第 %d 题未预期异常：%s；已跳过，继续下一题。",
                    problem.order,
                    exc,
                )
                summary.results.append(
                    BatchItemResult(
                        order=problem.order,
                        title=problem.title,
                        section=problem.section,
                        kind=problem.kind,
                        status="failed",
                        detail=f"未预期异常：{exc}"[:500],
                        duration_s=round(elapsed, 2),
                    )
                )
            finally:
                if list_url:
                    self._return_to_list(list_url, dry_run)

        self._print_summary(summary)
        self._write_report(summary, submission_workspace)
        return summary

    # ------------------------------------------------------------------
    def _return_to_list(self, list_url: str, dry_run: bool) -> None:
        """每题结束（成功或失败）都回到作业列表页，为下一题做准备。"""
        if dry_run:
            print(">>> dry-run 完成，正在返回作业列表页...", flush=True)
        else:
            print(">>> 提交完成，正在返回作业列表页...", flush=True)
        page = self.session.page
        if page is None or page.is_closed():
            return
        try:
            self.session.goto(list_url)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15_000)
            except PlaywrightError:
                pass
            page.wait_for_timeout(800)
            print(">>> 已返回作业列表页。", flush=True)
        except Exception as exc:  # noqa: BLE001 - 返回列表失败不应该中断批处理
            self.logger.warning("[batch] 返回列表页失败：%s", exc)
            print(f"[batch] [WARN] 返回列表页失败：{exc}", flush=True)

    # ------------------------------------------------------------------
    def _print_summary(self, summary: BatchSummary) -> None:
        self.logger.info("")
        self.logger.info("=" * 72)
        self.logger.info("批量结果汇总")
        self.logger.info("-" * 72)
        if summary.results:
            for item in summary.results:
                label = {
                    "success": "[OK] 成功",
                    "failed": "[FAIL] 失败",
                    "unconfirmed": "[WARN] 未确认",
                    "dry_run": "[DRY-RUN]",
                }.get(item.status, item.status)
                self.logger.info(
                    "[%02d] %-8s %-24s %6.1fs  %s",
                    item.order,
                    label,
                    item.title[:24],
                    item.duration_s,
                    item.detail[:80],
                )
        else:
            self.logger.info("（没有实际处理题目）")
        self.logger.info("-" * 72)
        self.logger.info(
            "扫描 %d 题，选中 %d 题，跳过 %d 题 | 成功 %d / 失败 %d / 未确认 %d / dry-run %d",
            summary.total_scanned,
            summary.selected,
            summary.skipped,
            summary.success,
            summary.failed,
            summary.unconfirmed,
            summary.dry_run,
        )
        if summary.archive_dir:
            print_path("代码归档目录", summary.archive_dir)
        self.logger.info("=" * 72)

    # ------------------------------------------------------------------
    def _write_report(
        self,
        summary: BatchSummary,
        submission_workspace: SubmissionWorkspace | None = None,
    ) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        payload = json.dumps(
            {
                "summary": {
                    "total_scanned": summary.total_scanned,
                    "selected": summary.selected,
                    "skipped": summary.skipped,
                    "cancelled": summary.cancelled,
                    "success": summary.success,
                    "failed": summary.failed,
                    "unconfirmed": summary.unconfirmed,
                    "dry_run": summary.dry_run,
                },
                "results": [asdict(item) for item in summary.results],
            },
            ensure_ascii=False,
            indent=2,
        )

        targets = [self.settings.artifacts_dir / f"{stamp}_batch_report.json"]
        if submission_workspace is not None:
            targets.append(submission_workspace.report_path)
        for path in targets:
            try:
                path.write_text(payload, encoding="utf-8")
                self.logger.info("批量报告：%s", path)
            except OSError as exc:
                self.logger.warning("批量报告写入失败（%s）：%s", path, exc)
