# xxt-zhs-guard

用 Playwright 驱动真实 Chromium，在后台完成学习通（超星）与智慧树（知到）的课程任务点。
支持自动播放、文档阅读、弹题与章节测验匹配、断点续跑、跳过已完成内容。

## 特性

- 浏览器登录态持久化，一次扫码登录后续跑
- 自动跳过平台已标记完成的课程 / 小节
- 断点续跑、失败重试上限、每日时长限额
- 视频播放：静音、倍速自适应、断点续播、暂停续播
- 弹题处理与题库匹配（学习通额外支持章节测验自动答题）
- 文档 / PPT 停留并翻页
- 卡死兜底：无进展自动重载视频源，失败后跳过而不无限等待
- 学习通：CDN 镜像改写，避免个别 cdn 节点返回残缺数据
- 离线单元测试

## 环境要求

- Python 3.10+
- Windows / Linux / macOS
- 能访问目标平台网络

## 安装

```bash
pip install -e .
python -m playwright install chromium
```

也可以只装依赖：`pip install -r requirements.txt`，运行时确保 `src` 在 `PYTHONPATH` 中。

安装后提供两个命令：`chaoxing-guard` 和 `zhihuishu-guard`，等价于下文 `python -m ...` 的写法。

## 快速开始

### 学习通（超星）

```bash
# 仓库根目录下执行（Windows 用 copy 代替 cp）
cp config/chaoxing.example.yaml chaoxing.yaml
cp config/quiz_bank.example.json quiz_bank.json

python -m study_guard.chaoxing --login
python -m study_guard.chaoxing --list
python -m study_guard.chaoxing --course 课程名关键字 --max-chapters 3
python -m study_guard.chaoxing
```

### 智慧树（知到）

```bash
cp config/zhihuishu.example.yaml zhihuishu.yaml
cp config/quiz_bank.example.json quiz_bank.json

python -m study_guard.zhihuishu --login
python -m study_guard.zhihuishu --list
python -m study_guard.zhihuishu --course 课程名关键字 --max-items 2
python -m study_guard.zhihuishu
```

详细说明见 [docs/chaoxing.md](docs/chaoxing.md) 与 [docs/zhihuishu.md](docs/zhihuishu.md)。

## 目录结构

```
xxt-zhs-guard/
├── src/study_guard/
│   ├── common/          公共模块：状态存储、题库匹配
│   ├── chaoxing/        学习通：cli、homework、协议上报模块
│   └── zhihuishu/       智慧树：cli、协议上报模块
├── config/              配置模板与题库示例
├── docs/                平台使用说明
├── tests/               离线单元测试
├── pyproject.toml
├── requirements.txt
├── LICENSE
└── README.md
```

## 运行数据与隐私

以下文件在运行时生成于当前工作目录，已加入 `.gitignore`：

| 路径 | 内容 |
|---|---|
| `profiles/<平台>/` | 浏览器登录态（cookies） |
| `logs/` | 运行日志 |
| `chaoxing.state.json` / `zhihuishu.state.json` | 本地进度和统计 |
| `chaoxing.yaml` / `zhihuishu.yaml` | 本地配置 |
| `quiz_bank.json` | 本地题库 |
| `report.txt` | 本次运行汇总（学习通） |

仓库本身只包含代码、模板和示例数据，不含任何账号信息。
可通过环境变量 `STUDY_GUARD_HOME` 指定其他数据目录。

## 单元测试

```bash
python tests/test_store_quiz.py
python tests/test_homework.py
# 或在安装 pytest 后：pytest
```

## 许可

MIT。见 [LICENSE](LICENSE)。
