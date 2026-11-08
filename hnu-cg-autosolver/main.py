#!/usr/bin/env python3
"""湖南大学 CG 刷题系统自动化助手 —— 命令行入口。

常用命令：
    python main.py --check        # 只体检配置，不开浏览器
    python main.py --login-only   # 只登录，保存登录态
    python main.py --scan         # 扫描作业页所有题目并打印（不解题）
    python main.py --probe        # 登录 + 手动进题目页 + dump DOM（确认选择器）
    python main.py                # 默认：全自动接管（手动进任意练习列表页 → Enter）
    python main.py --dry-run      # 全自动演练：生成代码但不提交
    python main.py --single       # 旧的单题闭环（提交前二次确认）
    python main.py --single --dry-run  # 单题演练
    python main.py --batch        # 批量：自动进配置的练习，逐题提交（总确认一次）
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.metadata
import shutil
import sys
from pathlib import Path
from typing import Sequence

from config.settings import Settings
from core.batch import BatchRunner
from core.browser import BrowserSession
from core.errors import AutomationError, ConfigError
from core.extractor import QuestionExtractor
from core.logging_utils import setup_logging
from core.login import LoginManager
from core.navigator import Navigator
from core.probe import dump_page
from core.scanner import get_all_problem_links, get_exercise_name, print_problem_list
from core.solver import LLMSolver
from core.submissions import SubmissionWorkspace
from core.submitter import Submitter

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_AUTOMATION_ERROR = 2
EXIT_CANCELLED = 3
EXIT_SUBMIT_FAILED = 5
EXIT_UNCONFIRMED = 6
EXIT_BATCH_PARTIAL = 7


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hnu-cg-autosolver",
        description="湖南大学 CG 刷题系统自动化助手（Playwright + DeepSeek）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "默认（无参数）就是全自动接管：手动进任意练习的题目列表页，按 Enter 后逐题处理。\n"
            "单题旧流程请显式加 --single；只想演练加 --dry-run。\n"
            "注意：登录验证码需要人工输入，浏览器必须是有头模式（CG_HEADLESS=false）。"
        ),
    )
    parser.add_argument("--check", action="store_true", help="体检配置与环境，不启动浏览器")
    parser.add_argument("--login-only", action="store_true", help="只登录并保存登录态")
    parser.add_argument("--scan", action="store_true", help="扫描作业页所有题目并打印")
    parser.add_argument(
        "--auto-takeover",
        action="store_true",
        help="全自动接管：手动进题目列表页后按 Enter，之后不再询问直接逐题提交",
    )
    parser.add_argument(
        "--open-folder",
        action="store_true",
        help="结束后用资源管理器打开本次代码归档目录",
    )
    parser.add_argument(
        "--batch",
        action="store_true",
        help="批量模式：扫描 → 逐题分流 → 提交（失败自动跳过）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="批量模式最多处理 N 题（调试用，如 --limit 1）",
    )
    parser.add_argument(
        "--include-full-score",
        action="store_true",
        help="批量模式不跳过满分题（默认跳过）",
    )
    parser.add_argument(
        "--include-submitted",
        action="store_true",
        help="批量模式不跳过'已提交但分数未知'的题（如内联填空题）",
    )
    parser.add_argument("--delay-min", type=float, help="覆盖批量随机延迟下限（秒）")
    parser.add_argument("--delay-max", type=float, help="覆盖批量随机延迟上限（秒）")
    parser.add_argument("--probe", action="store_true", help="登录后 dump 当前题目页 DOM")
    parser.add_argument(
        "--single",
        action="store_true",
        help="旧的单题闭环（需要配置/指定一道题）；默认入口是全自动接管",
    )
    parser.add_argument(
        "--dry-run",
        "--no-submit",
        dest="dry_run",
        action="store_true",
        help="生成代码但不提交",
    )
    parser.add_argument("--mode", choices=("manual", "auto"), help="覆盖 CG_NAV_MODE")
    parser.add_argument("--exercise", help="覆盖目标练习名，如：练习七")
    parser.add_argument("--question", help="覆盖目标题目名，如：编程题2")
    parser.add_argument("--yes", action="store_true", help="提交前不再询问")
    parser.add_argument("--headless", action="store_true", help="无头模式（仅调试；验证码需有头）")
    parser.add_argument("--keep-open", action="store_true", help="流程结束后保留浏览器，按 Enter 再关闭")
    parser.add_argument("--verbose", action="store_true", help="控制台输出 DEBUG 日志")
    return parser


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def print_config(settings: Settings) -> None:
    print("\n当前配置")
    print("-" * 68)
    for label, value in settings.describe():
        print(f"  {label:<12}: {value}")
    print("-" * 68)


def print_question_preview(question, max_chars: int = 1500) -> None:
    print("\n" + "=" * 68)
    print(f"题目：{question.title}")
    print(f"URL ：{question.url}")
    print(f"字数：{question.char_count}")
    print("=" * 68)
    print(question.text[:max_chars])
    if question.char_count > max_chars:
        print(f"\n……（后面还有 {question.char_count - max_chars} 字，完整文本见 artifacts）")


def print_code_preview(code: str, max_lines: int = 60) -> None:
    lines = code.splitlines()
    print("\n" + "=" * 68)
    print(f"生成的 C++ 代码（共 {len(lines)} 行，前 {min(max_lines, len(lines))} 行）")
    print("=" * 68)
    for index, line in enumerate(lines[:max_lines], start=1):
        print(f"{index:3d} | {line}")
    if len(lines) > max_lines:
        print(f"... 还有 {len(lines) - max_lines} 行，完整文件见下方路径")


def confirm_submit(auto_yes: bool) -> bool:
    if auto_yes:
        return True
    if not sys.stdin.isatty():
        print("检测到非交互终端；为安全起见不自动提交（需要时加 --yes）。")
        return False
    answer = input("\n>>> 确认提交到 CG？输入 yes 回车提交，其他任意输入取消：")
    return answer.strip().lower() in ("yes", "y", "是", "确认")


# ---------------------------------------------------------------------------
# --check
# ---------------------------------------------------------------------------
def run_check(settings: Settings) -> int:
    print_config(settings)
    print("\n环境体检")
    print("-" * 68)
    critical_ok = True

    py_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    print(f"  Python            : {py_version}")
    if sys.version_info < (3, 10):
        print("  ❌ 需要 Python 3.10+（项目使用了 X | None 类型语法）")
        critical_ok = False

    env_file = settings.project_root / ".env"
    print(f"  .env              : {'存在' if env_file.exists() else '不存在（请复制 .env.example）'}")

    if settings.has_credentials:
        print(f"  账号              : {settings.masked_account()} ✅")
    else:
        print("  ❌ 账号/密码未配置：检查 .env 的 CG_USERNAME / CG_PASSWORD")
        critical_ok = False

    print(
        f"  题目              : {settings.exercise_name} → "
        f"{settings.question_name}（第 {settings.question_index} 题）"
    )

    try:
        version = importlib.metadata.version("playwright")
        print(f"  Playwright        : {version} ✅")
    except importlib.metadata.PackageNotFoundError:
        print("  ❌ 未安装 Playwright：pip install -r requirements.txt")
        critical_ok = False

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
        if executable.exists():
            print(f"  Chromium          : {executable} ✅")
        else:
            print("  ❌ Chromium 未安装：python -m playwright install chromium")
            critical_ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"  ❌ Playwright 检查失败：{exc}")
        critical_ok = False

    if settings.llm_api_key:
        print("  DeepSeek Key      : 已配置 ✅")
    else:
        print("  ⚠️  DeepSeek Key   : 未配置（--dry-run 之前必须填 DEEPSEEK_API_KEY）")

    if not settings.prompt_path.exists():
        print(f"  ❌ 提示词文件缺失：{settings.prompt_path}")
        critical_ok = False
    else:
        print(f"  提示词            : {settings.prompt_path} ✅")

    compiler = shutil.which("g++")
    print(f"  g++（可选）       : {compiler or '未安装，跳过本地编译检查'}")

    if settings.headless:
        print("  ⚠️  CG_HEADLESS=true：登录验证码需要人工输入，建议改为 false")

    print("-" * 68)
    if critical_ok:
        print("体检通过。下一步：python main.py --login-only")
        return EXIT_OK
    print("体检未通过，请先修复上面的 ❌。")
    return EXIT_CHECK_FAILED


# ---------------------------------------------------------------------------
# 各阶段
# ---------------------------------------------------------------------------
def run_login_only(settings: Settings, logger) -> int:
    with BrowserSession(settings, logger) as session:
        LoginManager(session, settings, logger).ensure_logged_in()
        session.screenshot("login_only")
    print("\n登录态已保存：")
    print(f"  cookies : {settings.storage_state_path}")
    print(f"  浏览器  : {settings.user_data_dir}")
    print("下次运行会优先复用，通常不需要再输验证码。")
    return EXIT_OK


def run_probe(settings: Settings, logger) -> int:
    with BrowserSession(settings, logger) as session:
        LoginManager(session, settings, logger).ensure_logged_in()
        Navigator(session, settings, logger).goto_question()
        dump_page(session, logger)
    return EXIT_OK


def run_scan(settings: Settings, logger) -> int:
    with BrowserSession(settings, logger) as session:
        LoginManager(session, settings, logger).ensure_logged_in()
        Navigator(session, settings, logger).open_assignment()
        problems = get_all_problem_links(session.require_page())
        print_problem_list(problems, logger)
        if not problems:
            logger.error("没有扫描到题目，请用 --probe 检查作业页 DOM。")
            return EXIT_AUTOMATION_ERROR
    return EXIT_OK


def _create_archive(session: BrowserSession, settings: Settings, logger) -> SubmissionWorkspace:
    page = session.require_page()
    exercise = get_exercise_name(page, fallback=settings.exercise_name)
    workspace = SubmissionWorkspace.create(settings, exercise)
    logger.info("[archive] 练习名称：%s", exercise)
    return workspace


def _open_archive(
    settings: Settings,
    logger,
    workspace: SubmissionWorkspace | None,
    open_folder: bool,
) -> None:
    if workspace is None:
        return
    if not (open_folder or settings.auto_open_folder):
        return
    if workspace.open_folder():
        logger.info("[archive] 已打开归档目录：%s", workspace.root)
    else:
        logger.warning(
            "[archive] 自动打开失败，请手动打开：%s", workspace.root
        )


def _batch_exit_code(summary) -> int:
    if summary.cancelled:
        return EXIT_CANCELLED
    if summary.selected == 0:
        return EXIT_OK
    if not summary.results:
        return EXIT_BATCH_PARTIAL
    if (
        summary.failed
        or summary.unconfirmed
        or len(summary.results) < summary.selected
    ):
        return EXIT_BATCH_PARTIAL
    return EXIT_OK


def run_batch(
    settings: Settings,
    logger,
    *,
    dry_run: bool,
    auto_yes: bool,
    include_full_score: bool,
    include_submitted: bool,
    limit: int | None,
    open_folder: bool = False,
) -> int:
    if not settings.llm_api_key:
        logger.error(
            "批量模式需要 DEEPSEEK_API_KEY（选择题/填空题/编程题都要调用 LLM）。"
        )
        logger.error("请先编辑 .env 填入 Key，或先用 `--scan` 只扫描。")
        return EXIT_AUTOMATION_ERROR

    with BrowserSession(settings, logger) as session:
        try:
            LoginManager(session, settings, logger).ensure_logged_in()
            Navigator(session, settings, logger).open_assignment()
            page = session.require_page()
            list_url = page.url
            problems = get_all_problem_links(page)
            print_problem_list(problems, logger)
            if not problems:
                logger.error("没有扫描到题目，请用 --probe 检查作业页 DOM。")
                return EXIT_AUTOMATION_ERROR

            workspace = _create_archive(session, settings, logger)
            runner = BatchRunner(session, settings, logger)
            summary = runner.run(
                problems,
                dry_run=dry_run,
                include_full_score=include_full_score,
                include_submitted=include_submitted,
                limit=limit,
                auto_yes=auto_yes or not settings.confirm_before_submit,
                submission_workspace=workspace,
                list_url=list_url,
            )
            _open_archive(settings, logger, workspace, open_folder)
            return _batch_exit_code(summary)
        except Exception:
            session.capture_debug("batch_error")
            raise


def run_auto_takeover(
    settings: Settings,
    logger,
    *,
    dry_run: bool,
    open_folder: bool,
    limit: int | None = None,
) -> int:
    """极简全自动：手动进题目列表 → Enter → 之后零询问。"""
    if settings.headless:
        logger.error("--auto-takeover 需要可见浏览器（手动进列表页），请设置 CG_HEADLESS=false。")
        return EXIT_AUTOMATION_ERROR
    if not settings.llm_api_key:
        logger.error("--auto-takeover 需要 DEEPSEEK_API_KEY，请先编辑 .env。")
        return EXIT_AUTOMATION_ERROR
    if not sys.stdin.isatty():
        logger.error("--auto-takeover 需要交互终端（等待你按 Enter）。")
        return EXIT_AUTOMATION_ERROR

    with BrowserSession(settings, logger) as session:
        try:
            LoginManager(session, settings, logger).ensure_logged_in()
            page = session.require_page()
            session.bring_to_front()

            logger.info("")
            logger.info("=" * 72)
            logger.info("  全自动接管模式")
            logger.info("  1) 请在浏览器里进入任意一个练习的【题目列表页】")
            logger.info("  2) 确认能看到题目列表后，回到终端按 Enter")
            logger.info("  3) 之后不再询问，程序自动扫描、过滤、逐题提交")
            logger.info("=" * 72)

            problems = []
            for attempt in range(1, 6):
                try:
                    input(f"\n>>> 已到达题目列表页，按 Enter 开始接管（{attempt}/5）：")
                except EOFError:
                    logger.error("当前终端无法交互输入。")
                    return EXIT_AUTOMATION_ERROR
                page.wait_for_timeout(600)
                problems = get_all_problem_links(page)
                if problems:
                    break
                logger.warning(
                    "当前页没有扫描到题目，请确认你停在作业的题目列表页，再按一次 Enter。"
                )

            if not problems:
                logger.error("连续 5 次没有扫描到题目，已停止。")
                return EXIT_AUTOMATION_ERROR

            list_url = page.url
            print_problem_list(problems, logger)
            workspace = _create_archive(session, settings, logger)

            logger.info("")
            logger.info("接管开始：不再有任何确认提示。")
            runner = BatchRunner(session, settings, logger)
            summary = runner.run(
                problems,
                dry_run=dry_run,
                include_full_score=False,   # 自动过滤满分
                include_submitted=False,    # 自动过滤"已提交但分数未知"
                limit=limit,
                auto_yes=True,              # 零确认
                submission_workspace=workspace,
                list_url=list_url,
            )
            _open_archive(settings, logger, workspace, open_folder)
            return _batch_exit_code(summary)
        except Exception:
            session.capture_debug("auto_takeover_error")
            raise


def run_workflow(settings: Settings, logger, dry_run: bool, auto_yes: bool) -> int:
    with BrowserSession(settings, logger) as session:
        try:
            LoginManager(session, settings, logger).ensure_logged_in()
            Navigator(session, settings, logger).goto_question()
            question = QuestionExtractor(session, settings, logger).extract()
            print_question_preview(question)

            result = LLMSolver(settings, logger).solve(question)
            print_code_preview(result.code)

            if dry_run or not settings.auto_submit:
                print("\n[dry-run] 已生成代码，未提交。")
                print(f"答案文件：{result.answer_path}")
                print("确认代码没问题后，运行 `python main.py --yes` 完成提交。")
                return EXIT_OK

            if settings.confirm_before_submit and not confirm_submit(auto_yes):
                print("\n已取消提交。答案文件保留：", result.answer_path)
                return EXIT_CANCELLED

            submit_result = Submitter(session, settings, logger).submit()

            print("\n" + "=" * 68)
            if submit_result.confirmed is True:
                print("✅ 提交成功（页面出现了成功文案）")
            elif submit_result.confirmed is False:
                print("❌ 提交失败（页面出现了失败文案）")
            else:
                print("⚠️ 提交动作已完成，但没有捕捉到明确结果，请查看截图确认。")
            print(f"说明：{submit_result.detail}")
            if submit_result.screenshot:
                print(f"截图：{submit_result.screenshot}")
            print("=" * 68)

            if submit_result.confirmed is False:
                return EXIT_SUBMIT_FAILED
            if submit_result.confirmed is None:
                return EXIT_UNCONFIRMED
            return EXIT_OK
        except Exception:
            session.capture_debug("workflow_error")
            raise


# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    base = Settings.load()

    overrides: dict = {}
    if args.mode:
        overrides["nav_mode"] = args.mode
    if args.exercise:
        overrides["exercise_name"] = args.exercise
    if args.question:
        overrides["question_name"] = args.question
    if args.headless:
        overrides["headless"] = True
    if args.keep_open:
        overrides["keep_browser_open"] = True
    if args.delay_min is not None:
        overrides["batch_delay_min_s"] = args.delay_min
    if args.delay_max is not None:
        overrides["batch_delay_max_s"] = args.delay_max
    settings = dataclasses.replace(base, **overrides)
    settings.ensure_dirs()

    logger = setup_logging(settings.logs_dir, verbose=args.verbose)
    logger.info("湖南大学 CG 自动刷题助手")
    logger.info("项目目录：%s", settings.project_root)
    logger.debug("配置：%s", settings.describe())

    try:
        if settings.batch_delay_min_s < 0 or settings.batch_delay_max_s < 0:
            raise ConfigError("批量延迟不能是负数。")
        if settings.batch_delay_min_s > settings.batch_delay_max_s:
            raise ConfigError("CG_BATCH_DELAY_MIN 不能大于 CG_BATCH_DELAY_MAX。")
        if args.limit is not None and args.limit < 1:
            raise ConfigError("--limit 必须是正整数。")
        if args.check:
            return run_check(settings)
        if args.login_only:
            return run_login_only(settings, logger)
        if args.scan:
            return run_scan(settings, logger)
        if args.auto_takeover or not (
            args.check
            or args.login_only
            or args.scan
            or args.batch
            or args.probe
            or args.single
        ):
            return run_auto_takeover(
                settings,
                logger,
                dry_run=args.dry_run,
                open_folder=args.open_folder,
                limit=args.limit,
            )
        if args.batch:
            return run_batch(
                settings,
                logger,
                dry_run=args.dry_run,
                auto_yes=args.yes,
                include_full_score=args.include_full_score,
                include_submitted=args.include_submitted,
                limit=args.limit,
                open_folder=args.open_folder,
            )
        if args.probe:
            return run_probe(settings, logger)
        if args.single:
            return run_workflow(
                settings, logger, dry_run=args.dry_run, auto_yes=args.yes
            )
        return run_auto_takeover(
            settings,
            logger,
            dry_run=args.dry_run,
            open_folder=args.open_folder,
            limit=args.limit,
        )
    except AutomationError as exc:
        logger.error("")
        logger.error("❌ 流程中止：%s", exc)
        logger.debug("异常堆栈：", exc_info=True)
        logger.error("详细日志：%s", settings.logs_dir)
        return EXIT_AUTOMATION_ERROR
    except KeyboardInterrupt:
        logger.warning("\n已手动中断。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
