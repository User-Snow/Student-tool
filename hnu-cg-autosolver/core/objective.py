"""选择题 / 填空题（含程序片段编程题）的 DOM 抽取与 LLM 作答。

设计原则：
- 选择题：按 name 分组，收集每个选项的 value + label，让 LLM 只返回选项字母；
- 填空题：把表单里的 input/textarea 替换成 [[BLANKn]] 再交给 LLM，
  让它返回一个与空格数量严格相等的 JSON 数组；
- 填涂：选择题用 JS 原生 click（会触发 change），填空题直接写 value，
  避免填空题的 oninput 自动提交把一次答题拆成 13 次 POST。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from playwright.sync_api import Page

from core.errors import ExtractionError, LLMError
from core.solver import LLMSolver


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
@dataclass
class ChoiceOption:
    value: str
    label: str
    checked: bool = False


@dataclass
class ChoiceGroup:
    name: str
    kind: str              # radio / checkbox
    options: list[ChoiceOption] = field(default_factory=list)


@dataclass
class ChoiceQuestion:
    question: str
    groups: list[ChoiceGroup] = field(default_factory=list)

    @property
    def group_count(self) -> int:
        return len(self.groups)


@dataclass
class BlankQuestion:
    form_id: str
    form_selector: str
    context: str
    blank_names: list[str] = field(default_factory=list)

    @property
    def blank_count(self) -> int:
        return len(self.blank_names)


# ---------------------------------------------------------------------------
# 通用 JSON 解析
# ---------------------------------------------------------------------------
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def parse_json_payload(text: str) -> dict[str, Any]:
    """从 LLM 回复里提取 JSON 对象，容忍 ```json 围栏和前后解释。"""
    raw = (text or "").strip()
    fence = _FENCE_RE.search(raw)
    if fence:
        raw = fence.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMError(f"模型没有返回 JSON：{text[:300]!r}")
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型返回的 JSON 无法解析：{exc}；原文：{text[:300]!r}") from exc
    if not isinstance(data, dict):
        raise LLMError("模型返回的 JSON 顶层不是对象。")
    return data


def _option_letter(index: int) -> str:
    return chr(ord("A") + index)


# ---------------------------------------------------------------------------
# 选择题
# ---------------------------------------------------------------------------
_CHOICE_JS = r"""
() => {
    const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
    const container = document.querySelector(".cgProblemContentClass") || document.body;
    const question = clean(container.innerText).slice(0, 8000);
    const inputs = Array.from(document.querySelectorAll("input[type=radio], input[type=checkbox]"));
    const groups = new Map();
    for (const el of inputs) {
        if (el.disabled) continue;
        const name = el.name || "__single__";
        let label = "";
        try {
            if (el.labels && el.labels.length) {
                label = Array.from(el.labels).map((x) => clean(x.innerText)).join(" ");
            }
        } catch (e) {}
        if (!label) {
            let parent = el.parentElement;
            if (parent) label = clean(parent.innerText);
        }
        if (!label || label.length > 300) label = el.value || "";
        if (!groups.has(name)) {
            groups.set(name, { name: name, kind: el.type, options: [] });
        }
        groups.get(name).options.push({
            value: el.value || "",
            label: label.slice(0, 300),
            checked: !!el.checked,
        });
    }
    return {
        question: question,
        groups: Array.from(groups.values()).filter((g) => g.options.length > 0),
    };
}
"""


def extract_choice_question(page: Page) -> ChoiceQuestion:
    data = page.evaluate(_CHOICE_JS)
    groups = [
        ChoiceGroup(
            name=group["name"],
            kind=group.get("kind", "radio"),
            options=[
                ChoiceOption(
                    value=option.get("value", ""),
                    label=option.get("label", ""),
                    checked=bool(option.get("checked")),
                )
                for option in group.get("options", [])
            ],
        )
        for group in data.get("groups", [])
    ]
    if not groups:
        raise ExtractionError(
            "页面里没有找到 radio/checkbox 选项。请用 --probe 确认选择题 DOM。"
        )
    return ChoiceQuestion(question=data.get("question", ""), groups=groups)


def _build_choice_prompt(question: ChoiceQuestion) -> str:
    lines = [
        "请完成下面的选择题。",
        "题目：",
        question.question,
        "",
        "选项：",
    ]
    for group_index, group in enumerate(question.groups, start=1):
        lines.append(
            f"第 {group_index} 组（{'单选' if group.kind == 'radio' else '多选'}，"
            f"name={group.name}）："
        )
        for option_index, option in enumerate(group.options):
            lines.append(
                f"  {_option_letter(option_index)}. {option.label}"
            )
    lines.extend(
        [
            "",
            "要求：",
            f"1. 一共 {len(question.groups)} 组，必须每组都给出答案；",
            "2. 只输出 JSON，格式：{\"answers\": [\"A\", \"BC\"]}；",
            "3. 单选写一个字母，多选写多个字母（如 \"BD\"），不要解释。",
        ]
    )
    return "\n".join(lines)


def ask_choice_answer(
    solver: LLMSolver, question: ChoiceQuestion
) -> list[list[int]]:
    """返回每组被选中的 option 下标。"""
    content, _, _ = solver.complete(
        "你是严谨的选择题答题器，只输出 JSON，不输出解释。",
        _build_choice_prompt(question),
        temperature=0.0,
        max_tokens=512,
    )
    data = parse_json_payload(content)
    raw_answers = data.get("answers")
    if not isinstance(raw_answers, list) or len(raw_answers) != len(question.groups):
        raise LLMError(
            f"选择题答案数量不符：需要 {len(question.groups)} 组，"
            f"模型返回：{raw_answers!r}"
        )

    selected: list[list[int]] = []
    for group, answer in zip(question.groups, raw_answers):
        if isinstance(answer, list):
            text = "".join(str(item) for item in answer)
        else:
            text = str(answer)
        letters = re.findall(r"[A-Za-z]", text.upper())
        # 兼容 "1" / "2" 这种数字答案
        if not letters:
            numbers = re.findall(r"\d+", text)
            letters = [
                _option_letter(int(number) - 1)
                for number in numbers
                if 1 <= int(number) <= len(group.options)
            ]
        indices: list[int] = []
        for letter in letters:
            index = ord(letter) - ord("A")
            if 0 <= index < len(group.options) and index not in indices:
                indices.append(index)
        if not indices:
            raise LLMError(f"第 {question.groups.index(group)+1} 组答案无法映射：{answer!r}")
        if group.kind == "radio":
            indices = indices[:1]
        selected.append(indices)
    return selected


def apply_choice_answer(
    page: Page, question: ChoiceQuestion, selected: list[list[int]]
) -> int:
    """用原生 click 勾选；返回实际处于 checked 状态的选项数。"""
    payload = []
    for group, indices in zip(question.groups, selected):
        payload.append(
            {
                "name": group.name,
                "values": [group.options[i].value for i in indices],
            }
        )
    checked = page.evaluate(
        r"""
        (groups) => {
            let count = 0;
            for (const group of groups) {
                const inputs = Array.from(
                    document.querySelectorAll("input[type=radio], input[type=checkbox]")
                ).filter((el) => (el.name || "__single__") === group.name);
                for (const input of inputs) {
                    if (!group.values.includes(input.value)) continue;
                    if (input.checked) { count += 1; continue; }
                    input.click();
                    if (!input.checked) {
                        const label = input.labels && input.labels[0];
                        if (label) label.click();
                    }
                    if (input.checked) count += 1;
                }
            }
            return count;
        }
        """,
        payload,
    )
    return int(checked or 0)


# ---------------------------------------------------------------------------
# 填空题 / 程序片段题
# ---------------------------------------------------------------------------
_FILL_JS = r"""
(selector) => {
    const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
    let form = selector ? document.querySelector(selector) : null;
    if (!form) {
        const forms = Array.from(document.forms).map((f) => ({
            form: f,
            blanks: f.querySelectorAll("input.cloze, input[type=text], textarea").length,
        })).filter((item) => item.blanks > 0).sort((a, b) => b.blanks - a.blanks);
        if (forms.length) form = forms[0].form;
    }
    if (!form) return null;
    const blanks = Array.from(
        form.querySelectorAll("input.cloze, input[type=text], textarea")
    );
    const clone = form.cloneNode(true);
    const cloneBlanks = Array.from(
        clone.querySelectorAll("input.cloze, input[type=text], textarea")
    );
    cloneBlanks.forEach((el, index) => {
        el.replaceWith(document.createTextNode(" [[BLANK" + (index + 1) + "]] "));
    });
    return {
        formId: form.id || "",
        formName: form.name || "",
        action: form.getAttribute("action") || "",
        target: form.getAttribute("target") || "",
        context: (clone.textContent || "").slice(0, 20000),
        names: blanks.map((el) => el.name || ""),
        values: blanks.map((el) => el.value || ""),
    };
}
"""


def extract_blank_question(
    page: Page, form_selector: str | None = None
) -> BlankQuestion:
    data = page.evaluate(_FILL_JS, form_selector)
    if not data:
        raise ExtractionError("没有找到包含填空 controls 的表单。")
    names = data.get("names") or []
    if not names:
        raise ExtractionError("表单里没有可填写的 input/textarea。")
    form_id = data.get("formId") or ""
    actual_selector = f"#{form_id}" if form_id else ""
    if not actual_selector and data.get("formName"):
        actual_selector = f"form[name='{data['formName']}']"
    return BlankQuestion(
        form_id=form_id,
        form_selector=actual_selector,
        context=data.get("context", ""),
        blank_names=names,
    )


def _build_blank_prompt(question: BlankQuestion) -> str:
    return "\n".join(
        [
            "请完成下面的 C++ 填空/程序片段题。",
            "题目与代码上下文如下（每个空用 [[BLANKn]] 标出）：",
            question.context,
            "",
            "要求：",
            f"1. 一共 {question.blank_count} 个空，必须给出 {question.blank_count} 个答案；",
            "2. 只输出 JSON，格式：{\"answers\": [\"答案1\", \"答案2\"]}；",
            "3. 答案只填空白处本身，不要带 [[BLANKn]] 标记，不要写解释；",
            "4. 保留 C++ 语法所需的空格、分号、类型名；不要用换行。",
        ]
    )


def ask_blank_answers(solver: LLMSolver, question: BlankQuestion) -> list[str]:
    content, _, _ = solver.complete(
        "你是严谨的 C++ 填空/程序片段题答题器，只输出 JSON，不输出解释。",
        _build_blank_prompt(question),
        temperature=0.0,
        max_tokens=1024,
    )
    data = parse_json_payload(content)
    answers = data.get("answers")
    if not isinstance(answers, list) or len(answers) != question.blank_count:
        raise LLMError(
            f"填空答案数量不符：需要 {question.blank_count} 个，"
            f"模型返回：{answers!r}"
        )
    cleaned = [str(item).strip() for item in answers]
    if any(not item for item in cleaned):
        raise LLMError("模型返回了空答案。")
    return cleaned


def fill_blank_values(page: Page, question: BlankQuestion, answers: list[str]) -> int:
    """直接写 value，不触发 input/change，避免填空题逐空自动提交。"""
    return int(
        page.evaluate(
            r"""
            ([selector, values]) => {
                const form = document.querySelector(selector);
                if (!form) return -1;
                const blanks = Array.from(
                    form.querySelectorAll("input.cloze, input[type=text], textarea")
                );
                if (blanks.length !== values.length) return -2;
                blanks.forEach((el, index) => {
                    el.value = values[index];
                });
                return blanks.length;
            }
            """,
            [question.form_selector, answers],
        )
    )


def submit_inline_form(page: Page, form_id: str) -> bool:
    """填空题表单：关掉 doAutoSubmit，只 POST 一次。"""
    return bool(
        page.evaluate(
            r"""
            (formId) => {
                const form = document.getElementById(formId);
                if (!form) return false;
                const auto = form.querySelector("input[name=doAutoSubmit]");
                if (auto) auto.value = "false";
                form.submit();
                return true;
            }
            """,
            form_id,
        )
    )
