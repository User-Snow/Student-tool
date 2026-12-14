# 智慧树（知到）使用说明

## 安装

```bash
pip install -e .
python -m playwright install chromium
cp config/zhihuishu.example.yaml zhihuishu.yaml
cp config/quiz_bank.example.json quiz_bank.json
```

## 首次使用

```bash
python -m study_guard.zhihuishu --login
```

在打开的浏览器窗口使用扫码或账号登录。登录态保存在 `profiles/zhihuishu/`。

登录后先执行一次目录检查：

```bash
python -m study_guard.zhihuishu --list
```

输出会列出每门课程及左侧目录条目、完成状态和用于定位的 key。页面改版时，可据此更新选择器。

## 常用命令

```bash
python -m study_guard.zhihuishu                # 全量续跑
python -m study_guard.zhihuishu --verify       # 检查登录态
python -m study_guard.zhihuishu --status       # 查看本地进度（不联网）
python -m study_guard.zhihuishu --list         # 列出课程和目录条目
python -m study_guard.zhihuishu --course 课程名关键字
python -m study_guard.zhihuishu --max-items 2  # 每门课最多处理 2 集
python -m study_guard.zhihuishu --watch 30     # 每 30 分钟巡检一次
python -m study_guard.zhihuishu --reset 1234567
python -m study_guard.zhihuishu --rate 1.5     # 临时覆盖播放倍速
```

| 参数 | 说明 |
|---|---|
| `--login` | 打开有头浏览器登录并保存会话 |
| `--verify` | 只检查登录态 |
| `--list` | 列出课程和左侧目录条目 |
| `--status` | 读取本地状态并显示统计 |
| `--course KEYWORD` | 只处理课程名包含关键字的课程 |
| `--max-items N` | 每门课最多处理 N 集 |
| `--watch N` | 每 N 分钟循环运行一次 |
| `--reset ID` | 清除指定课程的本地记录 |
| `--rate VALUE` | 临时覆盖配置中的倍速 |

## 配置

编辑工作目录下的 `zhihuishu.yaml`，常用项：

| 字段 | 默认 | 说明 |
|---|---|---|
| `user_data_dir` | `./profiles/zhihuishu` | 浏览器数据目录 |
| `headless` | `true` | 无头后台运行 |
| `rate` | `2.0` | 播放倍速 |
| `mute` | `true` | 静音 |
| `fullscreen` | `true` | 进入全屏 |
| `focus_emulation` | `true` | 焦点模拟（无头运行需要） |
| `video_timeout_minutes` | `120` | 单集最长等待 |
| `course_timeout_hours` | `10` | 单门课程最长处理时间 |
| `task_gap` | `[1.5, 4.0]` | 任务之间的随机间隔（秒） |
| `daily_minutes` | `360` | 每日最多学习分钟数 |
| `max_retries` | `3` | 单条失败次数上限 |
| `skip_quiz` | `true` | 是否跳过弹题自动作答 |
| `courses` | `[]` | 手动指定课程列表，格式为 `{name, courseId, recruitId}` |

## 实现说明

- 登录页域名为 `login.zhihuishu.com`，检测到登录页会立即停止并提示重新登录。
- 无头模式下启用 CDP 焦点模拟，并覆盖 `document.hidden` / `visibilityState` / `document.hasFocus`，拦截可见性相关事件。
- 左侧目录按「已完成 / 未完成」状态识别；条目 key 优先取 DOM 属性，缺失时回退到标题。
- 视频切换通过 `video.src` 变化判断；播放过程中检测暂停并自动续播。
- 弹题开启时可匹配 `quiz_bank.json`，未命中默认选第一个选项。

## 弹题与题库

在 `zhihuishu.yaml` 中设置：

```yaml
skip_quiz: false
```

`quiz_bank.json` 格式：

```json
[
  {"q": "题干关键词", "a": "A"},
  {"q": "多选题示例", "a": "AB"},
  {"q": "判断题示例", "a": "正确"}
]
```

## 状态文件

`zhihuishu.state.json`：

```json
{
  "tasks": {
    "1234567:7654321:975615371": {
      "status": "done",
      "title": "1.1 示例课程",
      "task": "视频",
      "sec": 620.0
    }
  },
  "fails": {},
  "daily": {"2026-12-12": 1200.0}
}
```

## 常见问题

| 现象 | 处理 |
|---|---|
| 登录态失效 | 重新 `--login` |
| 进度不涨 | 检查 `focus_emulation: true`；先用 `--headed` 观察页面 |
| 左侧目录为空 | 运行 `--list` 确认是空课还是页面结构变化 |
| 弹题卡住播放 | 关闭 `skip_quiz` 并准备题库 |
| 学时不计入 | 检查全屏和倍速设置，必要时降低 `rate` |

## 说明

`api_report.py` 是实验性的协议层进度上报模块，需自行抓包对齐字段，默认不使用。
