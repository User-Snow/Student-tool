# -*- coding: utf-8 -*-
"""
协议层进度上报（实验性 / 可选项）
------------------------------------------------------------------
用途：不走浏览器，直接用 HTTP 复放 /multimedia/log 上报心跳。
风险与前提：超星的参数（enc / sn / token / mtEnc）都带时效与签名，
必须先自己用浏览器 F12 抓一条真实的 /multimedia/log 请求，把参数原样抄进
下面的模板，再按需改 playingTime / videoTime 递增。改错一个字段就会 403
或不计时长，只适合做「高频、低资源占用的持续上报」补充手段。

enc 算法（超星前端 enc.js）：AES-CBC / PKCS7，key = iv = 'u2oh6Vu^HWe4_AES'，
明文是 JSON 形式的参数串，加密后 Base64。抓包比对一次即可确认是否 hex 变体。
"""

from __future__ import annotations

import base64
import json
import random
import string
import time

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

KEY = b"u2oh6Vu^HWe4_AES"

LOG_URL = "https://mooc1.chaoxing.com/multimedia/log/a/{clazzid}/{userid}"


def enc(text: str, hex_out: bool = False) -> str:
    cipher = AES.new(KEY, AES.MODE_CBC, KEY)
    raw = cipher.encrypt(pad(text.encode("utf-8"), 16))
    return raw.hex() if hex_out else base64.b64encode(raw).decode()


def sn(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def build_params(clazzid, userid, jobid, objectid, courseid, token,
                 duration, playing_time, dtype="video", extra=None) -> dict:
    """按真实抓包的字段表产出参数；缺的字段补占位，抓包后对齐。"""
    p = {
        "clazzId": clazzid,
        "userid": userid,
        "jobid": jobid,
        "objectId": objectid,
        "courseId": courseid,
        "token": token,
        "clipId": "0",
        "duration": int(duration),
        "playingTime": int(playing_time),
        "videoTime": int(playing_time),
        "videoHeadTime": int(playing_time),
        "isdrag": "0",          # 0=正常播放 3=拖动（拖动通常不计时长）
        "view": "0",
        "dtype": dtype,
        "sn": sn(),
        "t": str(int(time.time() * 1000)),
        "enc": enc(json.dumps({
            "clazzId": clazzid, "userid": userid, "jobid": jobid,
            "objectId": objectid, "playingTime": int(playing_time),
            "duration": int(duration), "userid2": userid,
        }, separators=(",", ":"))),
    }
    if extra:
        p.update(extra)
    return p


def report(session, cookies: str, clazzid, userid, jobid, objectid, courseid,
           token, duration, step: int = 60, speed: float = 1.0, max_steps: int = 10000):
    """
    session : requests.Session()
    cookies : 直接粘贴浏览器 Cookie 头
    step    : 每次上报间隔秒数（平台一般 60~120s 一次心跳）
    """
    headers = {
        "Cookie": cookies,
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
        "Referer": f"https://mooc1.chaoxing.com/ananas/modules/video/index.html",
        "X-Requested-With": "XMLHttpRequest",
    }
    url = LOG_URL.format(clazzid=clazzid, userid=userid)
    played = 0.0
    for i in range(max_steps):
        played = min(played + step * speed, duration)
        params = build_params(clazzid, userid, jobid, objectid, courseid, token,
                              duration, played)
        r = session.get(url, params=params, headers=headers, timeout=15)
        print(f"[{i:03d}] {played:.0f}/{duration:.0f}s -> {r.status_code} {r.text[:100]}")
        if played >= duration:
            break
        time.sleep(step)


if __name__ == "__main__":
    # 填一条 F12 里抓到的真实请求参数即可试跑
    CONF = {
        "cookies": "COOKIE_STRING",
        "clazzid": "CLAZZID",
        "userid": "USERID",
        "jobid": "JOBID",
        "objectid": "OBJECTID",
        "courseid": "COURSEID",
        "token": "TOKEN",
        "duration": 0,
    }
    import requests
    report(requests.Session(), **CONF)
