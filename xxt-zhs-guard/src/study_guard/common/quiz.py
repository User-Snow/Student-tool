# -*- coding: utf-8 -*-
"""
弹题题库匹配
------------------------------------------------------------------
quiz_bank.json 格式：
[
  {"q": "题干关键词或完整题干", "a": "A"},
  {"q": "又一道题", "a": "B"},
  {"q": "多选题示例", "a": "ABD"},
  {"q": "文本答案示例", "a": "顺序结构"}
]

匹配策略（从严到宽，命中即止）：
  1. 题库题干完全包含在页面题干里
  2. 页面题干前 24 字包含题库题干
  3. 两边各取前 12 字相同（题干短的情况）
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_LETTERS = "ABCDEFGH"


def _norm(s):
    if not s:
        return ""
    s = str(s)
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"^[0-9]+[\.、)]\s*", "", s)
    return s.strip()


def load_bank(path):
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out = []
    for it in data:
        if isinstance(it, dict) and it.get("q"):
            out.append({"q": _norm(it["q"]), "a": str(it.get("a") or "").strip()})
    return out


def match(bank, stem, options):
    """
    返回要点的选项索引（int）或索引列表（多选），无法判断返回 None
    """
    s = _norm(stem)
    if not s or not bank:
        return None

    hit = None
    for item in bank:
        q = item["q"]
        if not q:
            continue
        if q and q in s:
            hit = item
            break
        if len(s) >= 6 and s[:24] and s[:24] in q:
            hit = item
            break
        if len(q) >= 6 and len(s) >= 6 and q[:12] == s[:12]:
            hit = item
            break
    if not hit:
        return None

    ans = hit["a"].strip()
    if not ans:
        return None

    # 纯字母答案（支持 "A" / "AB" / "A,B" / "A、B"）
    letters = ans.upper().replace("，", ",").replace("、", ",").replace(" ", "").replace(",", "")
    if re.fullmatch(r"[A-H]{1,8}", letters):
        idxs = [_LETTERS.index(ch) for ch in letters if ch in _LETTERS]
        idxs = sorted(set(i for i in idxs if i < len(options)))
        if not idxs:
            return None
        return idxs[0] if len(idxs) == 1 else idxs

    # 文本答案：和选项文本比对
    na = _norm(ans)
    for i, opt in enumerate(options):
        no = _norm(opt)
        if no and (na in no or no in na):
            return i
    return None
