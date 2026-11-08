# HNU CG 作业自动化助手

一个基于 **Python + Playwright + DeepSeek** 的课程作业自动化工具，用于湖南大学 CG（CourseGrading）JSP 老系统。

工具把“扫描作业页 → 按题型分流 → 生成/填写答案 → 提交 → 读取评测分数 → 未满分自动重写”串成一条流水线，适合需要批量处理编程题、选择题、填空题的场景。

> 本项目按“手动登录 + 自动接管”设计：验证码由本人输入，进入练习列表后按一次 Enter，之后由程序完成剩余操作。
>
> 仅用于自己的账号和课程允许的范围；提交结果与代码正确性仍需自行判断。

---

## 1. 主要特点

### 全自动接管

```text
运行脚本 → 浏览器打开 → 本人登录/输入验证码
→ 手动进入任意练习的题目列表页
→ 回终端按 Enter
→ 自动扫描、逐题进入详情页、生成答案、提交、返回列表
```

进入流程后默认不再询问确认；想先演练可加 `--dry-run`。

### 整页题目扫描

自动识别作业页的题目表格，支持：

- 编程题（`programList.jsp`）
- 程序片段编程题（`programFillGapList.jsp`）
- 内联填空题（`answerForm...`）
- 选择题（radio/checkbox，按通用 DOM 实现）

扫描结果包含题目名称、满分、当前得分、是否已提交、详情页 URL，并默认跳过满分题。

### 题型分流

| 题型 | 处理方式 |
|---|---|
| 编程题 | DeepSeek 生成 C++17 代码 → 自动切换 `c++` 语言 → 上传 `.cpp` → 提交 |
| 选择题 | 抽取选项 → 模型返回选项字母 → 原生点击勾选 → 提交 |
| 填空题 / 程序片段 | 把空位替换成 `[[BLANKn]]` → 模型返回答案数组 → 一次写入并提交 |

### 未满分自动重写

提交后从评测 iframe 解析“得分：X”，并与扫描到的满分比较：

- 满分：本题结束；
- 未满分：把“题目 + 上一版代码 + 得分 + 评测反馈 + 详细失败用例的实际/期望输出”发回模型，生成修改版并重新提交；
- 默认最多修改 **5 次**（`CG_MAX_REVISIONS`），仍未满分则标记失败并继续下一题。

### 提交前本地编译检查

如果本机有 `g++`，提交前会执行：

```text
g++ -std=c++17 -O2 -fsyntax-only answer.cpp
```

编译错误直接回传模型修改，避免把语法错误提交到 OJ。  
若本机 MinGW 版本过旧、标准库自身无法编译 `<filesystem>`，只警告，不阻断提交。

### 代码归档

每次运行自动创建独立目录：

```text
workspace/submissions/20261108_153000_练习八_结构体/
├─ 01_评委打分.cpp
├─ 01_评委打分_rev1.cpp
├─ ...
├─ 02_招聘.cpp
└─ batch_report.json
```

- 目录名：`时间戳_练习名`；
- 文件名：`[题号]_[题目名].cpp`，修改版追加 `_rev1` ~ `_rev5`；
- 使用原子写入（临时文件 + 替换），中断不会留下半截文件；
- 不同运行、不同版本不会互相覆盖。

### 稳定性设计

- 单题异常只记录并跳过，不中断整个批次；
- 登录态失效时停止批次；
- 正式提交时每题之间随机等待 5~10 秒；
- 失败/未确认会写入 `batch_report.json`，方便复盘。

---

## 2. 目录结构

```text
hnu-cg-autosolver/
├─ main.py                    # 命令行入口
├─ config/
│  ├─ settings.py             # .env 配置读取
│  └─ selectors.py            # 页面选择器
├─ core/
│  ├─ browser.py              # Playwright 浏览器生命周期
│  ├─ login.py                # 登录（验证码人工）
│  ├─ navigator.py            # 课程/练习导航
│  ├─ scanner.py              # 扫描作业页全部题目
│  ├─ dispatcher.py           # 题型分流 + 提交 + 未满分重写
│  ├─ batch.py                # 批量循环、延迟、异常隔离
│  ├─ objective.py            # 选择题/填空题处理
│  ├─ extractor.py            # 编程题题面提取
│  ├─ solver.py               # DeepSeek 调用/代码解析/修改
│  ├─ submitter.py            # 上传、提交、读取结果、抓详细用例
│  ├─ validator.py            # 本地 g++ 语法检查
│  ├─ submissions.py          # 时间戳归档目录
│  ├─ result_parser.py        # 得分/结果解析
│  └─ console.py              # 终端高亮
├─ prompts/
│  ├─ cpp_solver.txt          # 初次生成提示词
│  └─ cpp_revise.txt          # 未满分修改提示词
├─ tests/
│  └─ test_offline.py         # 离线单测
├─ workspace/                 # 运行时产物（答案、截图、登录态）
├─ logs/                      # 运行日志
├─ .env                       # 本机配置（已留空，需要填写）
├─ .env.example               # 配置模板
├─ requirements.txt
└─ README.md
```

---

## 3. 环境要求

- Python **3.10+**
- Windows / macOS / Linux（Windows 已验证）
- 能访问 `https://cg.hnu.edu.cn`
- 可选：本机 `g++`（用于提交前编译检查）
- DeepSeek API Key

安装：

```powershell
cd hnu-cg-autosolver
python -m pip install -r requirements.txt
python -m playwright install chromium
```

---

## 4. 配置

编辑根目录的 `.env`：

```dotenv
CG_USERNAME=你的学号
CG_PASSWORD="你的密码"
DEEPSEEK_API_KEY=sk-你的Key
```

其他常用配置：

```dotenv
# 目标练习（--batch 自动导航时使用）
CG_EXERCISE_NAME=练习八 结构体
CG_QUESTION_NAME=招聘
CG_QUESTION_INDEX=2

# 浏览器
CG_HEADLESS=false

# 批量/重试
CG_BATCH_DELAY_MIN=5
CG_BATCH_DELAY_MAX=10
CG_MAX_REVISIONS=5
CG_COMPILE_CHECK=true
CG_FETCH_JUDGE_DETAILS=true

# 代码归档
CG_SUBMISSIONS_DIR=workspace/submissions
CG_AUTO_OPEN_FOLDER=false
```

> 请勿把填写后的 `.env` 提交到 Git 或分享给他人。

---

## 5. 使用流程

### 5.1 先体检

```powershell
python main.py --check
```

检查 Python、Playwright、Chromium、账号、Key、提示词、g++ 等。

### 5.2 登录一次

```powershell
python main.py --login-only
```

浏览器打开后输入验证码并点击登录。登录态会保存，后续一般不需要重复验证码。

### 5.3 扫描题目

```powershell
python main.py --scan
```

只扫描当前作业页并打印题目清单，不解题、不提交。  
默认进入 `.env` 配置的练习；也可以用 `--exercise "练习八 结构体"` 覆盖。

### 5.4 全自动接管

```powershell
# 演练：只生成/打印答案，不提交
python main.py --dry-run

# 正式：手动进任意练习列表页，按 Enter 后自动逐题提交
python main.py
```

默认入口就是全自动接管。  
`--auto-takeover` 是等价显式写法。

### 5.5 指定练习批量处理

```powershell
# 程序自己导航到指定练习并逐题提交
python main.py --batch --exercise "练习八 结构体" --yes

# 只处理 1 题
python main.py --batch --exercise "练习八 结构体" --yes --limit 1
```

### 5.6 旧的单题模式

```powershell
python main.py --single --dry-run
python main.py --single
```

单题模式会要求手动进入某道题，并在提交前二次确认。

---

## 6. 常用参数

| 参数 | 说明 |
|---|---|
| `--check` | 只体检，不启动浏览器 |
| `--login-only` | 只登录并保存状态 |
| `--scan` | 扫描并打印题目清单 |
| `--dry-run` | 只生成/打印，不提交 |
| `--auto-takeover` | 全自动接管（默认入口） |
| `--batch` | 自动导航到配置练习并批量处理 |
| `--limit N` | 只处理前 N 题 |
| `--include-full-score` | 批量时不跳过满分题 |
| `--include-submitted` | 不跳过“已提交但分数未知”的题 |
| `--open-folder` | 结束后打开代码归档目录 |
| `--single` | 旧单题流程 |
| `--probe` | 抓取当前页面 DOM，排查选择器 |
| `--yes` | 批量模式跳过总确认 |

---

## 7. 运行行为说明

1. 登录：账号密码自动填入，验证码由本人完成；
2. 扫描：识别当前作业页全部题目，读取满分/得分/已提交状态；
3. 过滤：默认跳过满分题和“已提交但分数未知”的题；
4. 进入详情：点击题目标题，等待 `.cgProblemContentClass`；
5. 编程题：生成代码 → 本地编译检查 → 切换 `c++` → 上传 → 提交；
6. 等待评测：轮询结果 iframe，解析“得分：X”；
7. 未满分：抓取详细失败用例，回传模型修改，最多 `CG_MAX_REVISIONS` 次；
8. 返回列表：每题结束都回到作业列表页，继续下一题；
9. 汇总：输出成功/失败/未确认，并写 `batch_report.json`。

---

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| 登录一直等待 | 检查验证码、账号密码、校园网/VPN |
| 扫描不到题目 | 确认停在作业题目列表页；用 `--probe` 检查 DOM |
| 点击标题进不去详情 | 确认标题是链接；代码会回退到直接打开详情 URL |
| 提交后没有分数 | 看 `logs/run_*.log` 和 `workspace/artifacts/*_submit_after.png` |
| 编译检查误报 `<filesystem>` | 本机 MinGW 太旧，程序已跳过该误报 |
| 重写多次仍未满分 | 模型未能找到正确算法；可提高 `CG_MAX_REVISIONS`、补充失败用例或人工调整 |
| 代码归档在哪里 | 每次运行看终端高亮的“代码归档目录”，或查看 `workspace/submissions/` |

---

## 9. 安全与合规

- 本发布包不包含任何账号、密码、API Key、登录态或真实提交记录；
- `.env`、`workspace/`、`logs/` 均被 `.gitignore` 忽略；
- 验证码不做 OCR/绕过，保留人工输入；
- 仅用于本人账号及课程允许的范围；
- 自动化提交会真实改变作业成绩，首次使用请先 `--dry-run`。

---

## 10. 备注

- 所有路径均相对项目根目录解析，可整体复制到其他目录或电脑运行；
- 首次运行会自动创建 `workspace/`、`workspace/submissions/`、`logs/`；
- 如果站点页面结构变化，优先修改 `config/selectors.py`，再用 `--probe` 验证。
