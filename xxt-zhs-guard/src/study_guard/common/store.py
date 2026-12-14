# -*- coding: utf-8 -*-
"""
任务点状态持久化（断点续跑 / 失败重试 / 每日时长统计）
------------------------------------------------------------------
state.json 结构：
{
  "version": 3,
  "updated": "2026-12-12T19:10:00",
  "tasks": {
    "100000001:200000001:300000001": {
        "status": "done", "title": "1.2 示例小节", "task": "学习视频",
        "sec": 994.0, "ts": "2026-12-12T19:05:11"
    }
  },
  "fails": {"100000001:200000002:300000002": 2},
  "daily": {"2026-12-12": 1830.5}
}
key = courseid:chapterId:cardid
"""

from __future__ import annotations

import json
import os
import time
from datetime import date, datetime
from pathlib import Path


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.data = {"version": 3, "updated": "", "tasks": {}, "fails": {}, "daily": {},
                     "empty_courses": {}}
        self._load()

    # ------------------------------------------------------------------ 读写
    def _load(self):
        if self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    for k in ("tasks", "fails", "daily", "empty_courses"):
                        if isinstance(d.get(k), dict):
                            self.data[k] = d[k]
            except Exception:
                # 文件损坏就备份后重来，绝不阻断主流程
                try:
                    self.path.replace(self.path.with_suffix(".bak"))
                except Exception:
                    pass
        self.data.setdefault("tasks", {})
        self.data.setdefault("fails", {})
        self.data.setdefault("daily", {})
        self.data.setdefault("empty_courses", {})

    def save(self):
        self.data["updated"] = datetime.now().isoformat(timespec="seconds")
        tmp = self.path.with_suffix(".tmp")
        payload = json.dumps(self.data, ensure_ascii=False, indent=1)
        last_err = None
        for attempt in range(3):
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.path)
                return True
            except Exception as e:
                last_err = e
                time.sleep(0.2)
        # 不再静默：写不进去必须让人知道，否则会以为记录成功
        print(f"[state] 保存失败（{self.path}）: {last_err}", flush=True)
        return False

    # ------------------------------------------------------------------ key
    @staticmethod
    def key(courseid, cid, cardid):
        return f"{courseid}:{cid}:{cardid}"

    # ------------------------------------------------------------------ 空课程
    def is_course_empty(self, courseid):
        return bool(self.data.get("empty_courses", {}).get(str(courseid)))

    def mark_course_empty(self, courseid, name=""):
        self.data.setdefault("empty_courses", {})[str(courseid)] = {
            "name": str(name)[:40],
            "ts": datetime.now().isoformat(timespec="seconds"),
        }

    def clear_course_empty(self, courseid):
        self.data.get("empty_courses", {}).pop(str(courseid), None)

    # ------------------------------------------------------------------ 查询
    def is_done(self, key):
        t = self.data["tasks"].get(key)
        return bool(t and t.get("status") == "done")

    def fail_count(self, key):
        try:
            return int(self.data["fails"].get(key, 0))
        except Exception:
            return 0

    def chapter_progress(self, courseid, cid):
        """某小节下已完成的任务点数 / 总数"""
        prefix = f"{courseid}:{cid}:"
        done = sum(1 for k, v in self.data["tasks"].items()
                   if k.startswith(prefix) and v.get("status") == "done")
        total = sum(1 for k in self.data["tasks"] if k.startswith(prefix))
        return done, total

    # ------------------------------------------------------------------ 写入
    def mark_done(self, key, title="", task="", sec=0.0):
        self.data["tasks"][key] = {
            "status": "done",
            "title": title[:60],
            "task": task[:20],
            "sec": round(float(sec or 0), 1),
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        self.data["fails"].pop(key, None)

    def mark_fail(self, key, reason="", title="", task=""):
        n = self.fail_count(key) + 1
        self.data["fails"][key] = n
        t = self.data["tasks"].setdefault(key, {})
        if t.get("status") != "done":
            t["status"] = "fail"
            t["reason"] = str(reason)[:120]
            t["title"] = title[:60]
            t["task"] = task[:20]
            t["ts"] = datetime.now().isoformat(timespec="seconds")
        return n

    def mark_skip(self, key, title="", task="", reason="skip"):
        self.data["tasks"].setdefault(key, {
            "status": "skip",
            "title": title[:60],
            "task": task[:20],
            "reason": str(reason)[:60],
            "ts": datetime.now().isoformat(timespec="seconds"),
        })

    # ------------------------------------------------------------------ 每日时长
    def add_seconds(self, sec):
        if not sec or sec <= 0:
            return
        d = date.today().isoformat()
        self.data["daily"][d] = round(float(self.data["daily"].get(d, 0.0)) + float(sec), 1)

    def today_seconds(self):
        return float(self.data["daily"].get(date.today().isoformat(), 0.0))

    # ------------------------------------------------------------------ 统计
    def stats(self):
        tasks = self.data["tasks"].values()
        done = sum(1 for t in tasks if t.get("status") == "done")
        fail = sum(1 for t in tasks if t.get("status") == "fail")
        skip = sum(1 for t in tasks if t.get("status") == "skip")
        sec = sum(float(t.get("sec") or 0) for t in tasks if t.get("status") == "done")
        return {
            "done": done,
            "fail": fail,
            "skip": skip,
            "total_sec": round(sec, 1),
            "total_hour": round(sec / 3600, 2),
            "today_min": round(self.today_seconds() / 60, 1),
        }

    def report_lines(self, limit=20):
        """给收尾摘要用"""
        fails = [(k, self.fail_count(k), v.get("title", ""), v.get("reason", ""))
                 for k, v in self.data["tasks"].items() if v.get("status") == "fail"]
        fails.sort(key=lambda x: -x[1])
        out = []
        for k, n, title, reason in fails[:limit]:
            out.append(f"{title or k} 失败x{n} ({reason})")
        return out
