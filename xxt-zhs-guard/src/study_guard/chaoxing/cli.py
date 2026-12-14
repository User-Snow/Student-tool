# -*- coding: utf-8 -*-
"""
超星学习通 后台挂课守护 v3
================================================================================
在 v2（已跑通新版 fanyaVersion=4 页面）基础上补齐：

  [P0] 登录失效检测     任何跳转落到 passport2.chaoxing.com/login 立刻中止并提示
  [P0] 断点续跑          state.json 记录每个任务点，已完成的不再重播
  [P1] 失败重试上限      同一任务点失败 3 次后跳过，记原因
  [P1] 每日时长限额      防止一天刷太久触发异常学习行为判定
  [P1] 弹题题库          quiz_bank.json 匹配题干 -> 点对应选项
  [P2] PDF 翻页          文档类任务点滚到底后按 PageDown，让翻页型 PPT 也计入
  [P2] 优雅退出          Ctrl+C 保存 state 并打印摘要
  [P2] 汇总报告          完成/跳过/失败 + 总时长，写 report.txt
  [P2] --verify / --status  只体检登录态 / 只看历史状态

用法：
  python -m study_guard.chaoxing --login                 首次扫码登录
  python -m study_guard.chaoxing --verify                体检：登录态是否有效
  python -m study_guard.chaoxing --status                看历史进度（读 state.json）
  python -m study_guard.chaoxing --list                  列课程与章节
  python -m study_guard.chaoxing --course 程序设计        只跑名字含关键字的课
  python -m study_guard.chaoxing                         全量续跑
  python -m study_guard.chaoxing --watch 30              每 30 分钟巡检
  python -m study_guard.chaoxing --reset 100000001       清掉某门课的完成记录，重跑
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from playwright.async_api import async_playwright

from ..common import quiz
from ..common.store import Store
from . import homework

ROOT = Path(os.environ.get("STUDY_GUARD_HOME") or Path.cwd()).resolve()

DEFAULT_CFG = {
    "user_data_dir": "./profiles/chaoxing",
    "headless": True,
    "speed": 1.8,
    "mute": True,
    "scroll_doc_seconds": 20,
    "pdf_flip": True,
    "task_timeout_minutes": 90,
    "task_gap": [1.5, 4.0],
    "course_whitelist": [],
    "course_blacklist": [],
    "skip_quiz": True,
    # ---- 章节测验自动答题 ----
    "quiz_enabled": False,      # 总开关，默认关
    "quiz_mode": "matched",     # matched=只填题库命中的 / all=未命中兜底选A
    "quiz_save": True,          # 填完点「暂时保存」
    "quiz_submit": False,       # 是否点「提交」（默认只填不交）
    "daily_minutes": 360,
    "max_retries": 3,
    "max_chapters": 0,
    # 视频 CDN 镜像：超星 cldisk 部分节点会截断响应（ERR_CONTENT_LENGTH_MISMATCH），
    # 把 *.cldisk.com 的请求改到该 host。留空 = 不改写
    "cdn_mirror": "s1.cldisk.com",
    "state_file": "./chaoxing.state.json",
    "log_dir": "./logs",
    "quiz_bank": "./quiz_bank.json",
}

COURSE_LIST_URL = "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction"
CHAPTER_URL = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
               "?courseid={courseid}&clazzid={clazzid}&cpi={cpi}"
               "&fanyaVersion=4&fanya4Chapter=1")
LOGIN_HOSTS = ("passport2.chaoxing.com/login", "passport.chaoxing.com/login",
               "i.chaoxing.com/base?t=")


JS_PROBE_EMPTY = r"""
() => {
  const body = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ');
  const m = body.match(/(教师[^。]{0,24}布置[^。]{0,12}|暂无[^。]{0,12}|还没有[^。]{0,12}章节|无[^。]{0,4}章节内容)/);
  return {
    items: document.querySelectorAll('.chapter_item').length,
    nodes: document.querySelectorAll('*').length,
    hint: m ? m[0].replace(/\s+/g, ' ').trim().slice(0, 40) : '',
    body: body.slice(0, 200)
  };
}
"""


class SessionExpired(Exception):
    """登录态失效，必须人工重新扫码"""


def init_console():
    """Windows 控制台默认 GBK，中文/符号会崩或乱码，统一切 UTF-8"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# --------------------------------------------------------------------------- JS
JS_COURSES = r"""
() => {
  const out = [];
  document.querySelectorAll('a[href*="stucoursemiddle"]').forEach(a => {
    const href = a.href || '';
    const m = href.match(/[?&]courseid=(\d+).*?[?&]clazzid=(\d+)/i);
    if (!m) return;
    const card = a.closest('.course, .course-item, li') || a.parentElement;
    const cardText = card ? (card.innerText || '').replace(/\s+/g, ' ').trim() : '';
    const pm = cardText.match(/任务点进度[:：]?\s*(\d+)\s*\/\s*(\d+)\s*(\d+)%/);
    out.push({
      courseid: m[1], clazzid: m[2],
      cpi: (href.match(/[?&]cpi=(\d+)/i) || [])[1] || '',
      name: (a.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 50),
      cardText: cardText.slice(0, 120),
      progress: pm ? {done: Number(pm[1]), total: Number(pm[2]), pct: Number(pm[3])} : null
    });
  });
  return out;
}
"""

JS_CHAPTERS = r"""
() => {
  const rows = [];
  document.querySelectorAll('.chapter_item').forEach((item, idx) => {
    const box = item.querySelector('input[type="checkbox"]');
    const cid = box ? String(box.value || '').trim() : '';
    const t = s => {
      const e = item.querySelector(s);
      return e ? (e.innerText || '').replace(/\s+/g, ' ').trim() : '';
    };
    const titleEl = item.querySelector('.catalog_title');
    const stEl = item.querySelector('.catalog_state');
    const stateCls = stEl ? String(stEl.className || '') : '';
    const stateTxt = stEl ? (stEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
    rows.push({
      idx, cid,
      title: (t('.newCatalog_name') || t('.catalog_name') || '').slice(0, 60),
      points: t('.catalog_points_yi'),
      jindu: t('.catalog_jindu'),
      isChapter: titleEl ? /chapter_Thats_bnt/.test(String(titleEl.className)) : false,
      done: /icon_yiwanc/.test(stateCls) || /已完成/.test(stateTxt),
      state: stateTxt.slice(0, 20)
    });
  });
  return rows;
}
"""

JS_CLICK_CHAPTER = r"""
(cid) => {
  const box = document.querySelector('input[type="checkbox"][value="' + cid + '"]');
  if (!box) return 'no-checkbox';
  const item = box.closest('.chapter_item');
  if (!item) return 'no-item';
  const t = item.querySelector('.clicktitle');
  (t || item).click();
  return 'ok';
}
"""

JS_TABS = r"""
() => {
  const p = document.querySelector('#prev_tab');
  const un = document.querySelector('.jobUnfinishCount');
  if (!p) return {ready: false, tabs: [], unfinish: ''};
  return {
    ready: true,
    tabs: [...p.querySelectorAll('li')].map((li, i) => ({
      i,
      title: (li.getAttribute('title') || li.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 20),
      cardid: li.getAttribute('cardid') || '',
      cls: String(li.className || '')
    })),
    unfinish: un ? (un.innerText || '').replace(/\s+/g, ' ').trim() : ''
  };
}
"""

JS_CLICK_TAB = r"""
(i) => {
  const lis = document.querySelectorAll('#prev_tab li');
  if (!lis[i]) return 'no-tab';
  lis[i].click();
  return (lis[i].getAttribute('title') || '').slice(0, 20);
}
"""

JS_VSTATE = r"""
() => {
  const v = document.querySelector('video');
  if (!v) return null;
  return {
    c: v.currentTime || 0, d: v.duration || 0, p: v.paused, e: v.ended,
    r: v.readyState, rate: v.playbackRate
  };
}
"""

JS_QUIZ = r"""
() => {
  const box = document.querySelector(
    '.ans-videoquiz, .ans-videoquiz-container, .videoquiz, .qtiPopup, .popup-question');
  if (!box || box.offsetParent === null) return null;
  const stemEl = box.querySelector('.ans-videoquiz-title, .qtiPopup-title, h3, .title, .question');
  const opts = [...box.querySelectorAll(
    '.ans-videoquiz-opt li, .ans-videoquiz-opt label, .qtiPopup li, .option')];
  return {
    stem: stemEl ? (stemEl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 160) : '',
    options: opts.map(o => (o.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80))
  };
}
"""

JS_QUIZ_ANSWER = r"""
(pick) => {
  const box = document.querySelector(
    '.ans-videoquiz, .ans-videoquiz-container, .videoquiz, .qtiPopup, .popup-question');
  if (!box) return 'no-box';
  const opts = [...box.querySelectorAll(
    '.ans-videoquiz-opt li, .ans-videoquiz-opt label, .qtiPopup li, .option')];
  const idxs = Array.isArray(pick) ? pick : [pick];
  idxs.forEach(i => { if (opts[i]) opts[i].click(); });
  const btn = [...box.querySelectorAll('button, a, .btn')]
    .find(b => /提交|确定|继续|下一题/.test((b.innerText || '').trim()));
  if (btn) btn.click();
  return 'answered:' + idxs.join(',');
}
"""

JS_KEEPALIVE = r"""
(cfg) => {
  const RATE = cfg.speed, MUTE = cfg.mute;
  window.__xxtT && clearInterval(window.__xxtT);
  const click = el => { if (el && el.offsetParent !== null) { try { el.click(); } catch (e) {} } };
  window.__xxtT = setInterval(() => {
    const v = document.querySelector('video');
    if (v) {
      try {
        if (MUTE && !v.muted) v.muted = true;
        if (Math.abs(v.playbackRate - RATE) > 0.05) v.playbackRate = RATE;
        if (v.paused && !v.ended && v.readyState >= 2) v.play().catch(() => {});
      } catch (e) {}
    }
    click(document.querySelector('.vjs-big-play-button, .xgplayer-start, .prism-big-play-btn'));
    [...document.querySelectorAll('a, button, .btn')].forEach(el => {
      const t = (el.innerText || '').trim();
      if (t === '继续学习' || t === '我知道了' || t === '继续观看') click(el);
    });
  }, 2000);
  return true;
}
"""

JS_SCROLL = r"""
() => {
  const sels = ['.viewport', '.docContainer', '#viewerContainer', '.innerContainer',
                '.pdfViewer', '.swiper-container', '.ans-attach-doc'];
  sels.forEach(s => document.querySelectorAll(s).forEach(e => { e.scrollTop = e.scrollHeight; }));
  const el = document.scrollingElement || document.body;
  if (el) el.scrollTop = el.scrollHeight;
  window.scrollTo(0, document.body.scrollHeight);
  return true;
}
"""

JS_PDF_PAGES = r"""
() => {
  const n = document.querySelectorAll('.pageNum, .page-num, [class*="pageCount"]').length;
  const box = document.querySelector('.pageNum, .page-num');
  return {has: n > 0, text: box ? (box.innerText || '').trim().slice(0, 20) : ''};
}
"""

# 任务点 DOM 全量 dump，用来定位「已完成」标记，为精确跳过做准备
JS_DUMP_TABS = r"""
() => {
  const p = document.querySelector('#prev_tab');
  if (!p) return null;
  const un = document.querySelector('.jobUnfinishCount');
  return {
    unfinish: un ? (un.innerText || '').replace(/\s+/g, ' ').trim() : '',
    outer: (p.innerHTML || '').replace(/\s+/g, ' ').slice(0, 3000),
    items: [...p.querySelectorAll('li')].map((li, i) => ({
      i, id: li.id,
      title: li.getAttribute('title') || '',
      cardid: li.getAttribute('cardid') || '',
      cls: String(li.className || ''),
      html: (li.outerHTML || '').replace(/\s+/g, ' ').slice(0, 600)
    }))
  };
}
"""


# --------------------------------------------------------------------------- 日志
class Log:
    def __init__(self, log_dir):
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        self.fp = open(d / f"xxt-{datetime.now():%Y%m%d}.log", "a", encoding="utf-8")

    def __call__(self, msg, tag="INFO"):
        line = f"[{datetime.now():%H:%M:%S}][{tag}] {msg}"
        print(line, flush=True)
        self.fp.write(line + "\n")
        self.fp.flush()


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    p = ROOT / "chaoxing.yaml"
    if p.exists():
        cfg.update(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    return cfg


class Guard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.log = Log(cfg["log_dir"])
        self.store = Store(ROOT / cfg["state_file"])
        self.bank = (quiz.load_bank(ROOT / cfg["quiz_bank"])
                     if (cfg.get("quiz_enabled") or not cfg["skip_quiz"]) else [])
        self.stat = {"done": 0, "skip": 0, "fail": 0, "sec": 0.0}
        self.current = ""          # 当前任务描述，异常时写进失败记录
        self.started = time.time()

    # ---------------------------------------------------------------- 启动
    async def launch(self, p):
        args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--autoplay-policy=no-user-gesture-required",
            "--mute-audio",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        ctx = await p.chromium.launch_persistent_context(
            user_data_dir=str((ROOT / self.cfg["user_data_dir"]).resolve()),
            headless=bool(self.cfg["headless"]),
            args=args,
            viewport={"width": 1440, "height": 900},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            ignore_https_errors=True,
        )
        await ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "if(!window.chrome) window.chrome={runtime:{}};"
        )
        mirror = str(self.cfg.get("cdn_mirror") or "").strip()
        if mirror:
            async def _route_cdn(route):
                url = route.request.url
                new = re.sub(r"^(https?://)[^/]*\.cldisk\.com",
                             lambda m: m.group(1) + mirror, url)
                try:
                    if new != url:
                        await route.continue_(url=new)
                    else:
                        await route.continue_()
                except Exception:
                    pass
            await ctx.route(re.compile(r"https?://[^/]*cldisk\.com/.*"), _route_cdn)
            self.log(f"CDN 镜像已启用：*.cldisk.com -> {mirror}")
        return ctx

    async def focus(self, ctx, page):
        try:
            cdp = await ctx.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:
            pass

    # ---------------------------------------------------------------- 登录
    def _on_login_page(self, url):
        return any(h in (url or "") for h in LOGIN_HOSTS) and "base" not in (url or "")[:40]

    async def check_login(self, page):
        """任何页面跳转后调用；落到登录页立即抛 SessionExpired"""
        url = page.url or ""
        if "passport2.chaoxing.com/login" in url or "passport.chaoxing.com/login" in url:
            raise SessionExpired("会话失效，被重定向到登录页")
        try:
            title = await page.title()
        except Exception:
            title = ""
        if title == "用户登录":
            raise SessionExpired("会话失效，页面标题为「用户登录」")

    async def is_logged(self, ctx, page):
        try:
            names = {c["name"] for c in await ctx.cookies()}
            if "_uid" in names and "fid" in names:
                return True
        except Exception:
            pass
        try:
            txt = await page.evaluate(
                "document.body ? document.body.innerText.slice(0,3000) : ''")
            return any(k in txt for k in ("我的课程", "个人空间", "退出登录"))
        except Exception:
            return False

    async def ensure_login(self, ctx, page):
        await page.goto("https://i.chaoxing.com/base", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)
        if await self.is_logged(ctx, page):
            self.log("登录态有效")
            return True
        if self.cfg["headless"]:
            self.log("无登录态 → python -m study_guard.chaoxing --login", "ERR")
            return False
        self.log("请扫码登录（最多 5 分钟）", "WARN")
        for _ in range(150):
            await page.wait_for_timeout(2000)
            if await self.is_logged(ctx, page):
                self.log("登录成功，会话已保存")
                return True
        return False

    async def goto(self, page, url, timeout=60000):
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        await self.check_login(page)

    # ---------------------------------------------------------------- 限额
    def over_limit(self):
        cap = float(self.cfg.get("daily_minutes") or 0)
        if cap <= 0:
            return False
        used = self.store.today_seconds() / 60.0
        if used >= cap:
            self.log(f"今日已学 {used:.0f} 分钟，达到 daily_minutes={cap:.0f}，停止", "DONE")
            return True
        return False

    # ---------------------------------------------------------------- 课程
    async def collect_courses(self, page):
        await self.goto(page, COURSE_LIST_URL)
        await page.wait_for_timeout(5000)
        for _ in range(6):
            await page.mouse.wheel(0, 1200)
            await page.wait_for_timeout(1000)
        raw = await page.evaluate(JS_COURSES) or []
        merged = {}
        for it in raw:
            key = (it["courseid"], it["clazzid"])
            cur = merged.get(key)
            if cur is None:
                merged[key] = dict(it)
            else:
                if not cur["name"] and it["name"]:
                    cur["name"] = it["name"]
                if not cur["cpi"] and it["cpi"]:
                    cur["cpi"] = it["cpi"]
                if not cur.get("progress") and it.get("progress"):
                    cur["progress"] = it["progress"]
        out = list(merged.values())
        for c in out:
            if not c["name"]:
                c["name"] = f"course-{c['courseid']}"
        return out

    @staticmethod
    def course_all_done(course):
        """课程卡片上有 任务点进度: X/Y，X==Y 即整门课完成"""
        p = course.get("progress") or {}
        total = int(p.get("total") or 0)
        return total > 0 and int(p.get("done") or 0) >= total

    def want_course(self, name):
        wl = self.cfg.get("course_whitelist") or []
        bl = self.cfg.get("course_blacklist") or []
        if wl and not any(w in name for w in wl):
            return False
        if bl and any(b in name for b in bl):
            return False
        return True

    # ---------------------------------------------------------------- 章节
    async def open_chapter_page(self, page, course):
        url = CHAPTER_URL.format(courseid=course["courseid"],
                                 clazzid=course["clazzid"],
                                 cpi=course.get("cpi") or "0")
        await self.goto(page, url)
        await page.wait_for_timeout(6000)
        return url

    async def chapter_rows(self, page):
        return await page.evaluate(JS_CHAPTERS) or []

    async def enter_study(self, page, cid):
        r = await page.evaluate(JS_CLICK_CHAPTER, cid)
        if r != "ok":
            return None, r
        for _ in range(40):
            for fr in page.frames:
                if "studentstudy" in (fr.url or ""):
                    try:
                        if await fr.evaluate("() => !!document.querySelector('#prev_tab')"):
                            return fr, "ok"
                    except Exception:
                        continue
            await page.wait_for_timeout(500)
        return None, "frame-timeout"

    # ---------------------------------------------------------------- 视频
    async def find_video_frame(self, page, tries=20):
        for _ in range(tries):
            cands = []
            for fr in page.frames:
                u = fr.url or ""
                if "modules/video" not in u and "ananas" not in u:
                    continue
                try:
                    has = await asyncio.wait_for(
                        fr.evaluate("() => !!document.querySelector('video')"), 5)
                    if has:
                        cands.append(fr)
                except Exception:
                    continue
            if cands:
                return cands[-1]
            await page.wait_for_timeout(1000)
        return None

    async def _eval(self, fr, expr, arg=None, timeout=8):
        """带超时的 frame.evaluate，避免 renderer 卡死时无限挂起"""
        try:
            if arg is None:
                return await asyncio.wait_for(fr.evaluate(expr), timeout)
            return await asyncio.wait_for(fr.evaluate(expr, arg), timeout)
        except Exception:
            return None

    async def handle_quiz(self, fr):
        """返回 True 表示答过题"""
        info = await self._eval(fr, JS_QUIZ)
        if not info:
            return False
        stem, opts = info.get("stem") or "", info.get("options") or []
        pick = quiz.match(self.bank, stem, opts) if self.bank else None
        if pick is None:
            pick = 0 if not opts else 0
            tag = "未命中题库，默认选A"
        else:
            tag = f"题库命中 -> {pick}"
        r = await self._eval(fr, JS_QUIZ_ANSWER, pick)
        if r is None:
            return False
        self.log(f"    弹题「{stem[:24]}」{tag} {r}", "QUIZ")
        return True

    async def play_video(self, page, label):
        fr = await self.find_video_frame(page)
        if not fr:
            return "novideo", 0.0

        async def state():
            return await self._eval(fr, JS_VSTATE)

        for _ in range(25):
            st = await state()
            if st and (st.get("d") or 0) > 0:
                break
            await self._eval(
                fr,
                "() => { const v=document.querySelector('video');"
                "if(v){v.muted=true;v.play&&v.play().catch(()=>{});} }")
            await page.wait_for_timeout(1200)

        st0 = await state() or {}
        d0 = float(st0.get("d") or 0)
        start_c = float(st0.get("c") or 0)
        if d0 > 0 and start_c >= d0 - 2:
            self.log(f"{label}: 已在末尾 ({start_c:.0f}/{d0:.0f}s)，视为已完成")
            return "done", 0.0
        if start_c > 5 and d0 > 0:
            self.log(f"{label}: 平台断点续播，从 {start_c:.0f}s "
                     f"({start_c / d0 * 100:.0f}%) 接着播，前面已计过时")

        speed = float(self.cfg["speed"])
        muted = bool(self.cfg["mute"])

        async def inject(sp):
            await self._eval(fr, JS_KEEPALIVE, {"speed": sp, "mute": muted})

        await inject(speed)
        await page.wait_for_timeout(2500)

        deadline = time.time() + float(self.cfg["task_timeout_minutes"]) * 60
        last_pct, idle = -1, 0
        max_c = start_c
        last_t, last_c = time.time(), start_c
        slow_hits = 0
        block_hits = 0
        no_speed = False
        dead = 0
        paused_hits = 0
        progress_c = start_c
        progress_t = time.time()
        stall_tries = 0

        while time.time() < deadline:
            st = await state()
            if st is None:
                dead += 1
                if dead == 5:
                    self.log(f"{label}: 视频 frame 无响应（连续 {dead} 次），尝试重连", "WARN")
                if dead >= 10:
                    nf = await self.find_video_frame(page, tries=3)
                    if nf:
                        fr = nf
                        await inject(speed)
                        dead = 0
                        self.log(f"{label}: 已重连视频 frame", "INFO")
                        continue
                    self.log(f"{label}: 视频 frame 已丢失，放弃本节", "WARN")
                    return "lost", max(0.0, max_c - start_c)
                await page.wait_for_timeout(2000)
                continue
            dead = 0

            d = float(st.get("d") or 0)
            c = float(st.get("c") or 0)
            max_c = max(max_c, c)

            if d <= 0:
                idle += 1
                if idle >= 8:
                    await self._eval(
                        fr,
                        "() => { const v=document.querySelector('video');"
                        "if(v){v.load&&v.load();v.play&&v.play().catch(()=>{});} }")
                    idle = 0
                await page.wait_for_timeout(2500)
                continue

            await self.handle_quiz(fr)

            if st.get("e") or c >= d - 1.5:
                played = max(0.0, max_c - start_c)
                self.log(f"{label}: 播完 {c:.0f}/{d:.0f}s，本次实际播放 {played:.0f}s")
                return "done", played

            # 倍速被播放器打回 1x → 自适应降回 1x，别跟它对着干
            if not no_speed and speed > 1.01:
                rate_now = float(st.get("rate") or 0)
                if rate_now < 1.05:
                    block_hits += 1
                    if block_hits >= 2:
                        no_speed = True
                        self.log(f"{label}: 播放器把倍速打回 1x —— 该视频限制倍速，"
                                 f"降回 1x 播放", "WARN")
                        speed = 1.0
                        await inject(speed)
                        await self._eval(
                            fr,
                            "() => { const v=document.querySelector('video');"
                            "if(v&&v.paused) v.play().catch(()=>{}); }")
                else:
                    block_hits = 0

            # 被平台暂停时及时续播
            if st.get("p") and not st.get("e"):
                paused_hits += 1
                if paused_hits >= 2:
                    paused_hits = 0
                    await self._eval(
                        fr,
                        "() => { const v=document.querySelector('video');"
                        "if(v&&v.paused) v.play().catch(()=>{}); }")
            else:
                paused_hits = 0

            now = time.time()
            # 长时间无进展（CDN 断流 / 缓冲卡死）→ 重载视频源，2 次后放弃
            if c > progress_c + 0.2:
                progress_c, progress_t = c, now
                stall_tries = 0
            elif now - progress_t >= 45:
                if stall_tries >= 2:
                    self.log(f"{label}: 视频数据 {int(now - progress_t)}s 无进展"
                             f"（readyState={st.get('r')}），放弃本节", "WARN")
                    return "stalled", max(0.0, max_c - start_c)
                stall_tries += 1
                self.log(f"{label}: 视频无进展 {int(now - progress_t)}s，"
                         f"重载视频源（第 {stall_tries} 次）", "WARN")
                await self._eval(
                    fr,
                    "() => { const v=document.querySelector('video');"
                    "if(v){ v.load(); v.play().catch(()=>{}); } }")
                progress_t = now

            dt = now - last_t
            real = (c - last_c) / dt if dt > 0.5 else 0.0
            pct = int(c / d * 100)

            if pct != last_pct:
                last_pct, idle = pct, 0
                extra = f" 实测{real:.1f}x" if dt >= 3 else ""
                buffering = " [缓冲中]" if (dt >= 6 and real < 0.4) else ""
                self.log(f"{label}: {pct}% ({c:.0f}/{d:.0f}s "
                         f"设定{speed}x{extra}){buffering}")
            else:
                idle += 1
                if idle >= 15:
                    await inject(speed)
                    idle = 0

            # 连续低速率 -> 重试播放（倍速被禁的话上面已降回 1x）
            if dt >= 6 and real < 0.3:
                slow_hits += 1
                if slow_hits >= 2:
                    slow_hits = 0
                    await self._eval(
                        fr,
                        "() => { const v=document.querySelector('video');"
                        "if(!v) return -1; v.play&&v.play().catch(()=>{});"
                        "return v.readyState; }")
            else:
                slow_hits = 0

            if dt >= 10:
                last_t, last_c = now, c
            await page.wait_for_timeout(4000)

        self.log(f"{label}: 超时", "WARN")
        return "timeout", max(0.0, max_c - start_c)

    # ---------------------------------------------------------------- 文档
    async def read_doc(self, page, label):
        secs = float(self.cfg["scroll_doc_seconds"])
        self.log(f"{label}: 文档停留 {secs:.0f}s")
        end = time.time() + secs
        flips = 0
        while time.time() < end:
            for fr in page.frames:
                try:
                    await fr.evaluate(JS_SCROLL)
                except Exception:
                    pass
            # 翻页型 PPT：滚到底后按键翻页
            if self.cfg.get("pdf_flip") and flips < 12:
                try:
                    await page.keyboard.press("PageDown")
                    flips += 1
                except Exception:
                    pass
            await page.wait_for_timeout(2500)
        return "done"

    # ---------------------------------------------------------------- 测验
    async def quiz_frame(self, page, tries=20):
        """找含题目容器的 frame（可能是主页面，也可能在 iframe 里）"""
        for _ in range(tries):
            cands = [f for f in page.frames]
            for fr in reversed(cands):
                try:
                    n = await fr.evaluate(
                        "(sel) => document.querySelectorAll(sel).length",
                        homework.SEL_BOX)
                except Exception:
                    continue
                if n:
                    return fr, n
            await page.wait_for_timeout(1500)
        return None, 0

    async def do_quiz(self, page, label):
        fr, n = await self.quiz_frame(page)
        if not fr:
            self.log(f"{label}: 没找到题目容器（先跑 --probe-quiz 看结构）", "WARN")
            return "no-quiz"

        self.log(f"{label}: 测验页 {n} 道题，开始答题", "QUIZ")
        res = await homework.solve(
            fr, self.bank, self.log,
            mode=self.cfg.get("quiz_mode", "matched"),
            default_pick=0,
            save=bool(self.cfg.get("quiz_save", True)),
            submit=bool(self.cfg.get("quiz_submit", False)),
        )
        if res["total"] == 0:
            return "no-quiz"
        if res["matched"] == 0 and res["guessed"] == 0:
            self.log(f"{label}: 全部未命中题库，未作答", "QUIZ")
            return "no-match"
        self.log(f"{label}: 命中 {res['matched']}，兜底 {res['guessed']}，"
                 f"保存={res['saved']}，提交={res['submitted']}", "QUIZ")
        return "done"

    # ---------------------------------------------------------------- 一节
    async def do_section(self, page, course, row):
        courseid, cid = course["courseid"], row["cid"]
        # 课程名去掉括号备注再截断，"示例课程（2026年秋季）" -> "示例课程"
        cname = re.sub(r"[（(].{0,20}?[)）]", "", course["name"]).strip() or course["name"]
        label_base = f"{cname[:10]}/{cid}"

        study, why = await self.enter_study(page, cid)
        if not study:
            self.log(f"{label_base}: 进不去学习页 ({why})", "WARN")
            self.stat["fail"] += 1
            return

        info = await study.evaluate(JS_TABS) or {}
        tabs = info.get("tabs") or []
        if not tabs:
            self.log(f"{label_base}: 无任务点")
            return

        todo = []
        for t in tabs:
            key = Store.key(courseid, cid, t["cardid"] or str(t["i"]))
            title = t["title"] or ""
            is_quiz = bool(re.search(r"测验|作业|考试", title))
            if self.store.is_done(key):
                self.stat["skip"] += 1
                continue
            if self.store.fail_count(key) >= int(self.cfg["max_retries"]):
                self.log(f"{label_base}#{t['i']}{title[:6]}: 失败已达上限，跳过", "WARN")
                self.stat["skip"] += 1
                continue
            if is_quiz and not self.cfg.get("quiz_enabled"):
                self.store.mark_skip(key, row["title"], title, "测验类(未开启答题)")
                self.stat["skip"] += 1
                continue
            if re.search(r"讨论", title):
                self.store.mark_skip(key, row["title"], title, "讨论类")
                self.stat["skip"] += 1
                continue
            todo.append((t, key))

        self.log(f"{label_base} 「{row['title']}」任务点 {len(tabs)} 个，待做 {len(todo)} 个")
        if not todo:
            return

        for t, key in todo:
            if self.over_limit():
                raise SystemExit(0)
            title = t["title"] or ""
            label = f"{label_base}#{t['i']}{title[:6]}"
            self.current = f"{row['title']}/{title}"
            r = await study.evaluate(JS_CLICK_TAB, t["i"])
            if r == "no-tab":
                continue
            await page.wait_for_timeout(3500)

            if "视频" in title:
                res, sec = await self.play_video(page, label)
            elif re.search(r"测验|作业|考试", title):
                res, sec = await self.do_quiz(page, label), 0.0
            else:
                res, sec = await self.read_doc(page, label), 0.0

            if res == "done":
                self.store.mark_done(key, row["title"], title, sec)
                self.store.add_seconds(sec)
                self.store.save()
                self.stat["done"] += 1
                self.stat["sec"] += sec
            elif res != "novideo":
                n = self.store.mark_fail(key, res, row["title"], title)
                self.store.save()
                self.stat["fail"] += 1
                self.log(f"{label}: {res}（第 {n} 次失败）", "WARN")

            a, b = self.cfg["task_gap"]
            await asyncio.sleep(random.uniform(float(a), float(b)))

    # ---------------------------------------------------------------- 一门课
    async def run_course(self, page, course):
        self.log(f"=== 课程 {course['name']} ({course['courseid']}) ===")

        if self.store.is_course_empty(course["courseid"]):
            self.log("该课程无章节内容（上次已确认），跳过；教师布置任务后会自动重试", "SKIP")
            return

        await self.open_chapter_page(page, course)

        probe = await page.evaluate(JS_PROBE_EMPTY) or {}
        rows = await self.chapter_rows(page)
        all_sections = [r for r in rows if r["cid"] and not r["isChapter"]]

        if not rows:
            # 完全没有 .chapter_item：先确认页面是不是正常的（不是登录页/错误页）
            if probe.get("items", 0) == 0:
                hint = probe.get("hint") or ""
                if hint:
                    self.log(f"课程无章节内容：{hint}", "SKIP")
                else:
                    self.log("课程无章节内容（教师尚未布置学习任务）", "SKIP")
                self.store.mark_course_empty(course["courseid"], course["name"])
                self.store.save()
                return
            self.log("章节页无 .chapter_item，页面结构可能变了", "WARN")
            return

        if not all_sections:
            self.log(f"有 {len(rows)} 条目录但解析不出 chapterId"
                     f"（selectors 需更新），样例: {rows[:2]}", "WARN")
            return

        done_rows = [r for r in all_sections if r.get("done")]
        zero_rows = []
        quiz_rows = []
        sections = []
        for r in all_sections:
            if r.get("done"):
                continue
            pts = str(r.get("points") or "").strip()
            if pts == "0":
                zero_rows.append(r)
                continue
            title = r.get("title") or ""
            if re.search(r"讨论", title) or (
                    re.search(r"测验|作业|考试", title) and not self.cfg.get("quiz_enabled")):
                quiz_rows.append(r)
                continue
            sections.append(r)

        self.log(f"章节页：{len(rows)} 条目录，可学习小节 {len(all_sections)} 个，"
                 f"平台已完成 {len(done_rows)} 个，待做 {len(sections)} 个")
        if done_rows:
            self.stat["skip"] += len(done_rows)
            self.log(f"平台已完成 {len(done_rows)} 个，跳过（icon_yiwanc）", "SKIP")
        if zero_rows:
            self.stat["skip"] += len(zero_rows)
            self.log(f"无任务点小节 {len(zero_rows)} 个，跳过", "SKIP")
        if quiz_rows:
            self.stat["skip"] += len(quiz_rows)
            self.log(f"测验/讨论类小节 {len(quiz_rows)} 个，跳过", "SKIP")
        if not sections:
            self.log("本课程已无待做任务点", "DONE")
            return

        limit = int(self.cfg.get("max_chapters") or 0)
        for n, row in enumerate(sections):
            if limit and n >= limit:
                self.log(f"达到 max_chapters={limit}，停止本课程")
                break
            if self.over_limit():
                raise SystemExit(0)
            try:
                await self.do_section(page, course, row)
            except SessionExpired:
                raise
            except SystemExit:
                raise
            except Exception as e:
                self.log(f"小节 {row['cid']} 异常: {type(e).__name__}: {e}", "WARN")
                self.stat["fail"] += 1
            if n < len(sections) - 1:
                try:
                    await self.open_chapter_page(page, course)
                except SessionExpired:
                    raise
                except Exception:
                    pass

    # ---------------------------------------------------------------- 摘要
    def summary(self):
        st = self.store.stats()
        cost = (time.time() - self.started) / 60
        self.log(f"本次：完成 {self.stat['done']}，跳过 {self.stat['skip']}，"
                 f"失败 {self.stat['fail']}；播放 {self.stat['sec'] / 60:.0f} 分钟；"
                 f"耗时 {cost:.0f} 分钟", "DONE")
        self.log(f"累计：完成 {st['done']} 个任务点（{st['total_hour']} 小时），"
                 f"失败 {st['fail']}，跳过 {st['skip']}，今日 {st['today_min']} 分钟", "DONE")
        for line in self.store.report_lines(15):
            self.log(f"  {line}", "DONE")
        try:
            rep = ROOT / "report.txt"
            rep.write_text(
                f"生成时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
                f"本次: 完成 {self.stat['done']} 跳过 {self.stat['skip']} 失败 {self.stat['fail']}\n"
                f"累计: {st}\n",
                encoding="utf-8")
        except Exception:
            pass

    # ---------------------------------------------------------------- 主流程
    async def run(self):
        async with async_playwright() as p:
            ctx = await self.launch(p)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            try:
                if not await self.ensure_login(ctx, page):
                    return
                await self.focus(ctx, page)
                courses = await self.collect_courses(page)
                self.log(f"共 {len(courses)} 门课程")
                for c in courses:
                    if not self.want_course(c["name"]):
                        self.log(f"跳过 {c['name']}")
                        continue
                    if self.course_all_done(c):
                        p = c.get("progress") or {}
                        self.log(f"跳过 {c['name']}：平台任务点进度 "
                                 f"{p.get('done')}/{p.get('total')} 已全部完成", "SKIP")
                        continue
                    await self.run_course(page, c)
            except SessionExpired as e:
                self.log(f"登录失效：{e} → 请重新执行 python -m study_guard.chaoxing --login", "ERR")
            except SystemExit:
                self.log("触发限额/手动停止", "DONE")
            finally:
                self.store.save()
                try:
                    await ctx.close()
                except Exception:
                    pass
                self.summary()


# --------------------------------------------------------------------------- 子命令
async def cmd_verify(cfg):
    async with async_playwright() as p:
        g = Guard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            ok = await g.is_logged(ctx, page)
            print("登录态:", "[OK] 有效" if ok else "[FAIL] 已失效 -> 请跑 --login")
            if ok:
                await g.goto(page, COURSE_LIST_URL)
                courses = await g.collect_courses(page)
                print(f"课程数: {len(courses)}")
                for c in courses:
                    print(f"  {c['name']}  courseid={c['courseid']}")
        except SessionExpired as e:
            print("登录态: [FAIL] 已失效", e)
        finally:
            await ctx.close()


async def cmd_probe_tabs(cfg):
    """dump 某小节的 #prev_tab 结构，用来定位「已完成」标记"""
    import json
    async with async_playwright() as p:
        g = Guard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            if not await g.ensure_login(ctx, page):
                return
            await g.focus(ctx, page)
            target = None
            for c in await g.collect_courses(page):
                if not g.want_course(c["name"]):
                    continue
                await g.open_chapter_page(page, c)
                rows = [r for r in await g.chapter_rows(page)
                        if r["cid"] and not r["isChapter"]]
                if rows:
                    target = (c, rows[0])
                    break
            if not target:
                print("没有可用小节")
                return
            c, row = target
            print(f"课程: {c['name']} ({c['courseid']})")
            print(f"小节: {row['cid']}  {row['title']}")
            study, why = await g.enter_study(page, row["cid"])
            if not study:
                print("进不去学习页:", why)
                return
            dump = await study.evaluate(JS_DUMP_TABS)
            if not dump:
                print("没找到 #prev_tab")
                return
            print("未完成计数:", dump.get("unfinish") or "(空)")
            for it in dump.get("items") or []:
                print(f"\n--- li[{it['i']}] title={it['title']} cardid={it['cardid']} cls={it['cls']}")
                print("   ", it["html"])
            print("\n=== #prev_tab.innerHTML ===")
            print(dump.get("outer"))
        except SessionExpired as e:
            print("登录失效:", e)
        finally:
            await ctx.close()


async def cmd_probe_quiz(cfg):
    """dump 测验页结构：题目容器 / 首题 HTML / class 统计"""
    import json
    async with async_playwright() as p:
        g = Guard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            if not await g.ensure_login(ctx, page):
                return
            await g.focus(ctx, page)
            target = None
            for c in await g.collect_courses(page):
                if not g.want_course(c["name"]):
                    continue
                await g.open_chapter_page(page, c)
                for row in await g.chapter_rows(page):
                    if not row["cid"] or row["isChapter"]:
                        continue
                    study, _ = await g.enter_study(page, row["cid"])
                    if not study:
                        continue
                    tabs = (await study.evaluate(JS_TABS) or {}).get("tabs") or []
                    quiz_tabs = [t for t in tabs if re.search(r"测验|作业|考试", t["title"])]
                    if quiz_tabs:
                        target = (c, row, study, quiz_tabs[0])
                        break
                if target:
                    break
            if not target:
                print("没找到任何测验类任务点")
                return
            c, row, study, tab = target
            print(f"课程: {c['name']} ({c['courseid']})")
            print(f"小节: {row['cid']} {row['title']}")
            print(f"任务点: {tab['title']} (cardid={tab['cardid']})")
            await study.evaluate(JS_CLICK_TAB, tab["i"])
            await page.wait_for_timeout(8000)

            best = None
            for fr in page.frames:
                d = await homework.dump(fr)
                if d.get("boxCount"):
                    best = (fr, d)
                    break
            if not best:
                print("\n所有 frame 都没抓到题目容器，下面是各 frame 的 class 统计：")
                for i, fr in enumerate(page.frames):
                    d = await homework.dump(fr)
                    if d.get("error"):
                        continue
                    print(f"\n--- frame[{i}] {d.get('url', '')[:100]}")
                    print("    cls:", [x[0] for x in (d.get("cls") or [])][:25])
                return

            fr, d = best
            print(f"\n命中 frame: {d.get('url', '')[:120]}")
            print(f"题目容器数: {d.get('boxCount')}")
            print("class 统计:", [x[0] for x in (d.get("cls") or [])][:25])
            print("\n=== 首题 HTML ===")
            print(d.get("firstHtml"))
            print("\n=== 页面文本前 400 字 ===")
            print(d.get("text"))
        except SessionExpired as e:
            print("登录失效:", e)
        finally:
            await ctx.close()


async def cmd_list(cfg):
    async with async_playwright() as p:
        g = Guard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            if not await g.ensure_login(ctx, page):
                return
            for c in await g.collect_courses(page):
                prog = c.get("progress") or {}
                prog_s = (f" 进度 {prog.get('done')}/{prog.get('total')}"
                          f" ({prog.get('pct')}%)" if prog else "")
                print(f"\n课程: {c['name']} | courseid={c['courseid']} "
                      f"clazzid={c['clazzid']} cpi={c['cpi']}{prog_s}")
                await g.open_chapter_page(page, c)
                probe = await page.evaluate(JS_PROBE_EMPTY) or {}
                rows = await g.chapter_rows(page)
                sections = [r for r in rows if r["cid"] and not r["isChapter"]]
                if not rows:
                    print(f"   (无章节内容：{probe.get('hint') or '教师尚未布置学习任务'})")
                elif not sections:
                    print(f"   (有 {len(rows)} 条目录但解析不出 chapterId，选择器需更新)")
                else:
                    for r in sections:
                        flag = "[已完成]" if r.get("done") else "        "
                        print(f"   {flag} {r['cid']}  {r['title']}  任务点={r['points']}")
        except SessionExpired as e:
            print("登录失效:", e)
        finally:
            await ctx.close()


def cmd_status(cfg):
    st = Store(ROOT / cfg["state_file"])
    s = st.stats()
    print("state.json:", (ROOT / cfg["state_file"]).resolve())
    print(f"完成 {s['done']} | 失败 {s['fail']} | 跳过 {s['skip']} | "
          f"累计 {s['total_hour']} 小时 | 今日 {s['today_min']} 分钟")
    lines = st.report_lines(30)
    if lines:
        print("\n失败清单：")
        for x in lines:
            print("  " + x)


def cmd_reset(cfg, courseid):
    st = Store(ROOT / cfg["state_file"])
    keys = [k for k in list(st.data["tasks"]) if k.startswith(str(courseid) + ":")]
    for k in keys:
        st.data["tasks"].pop(k, None)
        st.data["fails"].pop(k, None)
    st.clear_course_empty(courseid)
    st.save()
    print(f"已清除 {len(keys)} 条记录（courseid={courseid}），空课标记一并重置")


async def amain():
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true", help="有头登录")
    ap.add_argument("--headed", action="store_true", help="有头运行")
    ap.add_argument("--verify", action="store_true", help="只体检登录态")
    ap.add_argument("--list", action="store_true", help="只列课程与章节")
    ap.add_argument("--probe-tabs", action="store_true", help="dump 任务点 DOM（定位已完成标记）")
    ap.add_argument("--probe-quiz", action="store_true", help="dump 测验页结构（校准答题选择器）")
    ap.add_argument("--status", action="store_true", help="查看历史进度")
    ap.add_argument("--reset", default="", help="清除某课程完成记录，如 --reset 100000001")
    ap.add_argument("--watch", type=int, default=0, help="每 N 分钟巡检")
    ap.add_argument("--max-chapters", type=int, default=0)
    ap.add_argument("--course", default="")
    ap.add_argument("--speed", type=float, default=0)
    args = ap.parse_args()

    cfg = load_cfg()
    if args.login or args.headed:
        cfg["headless"] = False
    if args.max_chapters:
        cfg["max_chapters"] = args.max_chapters
    if args.course:
        cfg["course_whitelist"] = [args.course]
    if args.speed:
        cfg["speed"] = args.speed

    if args.status:
        cmd_status(cfg)
        return
    if args.reset:
        cmd_reset(cfg, args.reset)
        return
    if args.verify:
        await cmd_verify(cfg)
        return
    if args.list:
        await cmd_list(cfg)
        return
    if args.probe_tabs:
        await cmd_probe_tabs(cfg)
        return
    if args.probe_quiz:
        await cmd_probe_quiz(cfg)
        return

    if args.watch <= 0:
        await Guard(cfg).run()
        return
    while True:
        try:
            await Guard(cfg).run()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as e:
            print(f"[巡检异常] {type(e).__name__}: {e}", flush=True)
        print(f"[{datetime.now():%H:%M:%S}] 休眠 {args.watch} 分钟后继续", flush=True)
        await asyncio.sleep(args.watch * 60)


def main():
    init_console()
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        print("\n已中断，state.json 已保存")


if __name__ == "__main__":
    main()
