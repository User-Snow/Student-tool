"""离线单元测试：不联网、不启动浏览器。

运行：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import Settings, mask_secret, parse_dotenv
from core.batch import BatchRunner
from core.dispatcher import DispatchOutcome
from core.errors import AutomationError, LLMError
from core.extractor import normalize_question_text
from core.objective import (
    BlankQuestion,
    ChoiceGroup,
    ChoiceOption,
    ChoiceQuestion,
    ask_blank_answers,
    ask_choice_answer,
    parse_json_payload,
)
from core.result_parser import extract_score
from core.scanner import ProblemLink, infer_kind, parse_max_score, parse_score
from core.solver import extract_cpp_code, save_code
from core.submissions import SubmissionWorkspace, sanitize_filename
from core.submitter import Submitter


class TestDotenv(unittest.TestCase):
    def test_quoted_password_with_at_sign(self) -> None:
        values = parse_dotenv('CG_PASSWORD="@Example123"\nCG_USERNAME=20260001\n')
        self.assertEqual(values["CG_PASSWORD"], "@Example123")
        self.assertEqual(values["CG_USERNAME"], "20260001")

    def test_comments_and_export(self) -> None:
        text = """
        # comment
        export KEY=value
        URL=https://example.com/a?x=1#frag
        WITH_COMMENT=abc   # 这是注释
        QUOTED="a # b"
        """
        values = parse_dotenv(text)
        self.assertEqual(values["KEY"], "value")
        self.assertEqual(values["URL"], "https://example.com/a?x=1#frag")
        self.assertEqual(values["WITH_COMMENT"], "abc")
        self.assertEqual(values["QUOTED"], "a # b")

    def test_invalid_line_ignored(self) -> None:
        values = parse_dotenv("没有等号\n123BAD=x\nOK=1\n")
        self.assertEqual(values, {"OK": "1"})


class TestTextNormalize(unittest.TestCase):
    def test_nbsp_and_blank_lines(self) -> None:
        raw = "标题\u00a0A  \r\n\r\n\r\n    缩进保留\n结尾   \n"
        text = normalize_question_text(raw)
        self.assertEqual(text, "标题 A\n\n    缩进保留\n结尾")

    def test_zero_width_removed(self) -> None:
        self.assertEqual(normalize_question_text("a\u200bb\ufeff"), "ab")


class TestExtractCode(unittest.TestCase):
    def test_fenced_cpp_with_prose(self) -> None:
        response = (
            "下面是代码：\n```cpp\n#include <iostream>\n"
            "int main() { std::cout << 1; return 0; }\n```\n希望有帮助。"
        )
        code = extract_cpp_code(response)
        self.assertTrue(code.startswith("#include <iostream>"))
        self.assertIn("int main()", code)
        self.assertNotIn("```", code)
        self.assertTrue(code.endswith("\n"))

    def test_language_tag_c_plus_plus(self) -> None:
        response = "```c++\n#include <cstdio>\nint main(){return 0;}\n```"
        code = extract_cpp_code(response)
        self.assertTrue(code.startswith("#include <cstdio>"))

    def test_no_fence_trim_to_include(self) -> None:
        response = (
            "思路：直接模拟即可。\n"
            "#include <bits/stdc++.h>\n"
            "using namespace std;\n"
            "int main(){return 0;}\n"
        )
        code = extract_cpp_code(response)
        self.assertTrue(code.startswith("#include <bits/stdc++.h>"))
        self.assertNotIn("思路", code)

    def test_prefers_real_code_block(self) -> None:
        response = (
            "说明块：\n```text\n这不是代码\n```\n"
            "代码块：\n```cpp\n#include <iostream>\nint main(){return 0;}\n```\n"
        )
        code = extract_cpp_code(response)
        self.assertIn("#include <iostream>", code)

    def test_empty_raises(self) -> None:
        with self.assertRaises(LLMError):
            extract_cpp_code("   ")

    def test_save_code_uses_lf(self) -> None:
        target = PROJECT_ROOT / "workspace" / "_test_answer.cpp"
        try:
            save_code("int main() {\n  return 0;\n}\n", target)
            raw = target.read_bytes()
            self.assertNotIn(b"\r\n", raw)
            self.assertTrue(raw.endswith(b"\n"))
        finally:
            target.unlink(missing_ok=True)


class TestSubmitClassification(unittest.TestCase):
    def classify(self, text: str, dialogs: list[str] | None = None):
        return Submitter._classify(None, text, dialogs or [])  # type: ignore[arg-type]

    def test_score_positive_is_success(self) -> None:
        confirmed, detail = self.classify("最后一次提交时间: 2026-11-08\n得分：7.00")
        self.assertTrue(confirmed)
        self.assertIn("7", detail)

    def test_score_zero_is_failure(self) -> None:
        confirmed, _ = self.classify("得分：0.00\n成功编译,但有警告信息.")
        self.assertFalse(confirmed)

    def test_compile_error(self) -> None:
        confirmed, _ = self.classify("编译错误\nmain.cpp:1: error: ...")
        self.assertFalse(confirmed)

    def test_all_correct_without_score(self) -> None:
        confirmed, _ = self.classify("测试数据1 完全正确\n测试数据2 完全正确")
        self.assertTrue(confirmed)

    def test_loading_is_unknown(self) -> None:
        confirmed, _ = self.classify("正在评测，请稍候……")
        self.assertIsNone(confirmed)

    def test_dialog_file_warning(self) -> None:
        confirmed, detail = self.classify("", ["请输入要提交的文件!"])
        self.assertFalse(confirmed)
        self.assertIn("文件", detail)


class TestScannerHelpers(unittest.TestCase):
    def test_parse_scores(self) -> None:
        self.assertEqual(parse_score("最后一次提交时间... 得分：7.00"), 7.0)
        self.assertEqual(parse_score("得分: 0.00"), 0.0)
        self.assertIsNone(parse_score("没有分数"))
        self.assertEqual(parse_max_score(["标题", "7.00", "批阅"]), 7.0)
        self.assertEqual(parse_max_score(["标题", "5.00"]), 5.0)
        self.assertIsNone(parse_max_score(["标题", "不是数字"]))

    def test_infer_kind(self) -> None:
        self.assertEqual(
            infer_kind("编程题", "/assignment/programList.jsp?proNum=1", False),
            "program",
        )
        self.assertEqual(
            infer_kind(
                "程序片段编程题",
                "/assignment/programFillGapList.jsp?proNum=1",
                False,
            ),
            "program_fill_gap",
        )
        self.assertEqual(
            infer_kind("填空题", "", True),
            "inline_fill",
        )
        self.assertEqual(
            infer_kind("选择题", "/assignment/choiceList.jsp?proNum=1", False),
            "choice",
        )

    def test_batch_filter_skips_full_score(self) -> None:
        runner = BatchRunner(None, Settings.load())  # type: ignore[arg-type]
        problems = [
            ProblemLink(
                order=1,
                number="1.",
                title="满分题",
                kind="program",
                url="https://example.com/1",
                section="编程题",
                max_score=7,
                score=7,
                submitted=True,
                full_score=True,
            ),
            ProblemLink(
                order=2,
                number="2.",
                title="零分题",
                kind="program",
                url="https://example.com/2",
                section="编程题",
                max_score=7,
                score=0,
                submitted=True,
                full_score=False,
            ),
            ProblemLink(
                order=3,
                number="1.",
                title="内联填空",
                kind="inline_fill",
                url="https://example.com/assign",
                section="填空题",
                max_score=None,
                score=None,
                submitted=True,
                full_score=False,
                form_id="answerForm1",
            ),
        ]
        selected, skipped = runner.select_problems(problems)
        self.assertEqual([item.order for item in selected], [2])
        self.assertEqual({item.order for item, _ in skipped}, {1, 3})


class _FakeSolver:
    def __init__(self, content: str) -> None:
        self.content = content

    def complete(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return self.content, {"total_tokens": 1}, "fake"


class TestObjectiveHelpers(unittest.TestCase):
    def test_parse_json_fence(self) -> None:
        self.assertEqual(
            parse_json_payload('```json\n{"answers": ["A"]}\n```'),
            {"answers": ["A"]},
        )

    def test_parse_json_invalid(self) -> None:
        with self.assertRaises(LLMError):
            parse_json_payload("没有 JSON")

    def test_extract_score(self) -> None:
        self.assertEqual(extract_score("得分：3.33\n测试数据1 输出错误"), 3.33)
        self.assertEqual(extract_score("得分: 10"), 10.0)
        self.assertIsNone(extract_score("编译错误"))

    def test_ask_choice_maps_letters(self) -> None:
        question = ChoiceQuestion(
            question="测试",
            groups=[
                ChoiceGroup(
                    name="q1",
                    kind="radio",
                    options=[
                        ChoiceOption("1", "A"),
                        ChoiceOption("2", "B"),
                        ChoiceOption("3", "C"),
                    ],
                ),
                ChoiceGroup(
                    name="q2",
                    kind="checkbox",
                    options=[
                        ChoiceOption("a", "A"),
                        ChoiceOption("b", "B"),
                        ChoiceOption("c", "C"),
                        ChoiceOption("d", "D"),
                    ],
                ),
            ],
        )
        solver = _FakeSolver('{"answers": ["C", "BD"]}')
        selected = ask_choice_answer(solver, question)  # type: ignore[arg-type]
        self.assertEqual(selected, [[2], [1, 3]])

    def test_ask_blank_count_mismatch(self) -> None:
        question = BlankQuestion(
            form_id="f1",
            form_selector="#f1",
            context="int a = [[BLANK1]]; int b = [[BLANK2]];",
            blank_names=["answer1", "answer2"],
        )
        solver = _FakeSolver('{"answers": ["1"]}')
        with self.assertRaises(LLMError):
            ask_blank_answers(solver, question)  # type: ignore[arg-type]


class _FakeSession:
    page = None

    def __init__(self) -> None:
        self.debug: list[str] = []

    def capture_debug(self, name: str) -> None:
        self.debug.append(name)


class TestBatchIsolation(unittest.TestCase):
    def test_one_failure_does_not_stop_batch(self) -> None:
        settings = Settings.load()
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            settings = dataclasses.replace(
                settings,
                workspace_dir=temp,
                artifacts_dir=temp,
                batch_delay_min_s=0,
                batch_delay_max_s=0,
            )
            session = _FakeSession()
            runner = BatchRunner(session, settings)  # type: ignore[arg-type]
            problems = [
                ProblemLink(
                    order=1,
                    number="1.",
                    title="会失败的题",
                    kind="program",
                    url="https://example.com/1",
                    section="编程题",
                    max_score=7,
                    score=0,
                    submitted=True,
                    full_score=False,
                ),
                ProblemLink(
                    order=2,
                    number="2.",
                    title="会成功的题",
                    kind="program",
                    url="https://example.com/2",
                    section="编程题",
                    max_score=7,
                    score=0,
                    submitted=True,
                    full_score=False,
                ),
            ]
            side_effect = [
                AutomationError("模拟网络错误"),
                DispatchOutcome(status="dry_run", kind="program", detail="ok"),
            ]
            with patch("core.batch.dispatch_and_solve", side_effect=side_effect), patch.object(
                BatchRunner, "_session_expired", return_value=False
            ):
                summary = runner.run(
                    problems, dry_run=True, auto_yes=True
                )
            self.assertEqual(len(summary.results), 2)
            self.assertEqual(summary.results[0].status, "failed")
            self.assertEqual(summary.results[1].status, "dry_run")
            self.assertEqual(len(session.debug), 1)


class TestSubmissionWorkspace(unittest.TestCase):
    def test_sanitize_filename(self) -> None:
        self.assertEqual(
            sanitize_filename("练习七 指针与字符串/实验"),
            "练习七_指针与字符串_实验",
        )
        self.assertEqual(sanitize_filename('a:b*c?"d'), "a_b_c_d")
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("   "), "untitled")

    def test_create_unique_dir_and_paths(self) -> None:
        base = Settings.load()
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            settings = dataclasses.replace(
                base,
                workspace_dir=temp,
                submissions_dir=temp / "submissions",
            )
            now = datetime(2026, 11, 8, 15, 30, 0)
            workspace = SubmissionWorkspace.create(
                settings, "练习七 指针与字符串", now=now
            )
            self.assertEqual(
                workspace.root.name,
                "20261108_153000_练习七_指针与字符串",
            )
            second = SubmissionWorkspace.create(
                settings, "练习七 指针与字符串", now=now
            )
            self.assertEqual(second.root.name, workspace.root.name + "_2")

            problem = ProblemLink(
                order=3,
                number="2.",
                title="小数化分数",
                kind="program",
                url="https://example.com",
                section="编程题",
                max_score=7,
                score=0,
                submitted=True,
                full_score=False,
            )
            self.assertEqual(
                workspace.path_for(problem).name,
                "03_小数化分数.cpp",
            )
            self.assertEqual(
                workspace.path_for(problem, revision=2).name,
                "03_小数化分数_rev2.cpp",
            )

    def test_save_code_is_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "03_小数化分数.cpp"
            save_code("int main() { return 0; }\n", target)
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                "int main() { return 0; }\n",
            )
            self.assertEqual(list(Path(temp_dir).glob("*.tmp")), [])


class TestSettings(unittest.TestCase):
    def test_endpoint_normalization(self) -> None:
        settings = Settings.load()
        self.assertTrue(settings.llm_endpoint.endswith("/chat/completions"))
        with_complete = dataclasses.replace(
            settings, llm_base_url="https://api.deepseek.com/chat/completions"
        )
        self.assertEqual(
            with_complete.llm_endpoint,
            "https://api.deepseek.com/chat/completions",
        )

    def test_default_target(self) -> None:
        settings = Settings.load()
        self.assertEqual(settings.question_index, 2)
        self.assertIn("练习七", settings.exercise_name)

    def test_mask_secret(self) -> None:
        self.assertEqual(mask_secret(""), "(未设置)")
        self.assertEqual(mask_secret("12345678"), "12****78")


if __name__ == "__main__":
    unittest.main(verbosity=2)
