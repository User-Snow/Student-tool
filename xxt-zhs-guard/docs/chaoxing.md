# 学习通（超星）使用说明

## 安装

```bash
pip install -e .
python -m playwright install chromium
cp config/chaoxing.example.yaml chaoxing.yaml
cp config/quiz_bank.example.json quiz_bank.json
```

## 首次使用

```bash
python -m study_guard.chaoxing --login
```

会打开一个有头浏览器窗口，扫码或输入账号登录。登录态保存在 `profiles/chaoxing/`，后续运行不需要重复登录（会话过期时重新执行 `--login`）。

## 常用命令

```bash
python -m study_guard.chaoxing                 # 全量续跑
python -m study_guard.chaoxing --verify        # 检查登录态
python -m study_guard.chaoxing --status        # 查看本地进度（不联网）
python -m study_guard.chaoxing --list          # 列出课程、章节和完成状态
python -m study_guard.chaoxing --course 课程名关键字
python -m study_guard.chaoxing --max-chapters 3
python -m study_guard.chaoxing --watch 30      # 每 30 分钟巡检一次
python -m study_guard.chaoxing --reset 100000001
python -m study_guard.chaoxing --headed        # 有头运行，便于观察
```

| 参数 | 说明 |
|---|---|
| `--login` | 打开有头浏览器登录并保存会话 |
| `--verify` | 只检查登录态是否有效 |
| `--list` | 列出课程和章节，不播放 |
| `--status` | 读取本地 state 文件并显示统计 |
| `--course KEYWORD` | 只处理课程名包含关键字的课程 |
| `--max-chapters N` | 每门课最多处理 N 节 |
| `--watch N` | 每 N 分钟循环运行一次 |
| `--reset COURSEID` | 清除指定课程的本地记录 |
| `--speed VALUE` | 临时覆盖配置里的倍速 |
| `--probe-tabs` | 输出任务点 DOM，调试用 |
| `--probe-quiz` | 输出测验页 DOM，调试用 |

## 配置

编辑工作目录下的 `chaoxing.yaml`，常用项：

| 字段 | 默认 | 说明 |
|---|---|---|
| `user_data_dir` | `./profiles/chaoxing` | 浏览器数据目录 |
| `headless` | `true` | 无头运行；登录时会自动使用有头 |
| `speed` | `1.8` | 播放倍速；遇到限制倍速的视频自动降回 1x |
| `mute` | `true` | 静音播放 |
| `scroll_doc_seconds` | `20` | 文档类任务点停留时间 |
| `pdf_flip` | `true` | 文档类按 PageDown 翻页 |
| `task_timeout_minutes` | `90` | 单个任务点最长等待 |
| `task_gap` | `[1.5, 4.0]` | 任务点之间的随机间隔（秒） |
| `daily_minutes` | `360` | 每日最多学习分钟数 |
| `max_retries` | `3` | 单任务点失败次数上限 |
| `cdn_mirror` | `s1.cldisk.com` | 视频 CDN 镜像 host；留空关闭改写 |
| `course_whitelist` / `course_blacklist` | `[]` | 课程名过滤 |
| `max_chapters` | `0` | 每门课最多处理节数，0 为不限 |

## 跳过已完成内容

程序优先读取平台标记，其次读取本地状态：

| 层级 | 判断依据 | 行为 |
|---|---|---|
| 整门课程 | 课程卡片 `任务点进度: X/Y`，`X == Y` | 跳过整门课 |
| 小节 | 章节页 `.catalog_state` 带 `icon_yiwanc` | 跳过整节 |
| 无任务点小节 | 任务点计数为 `0` | 跳过 |
| 测验/讨论 | 标题匹配且未开启答题 | 跳过 |
| 单个任务点 | 本地状态文件记录为完成 | 跳过 |

无章节内容的空课会被记录下来，后续运行直接跳过；教师布置任务后可用 `--reset <courseid>` 清除标记。

## 播放行为

- 所有 `frame.evaluate` 调用带 8 秒超时。
- 视频帧无响应时会尝试重新连接；仍失败则记录异常并跳过本节。
- 连续 45 秒 `currentTime` 无进展会重新加载视频源，最多 2 次，之后放弃本节。
- 视频被暂停时自动续播。
- 弹题出现时按题库匹配选项；未命中时默认选择第一个选项。
- 文档类任务点按 `scroll_doc_seconds` 停留，期间滚动并翻页。

## 章节测验自动答题

默认关闭。需要时在 `chaoxing.yaml` 中开启：

```yaml
quiz_enabled: true
quiz_mode: matched      # matched：只填题库命中的；all：未命中兜底选 A
quiz_save: true         # 填完点击「暂时保存」
quiz_submit: false      # 默认只填不交
```

首次使用前可先执行 `--probe-quiz` 检查当前页面结构是否与选择器匹配。

### 题库格式

`quiz_bank.json`：

```json
[
  {"q": "题干关键词或完整题干", "a": "A"},
  {"q": "多选题示例", "a": "AB"},
  {"q": "判断题示例", "a": "正确"},
  {"q": "填空题示例", "a": "答案文本"}
]
```

答案支持选项字母、多选字母组合、`正确`/`错误` 或选项原文。

## 状态文件

`chaoxing.state.json` 保存任务点记录、失败次数、每日时长与空课程标记：

```json
{
  "version": 3,
  "tasks": {
    "100000001:200000001:300000001": {
      "status": "done",
      "title": "1.2 示例小节",
      "task": "学习视频",
      "sec": 994.0
    }
  },
  "fails": {},
  "daily": {"2026-12-12": 1830.5},
  "empty_courses": {}
}
```

## 常见问题

| 现象 | 处理 |
|---|---|
| 登录态失效 | 重新 `--login` |
| 课程显示无章节内容 | 教师尚未布置任务，已被记录为空课 |
| 视频卡住不动 | 查看日志中的提示：限速会降回 1x，CDN 错误会走镜像 |
| `--list` 中章节为 0 | 先确认课程有内容，再确认页面结构是否变化 |
| 测验未命中题库 | 默认只填不交，向 `quiz_bank.json` 添加题目即可 |

## 说明

`api_report.py` 是实验性的协议层上报模块，需自行抓包对齐参数，默认不使用。
