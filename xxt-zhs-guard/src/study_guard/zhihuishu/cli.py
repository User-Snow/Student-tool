# -*- coding: utf-8 -*-
"""
智慧树 后台挂课守护 v2
================================================================================
v1 的问题（本轮修掉）：
  1. 登录页域名写错：实际是 login.zhihuishu.com，v1 写 passport.zhihuishu.com
  2. 没有登录失效检测 —— 会话掉了会拿空目录继续跑，报"左侧目录没扫到条目"
  3. 没有断点续跑 —— 每次都从第一条未完成开始，中途崩了重头
  4. 没有每日限额、没有失败上限、没有汇总

v2 = 与超星 v3 对齐的能力集：
  [P0] 登录失效检测（login.zhihuishu.com / 标题「登录中心」）
  [P0] 断点续跑（state.json，按 lesson 记录）
  [P1] 失败重试上限、每日时长限额
  [P1] 优雅退出、汇总报告
  [P2] --verify / --status / --list / --reset
  [P2] UTF-8 控制台

用法：
  python -m study_guard.zhihuishu --login              首次扫码/账密登录
  python -m study_guard.zhihuishu --verify             体检登录态
  python -m study_guard.zhihuishu --status             看历史进度
  python -m study_guard.zhihuishu --list               列课程 + 左侧目录条目（含属性，便于校准选择器）
  python -m study_guard.zhihuishu --course 心理健康      只跑名字含关键字的课
  python -m study_guard.zhihuishu --max-items 2        每门课只跑 2 集（试水）
  python -m study_guard.zhihuishu                      全量续跑
  python -m study_guard.zhihuishu --watch 30           每 30 分钟巡检
  python -m study_guard.zhihuishu --reset 1234567      清掉某门课记录
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from playwright.async_api import async_playwright

from ..common import quiz
from ..common.store import Store

ROOT = Path(os.environ.get("STUDY_GUARD_HOME") or Path.cwd()).resolve()

DEFAULT_CFG = {
    "user_data_dir": "./profiles/zhihuishu",
    "headless": True,
    "rate": 2.0,
    "mute": True,
    "fullscreen": True,
    "focus_emulation": True,
    "video_timeout_minutes": 120,
    "course_timeout_hours": 10,
    "task_gap": [1.5, 4.0],
    "skip_quiz": True,
    "daily_minutes": 360,
    "max_retries": 3,
    "max_items": 0,
    "quiz_bank": "./quiz_bank.json",
    "state_file": "./zhihuishu.state.json",
    "log_dir": "./logs",
    "courses": [],
}

LOGIN_URL = "https://login.zhihuishu.com/"
ENTRY_URLS = [
    "https://onlineweb.zhihuishu.com/onlinestuh5",
    "https://studyservice.zhihuishu.com/learning/index",
]
STUDY_URL = "https://studyvideoh5.zhihuishu.com/stuStudy?courseId={cid}&recruitId={rid}"

LOGIN_HOSTS = ("login.zhihuishu.com", "passport.zhihuishu.com/login",
               "passport.zhihuishu.com/")


class SessionExpired(Exception):
    """登录态失效，必须人工登录"""


def init_console():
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
JS_LINKS = r"""
() => {
  const out = [];
  document.querySelectorAll('a').forEach(a => {
    const h = a.href || '';
    const m = h.match(/stuStudy\?courseId=(\d+)&recruitId=(\d+)/i);
    if (!m) return;
    out.push({courseId: m[1], recruitId: m[2],
              name: (a.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 50)});
  });
  return out;
}
"""

# 左侧目录条目：key 优先用 DOM 属性，兜底用标题
JS_ITEMS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const rows = [];
  const states = [...document.querySelectorAll('[class*="state"], [class*="State"], .finish')];
  states.forEach((st, i) => {
    const li = st.closest('li') || st.closest('[class*="item"]') || st.parentElement;
    if (!li) return;
    const txt = norm(li.innerText);
    if (!txt || txt.length > 90) return;
    if (rows.some(r => r.node === li)) return;
    const attrs = {};
    for (const a of li.attributes || []) {
      if (a.name.startsWith('data-') || a.name === 'id') attrs[a.name] = String(a.value).slice(0, 40);
    }
    const vid = attrs['data-video-id'] || attrs['data-videoid'] || attrs['data-lessonid']
             || attrs['data-id'] || li.id || '';
    rows.push({
      node: li,
      key: vid || norm(txt).slice(0, 50),
      title: norm(st.closest('[class*="title"]') ? st.closest('[class*="title"]').innerText : txt).slice(0, 60),
      state: norm(st.innerText).slice(0, 20),
      done: /已完成|已学完|学完|100%/.test(norm(st.innerText)) || /已完成/.test(txt),
      attrs
    });
  });
  rows.forEach((r, i) => { r.node.dataset.zhsIdx = String(i); });
  return rows.map((r, i) => ({
    i, key: r.key, title: r.title, state: r.state, done: r.done, attrs: r.attrs
  }));
}
"""

JS_VIDEO = r"""
() => {
  const v = document.querySelector('video');
  if (!v) return {hasVideo: false};
  const t = document.querySelector('.videoTitle, .lesson-title, .currentTitle, .catalogue_title');
  return {
    hasVideo: true,
    src: (v.currentSrc || v.src || '').slice(-50),
    c: v.currentTime || 0, d: v.duration || 0,
    p: v.paused, e: v.ended, r: v.readyState, rate: v.playbackRate,
    title: t ? (t.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 40) : ''
  };
}
"""

JS_QUIZ = r"""
() => {
  const box = document.querySelector('.playTopic, .topic-item, .dialog-body, .examLayer');
  if (!box || box.offsetParent === null) return null;
  const stemEl = box.querySelector('.topic-title, .title, h3, .stem');
  const opts = [...box.querySelectorAll('.option, li.option, .answer-item, .topic-option')];
  return {
    stem: stemEl ? (stemEl.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 160) : '',
    options: opts.map(o => (o.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80))
  };
}
"""

JS_QUIZ_ANSWER = r"""
(pick) => {
  const box = document.querySelector('.playTopic, .topic-item, .dialog-body, .examLayer');
  if (!box) return 'no-box';
  const opts = [...box.querySelectorAll('.option, li.option, .answer-item, .topic-option')];
  const idxs = Array.isArray(pick) ? pick : [pick];
  idxs.forEach(i => { if (opts[i]) opts[i].click(); });
  const btn = [...box.querySelectorAll('button, .btn, a')]
    .find(b => /提交|确定|下一题|继续/.test((b.innerText || '').trim()));
  if (btn) btn.click();
  return 'answered:' + idxs.join(',');
}
"""

JS_KEEPALIVE = r"""
(cfg) => {
  const RATE = cfg.rate, MUTE = cfg.mute;
  window.__zhsT && clearInterval(window.__zhsT);
  const click = el => { if (el && el.offsetParent !== null) { try { el.click(); } catch (e) {} } };
  window.__zhsT = setInterval(() => {
    const v = document.querySelector('video');
    if (v) {
      try {
        if (MUTE && !v.muted) v.muted = true;
        if (Math.abs(v.playbackRate - RATE) > 0.05) v.playbackRate = RATE;
        if (v.paused && !v.ended && v.readyState >= 2) v.play().catch(() => {});
      } catch (e) {}
    }
    if (cfg.fullscreen && !document.fullscreenElement) {
      if (!window.__zhsFs || Date.now() - window.__zhsFs > 15000) {
        window.__zhsFs = Date.now();
        click(document.querySelector('.vjs-fullscreen-control, .fullscreen-btn, [class*="fullScreen"]'));
        const vv = document.querySelector('video');
        if (vv && vv.requestFullscreen) vv.requestFullscreen().catch(() => {});
      }
    }
  }, 2000);
  return true;
}
"""


class Log:
    def __init__(self, log_dir):
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        self.fp = open(d / f"zhs-{datetime.now():%Y%m%d}.log", "a", encoding="utf-8")

    def __call__(self, msg, tag="INFO"):
        line = f"[{datetime.now():%H:%M:%S}][{tag}] {msg}"
        print(line, flush=True)
        self.fp.write(line + "\n")
        self.fp.flush()


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    p = ROOT / "zhihuishu.yaml"
    if p.exists():
        cfg.update(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    return cfg


class ZhsGuard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.log = Log(cfg["log_dir"])
        self.store = Store(ROOT / cfg["state_file"])
        self.bank = quiz.load_bank(ROOT / cfg["quiz_bank"]) if not cfg["skip_quiz"] else []
        self.stat = {"done": 0, "skip": 0, "fail": 0, "sec": 0.0}
        self.started = time.time()

    # ---------------------------------------------------------------- 启动
    async def launch(self, p):
        args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-features=CalculateNativeWinOcclusion",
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
            "Object.defineProperty(document,'hidden',{get:()=>false,configurable:true});"
            "Object.defineProperty(document,'visibilityState',{get:()=>'visible',configurable:true});"
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            "if(document.hasFocus) document.hasFocus=()=>true;"
            "['visibilitychange','webkitvisibilitychange','blur','pagehide','freeze']"
            ".forEach(ev=>{document.addEventListener(ev,e=>e.stopImmediatePropagation(),true);"
            "window.addEventListener(ev,e=>e.stopImmediatePropagation(),true);});"
        )
        return ctx

    async def focus(self, ctx, page):
        if not self.cfg.get("focus_emulation", True):
            return
        try:
            cdp = await ctx.new_cdp_session(page)
            await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:
            pass

    # ---------------------------------------------------------------- 登录
    async def check_login(self, page):
        url = page.url or ""
        if any(h in url for h in LOGIN_HOSTS):
            raise SessionExpired("会话失效，被重定向到登录页")
        try:
            if (await page.title()) in ("登录中心", "智慧树登录"):
                raise SessionExpired("会话失效，页面为登录中心")
        except SessionExpired:
            raise
        except Exception:
            pass

    async def is_logged(self, ctx, page):
        try:
            names = {c["name"] for c in await ctx.cookies()}
            if names & {"CASLOGC", "caslogin", "SESSION"}:
                return True
        except Exception:
            pass
        try:
            txt = await page.evaluate("document.body ? document.body.innerText.slice(0,2000) : ''")
            return any(k in txt for k in ("我的学堂", "共享课", "我的课程", "学习中心"))
        except Exception:
            return False

    async def ensure_login(self, ctx, page):
        await page.goto(ENTRY_URLS[0], wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)
        if await self.is_logged(ctx, page):
            self.log("登录态有效")
            return True
        if self.cfg["headless"]:
            self.log("无登录态 → python -m study_guard.zhihuishu --login", "ERR")
            return False
        await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        self.log("请扫码 / 账密登录智慧树（最多 5 分钟）", "WARN")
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
        if self.cfg.get("courses"):
            return [dict(c) for c in self.cfg["courses"]]
        found = {}
        for url in ENTRY_URLS:
            try:
                await self.goto(page, url)
            except SessionExpired:
                raise
            except Exception as e:
                self.log(f"入口失败 {url}: {e}", "WARN")
                continue
            await page.wait_for_timeout(6000)
            for _ in range(4):
                await page.mouse.wheel(0, 1000)
                await page.wait_for_timeout(1200)
            items = await page.evaluate(JS_LINKS) or []
            for it in items:
                key = (it["courseId"], it["recruitId"])
                cur = found.get(key)
                if cur is None:
                    found[key] = dict(it)
                elif not cur["name"] and it["name"]:
                    cur["name"] = it["name"]
            if found:
                break
        out = list(found.values())
        for c in out:
            if not c.get("name"):
                c["name"] = f"course-{c['courseId']}"
        return out

    def want_course(self, name):
        wl = self.cfg.get("course_whitelist") or []
        bl = self.cfg.get("course_blacklist") or []
        if wl and not any(w in name for w in wl):
            return False
        if bl and any(b in name for b in bl):
            return False
        return True

    # ---------------------------------------------------------------- 学习页
    async def open_study(self, page, course):
        url = STUDY_URL.format(cid=course["courseId"], rid=course["recruitId"])
        for i in range(3):
            try:
                await self.goto(page, url)
                await page.wait_for_timeout(7000)
                await self.focus(page.context, page)
                return True
            except SessionExpired:
                raise
            except Exception as e:
                self.log(f"打开学习页第{i + 1}次失败: {e}", "WARN")
                await page.wait_for_timeout(4000)
        return False

    async def scan_items(self, page):
        try:
            return await page.evaluate(JS_ITEMS) or []
        except Exception:
            return []

    # ---------------------------------------------------------------- 视频
    async def find_video(self, page, tries=30):
        for _ in range(tries):
            st = await page.evaluate(JS_VIDEO)
            if st and st.get("hasVideo") and (st.get("d") or 0) > 0:
                return st
            await page.wait_for_timeout(1000)
        return None

    async def handle_quiz(self, page):
        try:
            info = await page.evaluate(JS_QUIZ)
        except Exception:
            return
        if not info:
            return
        stem, opts = info.get("stem") or "", info.get("options") or []
        pick = quiz.match(self.bank, stem, opts) if self.bank else None
        if pick is None:
            pick, tag = 0, "未命中题库，默认选A"
        else:
            tag = f"题库命中 -> {pick}"
        try:
            r = await page.evaluate(JS_QUIZ_ANSWER, pick)
            self.log(f"    弹题「{stem[:24]}」{tag} {r}", "QUIZ")
        except Exception:
            pass

    async def play_current(self, page, label):
        st = await self.find_video(page)
        if not st:
            return "novideo", 0.0

        if (st.get("d") or 0) > 0 and st["c"] >= st["d"] - 2:
            self.log(f"{label}: 已在末尾，视为完成")
            return "done", float(st["d"])

        await page.evaluate(JS_KEEPALIVE, {"rate": float(self.cfg["rate"]),
                                          "mute": bool(self.cfg["mute"]),
                                          "fullscreen": bool(self.cfg["fullscreen"])})

        deadline = time.time() + float(self.cfg["video_timeout_minutes"]) * 60
        last_src, last_pct, idle, max_c = None, -1, 0, 0.0
        while time.time() < deadline:
            st = await page.evaluate(JS_VIDEO)
            if not st or not st.get("hasVideo"):
                await page.wait_for_timeout(3000)
                st2 = await page.evaluate(JS_VIDEO)
                if st2 and st2.get("hasVideo"):
                    continue
                self.log(f"{label}: 播放器消失，按结束处理")
                return "done", max_c

            src = st.get("src")
            c, d = float(st.get("c") or 0), float(st.get("d") or 0)
            max_c = max(max_c, c)

            if last_src is None:
                last_src = src
            elif src and last_src and src != last_src:
                self.log(f"{label}: 已自动切下一集")
                return "done", max_c

            await self.handle_quiz(page)

            if st.get("e") or (d and c >= d - 1.5):
                self.log(f"{label}: 播完 {c:.0f}/{d:.0f}s「{st.get('title', '')}」")
                return "done", max_c

            pct = int(c / d * 100) if d else 0
            if pct != last_pct:
                last_pct, idle = pct, 0
                self.log(f"{label}: {pct}% ({c:.0f}/{d:.0f}s {st.get('rate')}x)")
            else:
                idle += 1
                if idle >= 15:
                    await page.evaluate(JS_KEEPALIVE, {"rate": float(self.cfg["rate"]),
                                                       "mute": True,
                                                       "fullscreen": bool(self.cfg["fullscreen"])})
                    idle = 0
            await page.wait_for_timeout(4000)

        self.log(f"{label}: 超时", "WARN")
        return "timeout", max_c

    # ---------------------------------------------------------------- 一门课
    async def run_course(self, page, course):
        self.log(f"=== 课程 {course['name']} ({course['courseId']}) ===")
        if not await self.open_study(page, course):
            self.stat["fail"] += 1
            return

        hard_deadline = time.time() + float(self.cfg["course_timeout_hours"]) * 3600
        limit = int(self.cfg.get("max_items") or 0)
        handled = 0

        while time.time() < hard_deadline:
            if self.over_limit():
                raise SystemExit(0)
            rows = await self.scan_items(page)
            if not rows:
                self.log("左侧目录没扫到条目（用 --list 看是否有内容；空课或选择器需更新）", "WARN")
                break

            pending = []
            for r in rows:
                key = Store.key(course["recruitId"], course["courseId"], r["key"])
                if r["done"] or self.store.is_done(key):
                    self.stat["skip"] += 1
                    continue
                if self.store.fail_count(key) >= int(self.cfg["max_retries"]):
                    self.log(f"#{r['i']} {r['title'][:16]}: 失败已达上限，跳过", "WARN")
                    self.stat["skip"] += 1
                    continue
                pending.append((r, key))

            self.log(f"目录 {len(rows)} 条，待做 {len(pending)} 条")
            if not pending:
                self.log("本课程任务点已全部完成")
                break
            if limit and handled >= limit:
                self.log(f"达到 max_items={limit}，停止本课程")
                break

            r, key = pending[0]
            label = f"{course['name'][:10]}#{r['i']}"
            self.log(f"→ 第 {r['i']} 条：{r['title'][:24]}")
            try:
                loc = page.locator(f'[data-zhs-idx="{r["i"]}"]').first
                await loc.scroll_into_view_if_needed(timeout=8000)
                await loc.click(timeout=8000)
            except Exception as e:
                self.log(f"点击失败: {e}", "WARN")
                await page.wait_for_timeout(3000)
                self.stat["fail"] += 1
                handled += 1
                continue

            await page.wait_for_timeout(4000)
            res, sec = await self.play_current(page, label)

            if res == "done":
                self.store.mark_done(key, r["title"], "视频", sec)
                self.store.add_seconds(sec)
                self.store.save()
                self.stat["done"] += 1
                self.stat["sec"] += sec
            elif res != "novideo":
                n = self.store.mark_fail(key, res, r["title"], "视频")
                self.store.save()
                self.stat["fail"] += 1
                self.log(f"{label}: {res}（第 {n} 次失败）", "WARN")

            handled += 1
            a, b = self.cfg["task_gap"]
            await asyncio.sleep(random.uniform(float(a), float(b)))

        await self.open_study(page, course)

    # ---------------------------------------------------------------- 摘要
    def summary(self):
        st = self.store.stats()
        cost = (time.time() - self.started) / 60
        self.log(f"本次：完成 {self.stat['done']}，跳过 {self.stat['skip']}，"
                 f"失败 {self.stat['fail']}；播放 {self.stat['sec'] / 60:.0f} 分钟；"
                 f"耗时 {cost:.0f} 分钟", "DONE")
        self.log(f"累计：完成 {st['done']}（{st['total_hour']} 小时），"
                 f"失败 {st['fail']}，跳过 {st['skip']}，今日 {st['today_min']} 分钟", "DONE")
        for line in self.store.report_lines(15):
            self.log(f"  {line}", "DONE")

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
                    await self.run_course(page, c)
            except SessionExpired as e:
                self.log(f"登录失效：{e} → python -m study_guard.zhihuishu --login", "ERR")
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
        g = ZhsGuard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            await page.goto(ENTRY_URLS[0], wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(4000)
            ok = await g.is_logged(ctx, page)
            print("登录态:", "[OK] 有效" if ok else "[FAIL] 已失效 -> 请跑 --login")
            print("当前页面:", (page.url or "")[:110])
            if ok:
                courses = await g.collect_courses(page)
                print(f"课程数: {len(courses)}")
                for c in courses:
                    print(f"  {c['name']}  courseId={c['courseId']} recruitId={c['recruitId']}")
        except SessionExpired as e:
            print("登录态: [FAIL] 已失效", e)
        finally:
            await ctx.close()


async def cmd_list(cfg):
    async with async_playwright() as p:
        g = ZhsGuard(cfg)
        ctx = await g.launch(p)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        try:
            if not await g.ensure_login(ctx, page):
                return
            for c in await g.collect_courses(page):
                print(f"\n课程: {c['name']} | courseId={c['courseId']} recruitId={c['recruitId']}")
                await g.open_study(page, c)
                rows = await g.scan_items(page)
                if not rows:
                    print("   (未扫到目录条目：可能是空课，或选择器需更新)")
                    continue
                for r in rows:
                    flag = "已完成" if r["done"] else "未完成"
                    print(f"   [{r['i']}] {flag}  key={r['key'][:24]}  {r['title'][:30]}")
                    if r["attrs"]:
                        print(f"        attrs={r['attrs']}")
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
    keys = [k for k in list(st.data["tasks"]) if str(courseid) in k]
    for k in keys:
        st.data["tasks"].pop(k, None)
        st.data["fails"].pop(k, None)
    st.clear_course_empty(courseid)
    st.save()
    print(f"已清除 {len(keys)} 条记录（courseid/recruitId 含 {courseid}）")


async def amain():
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--reset", default="")
    ap.add_argument("--watch", type=int, default=0)
    ap.add_argument("--max-items", type=int, default=0)
    ap.add_argument("--course", default="")
    ap.add_argument("--rate", type=float, default=0)
    args = ap.parse_args()

    cfg = load_cfg()
    if args.login or args.headed:
        cfg["headless"] = False
    if args.max_items:
        cfg["max_items"] = args.max_items
    if args.course:
        cfg["course_whitelist"] = [args.course]
    if args.rate:
        cfg["rate"] = args.rate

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

    if args.watch <= 0:
        await ZhsGuard(cfg).run()
        return
    while True:
        try:
            await ZhsGuard(cfg).run()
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
