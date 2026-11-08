"""集中管理所有 CSS / Playwright 选择器。

为什么单独放一个文件？
- JSP 老系统的 DOM 很容易变，选择器散落在各模块里会非常难维护；
- 你 F12 确认后，只改这一个文件，再跑 `python main.py --probe` 验证即可。

标记说明：
  ✅ 已在真实页面验证（2026-11，登录页 / 课程页 / 练习七题目页）
  # TODO: 需要用户F12确认 —— 未验证，先别依赖它做自动化
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 登录页（✅ 已真实验证）
# 登录后跳转：https://cg.hnu.edu.cn/courselist.jsp?urid=15263
# ---------------------------------------------------------------------------
LOGIN = {
    "form": "form[name='loginForm']",
    "username": "#username",           # <input name="stid">
    "password": "#password",           # <input name="pwd">
    "captcha_input": "#captchaCode",   # 验证码输入框（始终存在，需要人工输入）
    "captcha_image": "img[src*='cgjiaoyan']",  # 验证码图片 /cgjiaoyan
    "submit": "#cgstuloginbtn",        # 登录按钮（onsubmit 里做 AES 加密）
}

# 判断"已经登录"的辅助标记。主要判断还是"登录表单是否可见 + URL"。
LOGGED_IN_MARKERS = [
    "text=退出",
    "text=注销",
    "text=退出登录",
]

# ---------------------------------------------------------------------------
# 导航（✅ 已真实验证：courselist → main.jsp → assignment/index.jsp → programList.jsp）
# ---------------------------------------------------------------------------
NAV = {
    # 登录后是"选择课程"弹层，点课程名进入 main.jsp
    "course_name": "程序设计2026",

    # 课程首页的作业卡片：<div class="main-zy">…<p class="main-title">练习七 …</p>
    #                              <a href="assignment/index.jsp?assignID=1648">进入作业</a>
    "exercise_card": "div.main-zy",
    "exercise_title": "p.main-title",
    "exercise_enter": "a[href*='assignment/index.jsp']",

    # 作业页的编程题表格：<a href="/assignment/programList.jsp?proNum=2&assignID=1648">
    "question_link_by_index": "a[href*='programList.jsp?proNum={index}']",
    "question_link_by_name": "a[href*='programList.jsp']:has-text('{name}')",
}

# 进入题目页后，出现这些元素之一就认为页面加载完成（✅）
QUESTION_READY_SELECTORS = [
    "#cgSubmitBtn",
    "#CGFILE",
    "input[type='file']",
]

# ---------------------------------------------------------------------------
# 作业页题目扫描（✅ 已真实验证）
# 结构：<div class="add-style-title">编程题</div>
#       <table>  <tbody> <tr><th>1.</th><td>...<a href="programList.jsp?...">
# ---------------------------------------------------------------------------
SCAN = {
    "section_title": ".add-style-title",
    "table": "table",
    "inline_form": "form[id^='answerForm']",
    "row_number": "th",
    # 扫描时排除的"不是题目入口"的链接
    "exclude_href_parts": [
        "downloadFile",
        "judgeDetailsRedirect",
        "javascript:",
    ],
}

# ---------------------------------------------------------------------------
# 选择题 / 填空题（程序片段编程题也复用 FILL）
# 说明：练习七没有选择题，选择题相关代码按通用 DOM 编写；
#       第一次遇到选择题时建议先跑 --probe 确认 label 关联方式。
# ---------------------------------------------------------------------------
CHOICE = {
    "inputs": "input[type='radio'], input[type='checkbox']",
    "question_container": ".cgProblemContentClass",
}

FILL = {
    "text_inputs": "input[type='text'], textarea",
    "inline_class": "cloze",          # 填空题内联输入框的 class
    "form": "form",
}

# ---------------------------------------------------------------------------
# 题目正文提取（✅ 已真实验证）
# ---------------------------------------------------------------------------
QUESTION = {
    # 按顺序尝试，取"非空且文本最长"的候选
    "content_selectors": [
        ".cgProblemContentClass",   # ✅ 练习七题目正文容器
        "#questionContent",
        ".question-content",
        ".problem-content",
        "div[id*='question']",
        "div[class*='question']",
    ],
    "title_selectors": [
        ".breadcrumb-item.active",  # ✅ 例如 "2. 小数化分数"
        "h1",
        "h2",
        ".question-title",
        "#questionTitle",
    ],
    # 最后兜底：整页文本（会把菜单也带进来，仅用于先跑通流程）
    "fallback_body": "body",
}

# ---------------------------------------------------------------------------
# 提交（✅ 文件输入 / 按钮已验证；结果文案在 iframe 里，需按实际调整）
# ---------------------------------------------------------------------------
SUBMIT = {
    # ✅ <input type="file" name="FILE1" id="CGFILE">
    "file_input": "#CGFILE",
    # ✅ <button id="cgSubmitBtn" type="submit" name="cgSubmitBtn">提 交</button>
    "button": "#cgSubmitBtn",
    # ✅ 表单 target 是 iframe：<iframe id="showmessageFrame" name="showmessage">
    #    提交后结果在 showProcessMsg.jsp → longtimerun.jsp 里刷新
    #    编程题：name=showmessage；程序片段题：name=showmessageFRAME；
    #    填空题：name=frame_problemhandler（可能为空）
    "result_frame_names": [
        "showmessage",
        "showmessageFRAME",
        "frame_problemhandler",
    ],
    "result_frame_id": "#showmessageFrame",

    # 结果页通常显示"得分：7.00 / 成功编译,但有警告信息 / 编译错误 / 测试数据…"
    # TODO: 需要用户F12确认：如果站点改文案，按实际增删
    "success_markers": [
        "提交成功",
        "提交完成",
        "答案已提交",
        "完全正确",
        "答案正确",
        "回答正确",
        "保存成功",
        "Accepted",
    ],
    "failure_markers": [
        "提交失败",
        "编译错误",
        "Compile Error",
        "输出错误",
        "运行错误",
        "格式错误",
        "回答错误",
        "答案错误",
        "请选择文件",
        "请输入要提交的文件",
        "文件格式不对",
        "源文件后缀",
    ],
}
