"""页面探针：把当前题目页的真实 DOM 结构 dump 出来。

用途：解决 `# TODO: 需要用户F12确认` 的选择器。
用法：
    python main.py --probe
登录并手动进入题目页后按 Enter，本模块会生成：
    workspace/artifacts/<时间戳>_probe.png   整页截图
    workspace/artifacts/<时间戳>_probe.html  页面源码
    workspace/artifacts/<时间戳>_probe.json  input/button/iframe/候选容器清单
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page
from playwright.sync_api import Error as PlaywrightError

from core.browser import BrowserSession

_COLLECT_JS = r"""
() => {
    const textOf = (el) => (el.innerText || el.textContent || "").trim();
    const describe = (el) => {
        let cls = "";
        if (el.className !== undefined && el.className !== null) {
            cls = (typeof el.className === "string")
                ? el.className
                : (el.className.baseVal || "");
        }
        return {
            tag: el.tagName ? el.tagName.toLowerCase() : "",
            id: el.id || "",
            name: el.getAttribute("name") || "",
            type: el.getAttribute("type") || "",
            cls: cls,
            text: textOf(el).replace(/\s+/g, " ").slice(0, 120),
            html: (el.outerHTML || "").slice(0, 400),
        };
    };
    const all = (sel) => Array.from(document.querySelectorAll(sel));
    const candidates = all("div,section,article,td,form")
        .map((el) => {
            const t = textOf(el);
            return { info: describe(el), len: t.length, head: t.replace(/\s+/g, " ").slice(0, 100) };
        })
        .filter((item) => item.len >= 80)
        .sort((a, b) => b.len - a.len)
        .slice(0, 25);
    return {
        url: location.href,
        title: document.title,
        bodyTextLen: textOf(document.body).length,
        inputs: all("input,textarea,select").map(describe),
        buttons: all("button,input[type=submit],a[class*=btn],a[id*='submit'],a[id*='Submit']")
            .map(describe).slice(0, 80),
        fileInputs: all("input[type=file]").map(describe),
        iframes: all("iframe").map((f) => ({ id: f.id, name: f.name, src: f.src })),
        forms: all("form").map(describe),
        candidates: candidates,
    };
}
"""


def collect_snapshot(page: Page) -> dict[str, Any]:
    return page.evaluate(_COLLECT_JS)


def dump_page(session: BrowserSession, logger: logging.Logger) -> Path:
    page = session.require_page()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = session.settings.artifacts_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    png_path = out_dir / f"{stamp}_probe.png"
    html_path = out_dir / f"{stamp}_probe.html"
    json_path = out_dir / f"{stamp}_probe.json"

    try:
        page.screenshot(path=str(png_path), full_page=True)
    except PlaywrightError:
        page.screenshot(path=str(png_path), full_page=False)
    html_path.write_text(page.content(), encoding="utf-8")
    snapshot = collect_snapshot(page)
    json_path.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    logger.info("")
    logger.info("=" * 68)
    logger.info("页面探针结果")
    logger.info("  URL   ：%s", snapshot.get("url"))
    logger.info("  标题  ：%s", snapshot.get("title"))
    logger.info(
        "  iframe：%d 个（AI 助手/结果框/保活帧属正常；只有题面为空时才怀疑题面在 iframe）",
        len(snapshot.get("iframes", [])),
    )
    logger.info("  文件框：%d 个", len(snapshot.get("fileInputs", [])))
    for item in snapshot.get("fileInputs", []):
        logger.info("    - id=%s name=%s", item.get("id"), item.get("name"))
    logger.info("  按钮（含 id 的）：")
    for item in snapshot.get("buttons", []):
        if item.get("id") or "提交" in item.get("text", ""):
            logger.info(
                "    - <%s id=%s class=%s> %s",
                item.get("tag"),
                item.get("id"),
                item.get("cls")[:40],
                item.get("text")[:40],
            )
    logger.info("  候选大文本容器（前 10）：")
    for index, item in enumerate(snapshot.get("candidates", [])[:10], start=1):
        info = item["info"]
        logger.info(
            "    %2d. <%s id=%s class=%s> %d 字 | %s",
            index,
            info.get("tag"),
            info.get("id"),
            info.get("cls")[:40],
            item.get("len", 0),
            item.get("head", "")[:50],
        )
    logger.info("=" * 68)
    logger.info("已保存：")
    logger.info("  截图：%s", png_path)
    logger.info("  HTML：%s", html_path)
    logger.info("  JSON：%s", json_path)
    logger.info("")
    logger.info("下一步：从 HTML/JSON 里找到题目正文容器的 id/class，")
    logger.info("填到 config/selectors.py 的 QUESTION['content_selectors'] 最前面；")
    logger.info("文件输入框/提交按钮的 id 填到 SUBMIT 里。")
    return json_path
