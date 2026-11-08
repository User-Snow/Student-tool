"""扫描作业页，拿到"所有题目"的清单。

真实作业页结构（练习七）：
  填空题（1 题，题目直接内联在作业页，form id=answerForm23081）
  编程题（12 题，链接 programList.jsp?proNum=N&assignID=1648）
  程序片段编程题（2 题，链接 programFillGapList.jsp?proNum=N&assignID=1648）

扫描器不只看 <a>：填空题没有链接，而是 form + 13 个 input.cloze，
所以 ProblemLink 既支持 url，也支持 form_id（inline_fill）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from playwright.sync_api import Page

from config.selectors import SCAN


@dataclass(frozen=True)
class ProblemLink:
    order: int                 # 全局序号，从 1 开始
    number: str                # 页面上的 "1."
    title: str
    kind: str                  # program / program_fill_gap / inline_fill / fill / choice / unknown
    url: str                   # 题目页绝对 URL；inline_fill 时是作业页 URL
    section: str               # 填空题 / 编程题 / 程序片段编程题 …
    max_score: float | None
    score: float | None
    submitted: bool
    full_score: bool
    form_id: str | None = None
    blank_count: int = 0
    problem_id: str | None = None
    raw_text: str = ""
    source_href: str = ""      # 原始 href，便于排查 URL 解析问题

    @property
    def display_name(self) -> str:
        return f"{self.section} #{self.number} {self.title}".replace("  ", " ").strip()

    @property
    def score_text(self) -> str:
        if self.score is None:
            return "-"
        if self.max_score is None:
            return f"{self.score:g}"
        return f"{self.score:g}/{self.max_score:g}"


_SCAN_JS = r"""
() => {
    const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
    const sections = [];
    for (const titleEl of Array.from(document.querySelectorAll(".add-style-title"))) {
        let table = titleEl.nextElementSibling;
        while (table && table.tagName !== "TABLE") table = table.nextElementSibling;
        if (!table) continue;
        const body = table.tBodies[0];
        if (!body) continue;
        const rows = [];
        for (const tr of Array.from(body.rows)) {
            const th = tr.querySelector(":scope > th");
            const tds = Array.from(tr.querySelectorAll(":scope > td"));
            const links = Array.from(tr.querySelectorAll("a[href]")).map((a) => ({
                text: clean(a.innerText),
                href: a.getAttribute("href") || "",
            }));
            const forms = Array.from(tr.querySelectorAll("form")).map((f) => ({
                id: f.id || "",
                name: f.name || "",
                action: f.getAttribute("action") || "",
                target: f.getAttribute("target") || "",
                blanks: Array.from(f.querySelectorAll("input.cloze, textarea")).map((el) => ({
                    name: el.name || "",
                    tag: el.tagName.toLowerCase(),
                    value: el.value || "",
                })),
            }));
            rows.push({
                number: th ? clean(th.innerText) : "",
                cells: tds.map((td) => clean(td.innerText).slice(0, 1500)),
                links,
                forms,
            });
        }
        sections.push({ title: clean(titleEl.innerText), rows });
    }
    return { url: location.href, sections };
}
"""


# ---------------------------------------------------------------------------
# 纯函数（可单测）
# ---------------------------------------------------------------------------
def parse_score(text: str) -> float | None:
    match = re.search(r"得分\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)", text or "")
    return float(match.group(1)) if match else None


def parse_max_score(cells: list[str]) -> float | None:
    # 编程题/程序片段题的第 2 列通常是满分，例如 "7.00"、"5.00"
    for cell in cells[1:3]:
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*", cell or "")
        if match:
            return float(match.group(1))
    return None


def infer_kind(section: str, href: str, has_form: bool) -> str:
    section = section or ""
    href = href or ""
    if "programFillGap" in href:
        return "program_fill_gap"
    if "programList" in href:
        return "program"
    if "选择" in section or "判断" in section or "choice" in href.lower():
        return "choice"
    if "填空" in section:
        # 有链接 = 独立的填空题页面；没有链接 = 作业页里的内联填空表单
        if href:
            return "fill"
        return "inline_fill" if has_form else "fill"
    if "程序片段" in section:
        return "program_fill_gap"
    if "program" in href.lower():
        return "program"
    return "unknown"


def _pick_link(links: list[dict]) -> dict | None:
    """从一行里挑"题目入口"链接，排除下载/详细/锚点。"""
    best: dict | None = None
    best_score = -1
    for link in links:
        href = (link.get("href") or "").strip()
        if not href or href.startswith("#"):
            continue
        if any(part in href for part in SCAN["exclude_href_parts"]):
            continue
        score = 0
        if "programFillGap" in href:
            score = 100
        elif "programList" in href:
            score = 90
        elif "choice" in href.lower() or "select" in href.lower():
            score = 80
        elif any(key in href.lower() for key in ("question", "problem", "blank", "fill")):
            score = 70
        elif ".jsp" in href.lower():
            score = 10
        if score > best_score:
            best = link
            best_score = score
    return best


# ---------------------------------------------------------------------------
# 扫描
# ---------------------------------------------------------------------------
def get_all_problem_links(page: Page) -> list[ProblemLink]:
    """扫描当前作业页，按页面顺序返回所有题目。"""
    data = page.evaluate(_SCAN_JS)
    base_url = page.url
    problems: list[ProblemLink] = []
    seen: set[tuple[str, str]] = set()
    order = 0

    for section in data.get("sections", []):
        section_title = section.get("title", "")
        for row in section.get("rows", []):
            number = row.get("number", "").strip()
            cells: list[str] = row.get("cells", [])
            row_text = " ".join(cells)
            links: list[dict] = row.get("links", [])
            forms: list[dict] = row.get("forms", [])
            primary = _pick_link(links)

            # 优先选择"空格最多"的表单（填空题 / 程序片段题）
            form = None
            if forms:
                form = max(forms, key=lambda f: len(f.get("blanks", [])))

            if primary is None and (form is None or not form.get("blanks")):
                continue

            href = (primary or {}).get("href", "")
            url = urljoin(base_url, href) if href else base_url
            form_id = form.get("id") if form else None
            blank_count = len(form.get("blanks", [])) if form else 0
            kind = infer_kind(section_title, href, bool(form_id))

            title = (primary or {}).get("text", "").strip()
            if not title:
                # 表单内联题：用 "填空题1" 这种可读名字
                title = f"{section_title}{number.rstrip('.').strip()}".strip()
            title = re.sub(r"^\d+\.\s*", "", title).strip() or "未命名题目"

            problem_id = None
            for link in links:
                match = re.search(r"problemID=(\d+)", link.get("href", ""))
                if match:
                    problem_id = match.group(1)
                    break

            max_score = parse_max_score(cells)
            score = parse_score(row_text)
            submitted = ("已提交" in row_text) or ("最后一次提交时间" in row_text)
            full_score = (
                score is not None
                and max_score is not None
                and score >= max_score - 0.001
            )

            key = (url, form_id or "")
            if key in seen:
                continue
            seen.add(key)
            order += 1
            problems.append(
                ProblemLink(
                    order=order,
                    number=number,
                    title=title,
                    kind=kind,
                    url=url,
                    section=section_title,
                    max_score=max_score,
                    score=score,
                    submitted=submitted,
                    full_score=full_score,
                    form_id=form_id,
                    blank_count=blank_count,
                    problem_id=problem_id,
                    raw_text=row_text[:800],
                    source_href=href,
                )
            )
    return problems


_EXERCISE_NAME_JS = r"""
() => {
    const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
    const selectors = [
        ".breadcrumb-item.active",
        ".breadcrumb li:last-child",
        "h1", "h2", "h3", "h4",
        ".main-title",
        ".assignment-title",
        "#assignmentTitle",
        ".page-title",
        ".card-title",
    ];
    const seen = new Set();
    for (const selector of selectors) {
        for (const el of Array.from(document.querySelectorAll(selector))) {
            const text = clean(el.innerText);
            if (!text || text.length > 100 || seen.has(text)) continue;
            seen.add(text);
            if (/练习|作业|实验|第\s*[0-9一二三四五六七八九十]+\s*周/.test(text)) {
                return text;
            }
        }
    }
    const body = clean(document.body.innerText).slice(0, 12000);
    const match = body.match(/练习\s*[一二三四五六七八九十百零两0-9]{1,6}[^\n，。；]{0,30}/);
    return match ? clean(match[0]) : "";
}
"""


def get_exercise_name(page: Page, fallback: str = "") -> str:
    """从作业页提取"练习七 指针与字符串"这类名称；失败用 fallback。"""
    try:
        name = page.evaluate(_EXERCISE_NAME_JS)
    except Exception:  # noqa: BLE001 - 页面结构差异不能阻断归档
        name = ""
    name = (name or "").strip()
    return name or fallback


# ---------------------------------------------------------------------------
# 打印
# ---------------------------------------------------------------------------
def print_problem_list(
    problems: list[ProblemLink], logger: logging.Logger | None = None
) -> None:
    logger = logger or logging.getLogger("cg.scan")
    logger.info("")
    logger.info("=" * 92)
    logger.info("扫描到 %d 道题", len(problems))
    logger.info("%-3s %-6s %-18s %-24s %-9s %-8s %s",
                "#", "题型", "位置", "标题", "得分", "状态", "处理")
    logger.info("-" * 92)
    for problem in problems:
        kind_label = {
            "program": "编程题",
            "program_fill_gap": "程序片段",
            "inline_fill": "填空题",
            "fill": "填空题",
            "choice": "选择题",
            "unknown": "未知",
        }.get(problem.kind, problem.kind)
        status = "已提交" if problem.submitted else "未提交"
        if problem.full_score:
            action = "跳过(满分)"
        elif problem.submitted:
            action = "跳过(已提交)" if problem.score is None else "可重做"
        else:
            action = "待处理"
        title = problem.title
        if len(title) > 22:
            title = title[:21] + "…"
        logger.info(
            "%-3d %-6s %-18s %-24s %-9s %-8s %s",
            problem.order,
            kind_label,
            f"{problem.section}#{problem.number}".strip(),
            title,
            problem.score_text,
            status,
            action,
        )
        logger.debug(
            "[scan] href=%s -> url=%s",
            problem.source_href or "(inline)",
            problem.url,
        )
    logger.info("=" * 92)
