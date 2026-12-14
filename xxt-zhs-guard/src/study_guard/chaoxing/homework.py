# -*- coding: utf-8 -*-
"""
章节测验 / 作业 自动答题
================================================================================
超星测验页有两代结构，这里两套都覆盖：

  老版 doHomeWorkNew：
    div.TiMu                       每题容器
      div.Zy_TItle                 题干区（内含 [单选题] 标记）
      ul.Zy_ulTop > li             选项（input radio/checkbox）

  新版 mooc-ans（Vue）：
    .questionLi / .question-item / [class*="questionItem"]
      .stem / .question-title
      .option-item / [class*="option"] > li

工作流程：
  1. 抓题目（容器→题干→选项）
  2. 题库匹配（quiz.match，支持单选/多选/判断/填空）
  3. 只有 mode="all" 才在未命中时兜底选 A
  4. save=true 点「暂时保存」，submit=true 才点「提交」
     —— 默认只填不交，留给你自己检查

安全默认值：enabled=false。开了也只填不交。
"""

from __future__ import annotations

import re

# 题目容器（按优先级，命中即用）
SEL_BOX = ('.TiMu, .questionLi, .question-item, [class*="questionItem"], '
           '.subject-item, .exam-question, [class*="question-box"]')

# 选项容器
SEL_OPT = ('.Zy_ulTop > li, .option-item, .answerList > li, [class*="optionList"] > li, '
           '[class*="option-list"] > li, .option')

JS_EXTRACT = r"""
(BOX, OPT) => {
  const boxes = [...document.querySelectorAll(BOX)];
  const pick = (root, sels) => {
    for (const s of sels) {
      const e = root.querySelector(s);
      if (e) return e;
    }
    return null;
  };
  return boxes.map((box, i) => {
    const tEl = pick(box, ['.Zy_TItle', '.newZy_TItle', '.stem', '.question-title',
                           '.subject-title', '[class*="stem"]', '[class*="title"]']);
    const stem = tEl ? (tEl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 240) : '';
    const opts = [...box.querySelectorAll(OPT)];
    const hasFill = !!box.querySelector('input[type="text"], textarea');
    return {
      i,
      stem,
      head: (box.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 40),
      hasFill,
      options: opts.map(li => {
        const inp = li.querySelector('input');
        return {
          text: (li.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 140),
          type: inp ? String(inp.type || '') : '',
          name: inp ? String(inp.name || '') : '',
          value: inp ? String(inp.value || '') : ''
        };
      })
    };
  });
}
"""

JS_ANSWER = r"""
(BOX, OPT, payload) => {
  const boxes = [...document.querySelectorAll(BOX)];
  const box = boxes[payload.i];
  if (!box) return 'no-box';
  const opts = [...box.querySelectorAll(OPT)];
  const clicked = [];
  (payload.picks || []).forEach(k => {
    const li = opts[k];
    if (!li) return;
    const inp = li.querySelector('input');
    try {
      (inp || li).click();
      clicked.push(k);
    } catch (e) {}
  });
  if (payload.fill) {
    const inp = box.querySelector('input[type="text"], textarea');
    if (inp) {
      inp.value = payload.fill;
      inp.dispatchEvent(new Event('input', { bubbles: true }));
      inp.dispatchEvent(new Event('change', { bubbles: true }));
      inp.dispatchEvent(new Event('blur', { bubbles: true }));
    }
  }
  return clicked.length ? 'ok:' + clicked.join(',') : 'clicked-none';
}
"""

JS_SAVE = r"""
() => {
  const cands = [...document.querySelectorAll('a, button, input[type="button"], .btn, span')];
  const hit = cands.find(x => {
    const t = (x.innerText || x.value || '').trim();
    return /暂时保存|暂存|保存/.test(t) && t.length <= 8 && x.offsetParent !== null;
  });
  if (!hit) return 'no-save-btn';
  hit.click();
  return 'saved:' + (hit.innerText || hit.value || '').trim();
}
"""

JS_SUBMIT = r"""
() => {
  const cands = [...document.querySelectorAll('a, button, input[type="button"], .btn')];
  const hit = cands.find(x => {
    const t = (x.innerText || x.value || '').trim();
    return /^提交$|提交作业|交卷|确认提交/.test(t) && x.offsetParent !== null;
  });
  if (!hit) return 'no-submit-btn';
  hit.click();
  return 'submitted:' + (hit.innerText || hit.value || '').trim();
}
"""

JS_DUMP = r"""
(BOX) => {
  const boxes = [...document.querySelectorAll(BOX)];
  const m = {};
  document.querySelectorAll('*').forEach(e => {
    String(e.className || '').split(/\s+/).forEach(c => { if (c) m[c] = (m[c] || 0) + 1; });
  });
  return {
    url: location.href.slice(0, 180),
    title: document.title,
    boxCount: boxes.length,
    firstHtml: boxes[0] ? (boxes[0].outerHTML || '').replace(/\s+/g, ' ').slice(0, 1200) : '',
    cls: Object.entries(m).sort((a, b) => b[1] - a[1]).slice(0, 35),
    text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 400)
  };
}
"""


def _qtype(head, stem):
    s = f"{head} {stem}"
    for k, v in (("多选", "multi"), ("判断", "judge"), ("填空", "fill"),
                 ("简答", "text"), ("论述", "text"), ("单选", "single")):
        if k in s:
            return v
    return "single"


async def dump(src):
    """诊断：返回题目数量、首题 HTML、class 统计"""
    try:
        return await src.evaluate(JS_DUMP, SEL_BOX) or {}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


async def solve(src, bank, log, mode="matched", default_pick=0,
                save=True, submit=False):
    """
    src : Page 或 Frame（测验所在的那一层）
    返回 {"total": n, "matched": x, "guessed": y, "saved": bool, "submitted": bool}
    """
    res = {"total": 0, "matched": 0, "guessed": 0, "saved": False, "submitted": False}
    try:
        questions = await src.evaluate(JS_EXTRACT, [SEL_BOX, SEL_OPT]) or []
    except Exception as e:
        log(f"  抓题失败: {type(e).__name__}: {e}", "QUIZ")
        return res

    if not questions:
        log("  没抓到题目（--probe-quiz 看真实结构）", "QUIZ")
        return res

    res["total"] = len(questions)
    log(f"  抓到 {len(questions)} 道题，题库 {len(bank)} 条", "QUIZ")

    for q in questions:
        qt = _qtype(q.get("head", ""), q.get("stem", ""))
        opt_texts = [o.get("text", "") for o in q.get("options") or []]
        pick = None
        if bank:
            pick = quiz_match(bank, q.get("stem", ""), opt_texts, qt)

        if pick is None:
            if mode != "all":
                log(f"  Q{q['i'] + 1} 未命中题库，跳过：{(q.get('stem') or '')[:30]}", "QUIZ")
                continue
            pick = default_pick
            res["guessed"] += 1
        else:
            res["matched"] += 1

        picks = pick if isinstance(pick, list) else [pick]
        payload = {"i": q["i"], "picks": picks}
        if qt == "fill" and isinstance(pick, str):
            payload["picks"] = []
            payload["fill"] = pick
        try:
            r = await src.evaluate(JS_ANSWER, [SEL_BOX, SEL_OPT, payload])
            log(f"  Q{q['i'] + 1} [{qt}] -> {picks} {r}", "QUIZ")
        except Exception as e:
            log(f"  Q{q['i'] + 1} 填写失败: {e}", "QUIZ")

    if save:
        try:
            r = await src.evaluate(JS_SAVE)
            res["saved"] = r.startswith("saved")
            log(f"  保存: {r}", "QUIZ")
        except Exception:
            pass

    if submit:
        try:
            r = await src.evaluate(JS_SUBMIT)
            res["submitted"] = r.startswith("submitted")
            log(f"  提交: {r}", "QUIZ")
        except Exception:
            pass

    return res


def quiz_match(bank, stem, options, qtype):
    """在 quiz.match 基础上补判断题/填空题处理"""
    from ..common import quiz as _q

    s = _q._norm(stem)
    hit = None
    for item in bank:
        q = item["q"]
        if not q:
            continue
        if q in s or (len(s) >= 6 and s[:24] in q) or \
           (len(q) >= 6 and len(s) >= 6 and q[:12] == s[:12]):
            hit = item
            break
    if not hit:
        return None
    ans = (hit.get("a") or "").strip()
    if not ans:
        return None

    if qtype == "judge":
        na = _q._norm(ans).upper()
        yes = {"正确", "对", "是", "T", "TRUE", "√", "A"}
        no = {"错误", "错", "否", "F", "FALSE", "×", "B"}
        target = None
        if na in yes or na.startswith("对"):
            target = "正确"
        elif na in no or na.startswith("错"):
            target = "错误"
        if target:
            for i, o in enumerate(options):
                if target in o or (target == "正确" and "√" in o) or \
                   (target == "错误" and ("×" in o or "✗" in o)):
                    return i
            return 0 if target == "正确" else 1

    if qtype == "fill":
        return ans

    return _q.match(bank, stem, options)
