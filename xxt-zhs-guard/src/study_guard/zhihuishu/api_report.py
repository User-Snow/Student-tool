# -*- coding: utf-8 -*-
"""
智慧树学习进度上报（协议层 / 实验性）
------------------------------------------------------------------
智慧树前端播放器按固定间隔向 base/videoLog 打点，字段由页面内 JS 组装，
其中 lessonId / videoId / chapterId 与左侧目录一一对应，learnTime 是累计秒数。

用法：先 F12 抓一条真实 POST，把 form 字段原样抄下来，再按 learnTime 递增复放。
字段错、时间戳跳变、缺少 uuid 都会返回 code != 0 或不计学时，所以默认只做参考。
"""

from __future__ import annotations

import random
import string
import time

LOG_URL = "https://studyvideoh5.zhihuishu.com/base/videoLog"
TIME_URL = "https://studyvideoh5.zhihuishu.com/base/getVideoLearnTime"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Referer": "https://studyvideoh5.zhihuishu.com/",
    "Origin": "https://studyvideoh5.zhihuishu.com",
    "Accept": "application/json, text/plain, */*",
}


def uuid_like(n: int = 32) -> str:
    return "".join(random.choices("0123456789abcdef", k=n))


def report(session, cookies, course_id, recruit_id, lesson_id, video_id,
           chapter_id, total_seconds, step: int = 30, rate: float = 2.0):
    """
    session : requests.Session()
    cookies : 浏览器 Cookie 头原文
    step    : 打点间隔（智慧树一般 15~30s 一次）
    """
    headers = dict(HEADERS)
    headers["Cookie"] = cookies
    learn_time = 0.0
    n = 0
    while learn_time < total_seconds:
        learn_time = min(learn_time + step * rate, total_seconds)
        form = {
            "courseId": course_id,
            "recruitId": recruit_id,
            "lessonId": lesson_id,
            "videoId": video_id,
            "chapterId": chapter_id,
            "learnTime": int(learn_time),
            "studyTotalTime": int(total_seconds),
            "isFullScreen": "true",     # 关键：非全屏常常不计时
            "playType": "0",
            "uuid": uuid_like(),
            "t": str(int(time.time() * 1000)),
        }
        r = session.post(LOG_URL, data=form, headers=headers, timeout=15)
        try:
            body = r.json()
        except Exception:
            body = r.text[:120]
        print(f"[{n:03d}] {learn_time:.0f}/{total_seconds}s -> {r.status_code} {body}")
        n += 1
        time.sleep(step)


if __name__ == "__main__":
    CONF = {
        "cookies": "COOKIE_STRING",
        "course_id": "COURSE_ID",
        "recruit_id": "RECRUIT_ID",
        "lesson_id": "LESSON_ID",
        "video_id": "VIDEO_ID",
        "chapter_id": "CHAPTER_ID",
        "total_seconds": 600,
    }
    import requests
    report(requests.Session(), **CONF)
