"""全局配置：从项目根目录的 .env 读取，缺省值写在这里。

为什么不用 pydantic / python-dotenv？
- 这个项目要能在校园网、离线环境直接跑，依赖越少越好；
- 自己实现一个 30 行的 dotenv 解析器，也方便你理解"配置从哪来"。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_FILE = PROJECT_ROOT / ".env"

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------------------
# 极简 dotenv 解析
# ---------------------------------------------------------------------------
def parse_dotenv(text: str) -> dict[str, str]:
    """把 .env 文本解析成 dict，不修改 os.environ，方便单元测试。

    支持：
      KEY=value
      KEY="value with spaces"     # 双引号内支持 \\n \\t \\" 转义
      KEY='value'
      export KEY=value
      # 整行注释
      KEY=value   # 行尾注释（# 前必须有空白）
    """
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        if not _KEY_RE.match(key):
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            quote = value[0]
            value = value[1:-1]
            if quote == '"':
                value = (
                    value.replace(r"\\", "\\")
                    .replace(r"\n", "\n")
                    .replace(r"\t", "\t")
                    .replace(r"\"", '"')
                )
        else:
            # 只有"空白 + #"才算行尾注释，避免密码里的 # 被误伤
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


def load_dotenv_file(path: Path = _ENV_FILE) -> dict[str, str]:
    """读取 .env 并写入 os.environ（已存在的环境变量优先，便于临时覆盖）。"""
    if not path.exists():
        return {}
    parsed = parse_dotenv(path.read_text(encoding="utf-8-sig"))
    for key, value in parsed.items():
        os.environ.setdefault(key, value)
    return parsed


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "y", "on", "是")


def _resolve_path(raw: str, default: Path) -> Path:
    value = raw.strip()
    path = Path(value) if value else default
    path = path.expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def mask_secret(value: str, keep: int = 2) -> str:
    """日志/终端里展示密钥时脱敏。"""
    if not value:
        return "(未设置)"
    if len(value) <= keep * 2:
        return "*" * len(value)
    return value[:keep] + "*" * (len(value) - keep * 2) + value[-keep:]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Settings:
    project_root: Path
    base_url: str
    login_url: str
    username: str
    password: str
    login_timeout_s: int

    nav_mode: str
    course_name: str
    exercise_name: str
    question_name: str
    question_index: int

    headless: bool
    slow_mo_ms: int
    page_timeout_ms: int
    user_data_dir: Path
    storage_state_path: Path

    workspace_dir: Path
    artifacts_dir: Path
    logs_dir: Path
    answer_path: Path
    submissions_dir: Path
    auto_open_folder: bool

    auto_submit: bool
    confirm_before_submit: bool
    keep_browser_open: bool
    result_timeout_s: int
    batch_delay_min_s: float
    batch_delay_max_s: float
    batch_skip_full_score: bool
    batch_skip_submitted: bool
    max_revisions: int
    compile_check: bool
    fetch_judge_details: bool

    llm_api_key: str
    llm_base_url: str
    llm_model: str
    llm_timeout_s: int
    llm_max_retries: int
    llm_temperature: float
    llm_max_tokens: int

    prompt_path: Path
    question_content_selector: str

    # ---------------- 构建 ----------------
    @classmethod
    def load(cls) -> "Settings":
        load_dotenv_file()
        workspace_dir = _resolve_path(_env("CG_WORKSPACE_DIR"), PROJECT_ROOT / "workspace")
        return cls(
            project_root=PROJECT_ROOT,
            base_url=_env("CG_BASE_URL", "https://cg.hnu.edu.cn").rstrip("/"),
            login_url=_env(
                "CG_LOGIN_URL",
                "https://cg.hnu.edu.cn/indexcs/simple.jsp?loginErr=0",
            ),
            username=_env("CG_USERNAME"),
            password=_env("CG_PASSWORD"),
            login_timeout_s=_env_int("CG_LOGIN_TIMEOUT", 240),
            nav_mode=_env("CG_NAV_MODE", "manual").lower(),
            course_name=_env("CG_COURSE_NAME", "程序设计2026"),
            exercise_name=_env("CG_EXERCISE_NAME", "练习七 指针与字符串"),
            question_name=_env("CG_QUESTION_NAME", "小数化分数"),
            question_index=_env_int("CG_QUESTION_INDEX", 2),
            headless=_env_bool("CG_HEADLESS", False),
            slow_mo_ms=_env_int("CG_SLOW_MO", 80),
            page_timeout_ms=_env_int("CG_PAGE_TIMEOUT", 30_000),
            user_data_dir=_resolve_path(
                _env("CG_USER_DATA_DIR"), workspace_dir / "browser_profile"
            ),
            storage_state_path=_resolve_path(
                _env("CG_STORAGE_STATE"), workspace_dir / "storage_state.json"
            ),
            workspace_dir=workspace_dir,
            artifacts_dir=_resolve_path(
                _env("CG_ARTIFACTS_DIR"), workspace_dir / "artifacts"
            ),
            logs_dir=_resolve_path(_env("CG_LOGS_DIR"), PROJECT_ROOT / "logs"),
            answer_path=_resolve_path(
                _env("CG_ANSWER_FILE"), workspace_dir / "temp_answer.cpp"
            ),
            submissions_dir=_resolve_path(
                _env("CG_SUBMISSIONS_DIR"), workspace_dir / "submissions"
            ),
            auto_open_folder=_env_bool("CG_AUTO_OPEN_FOLDER", False),
            auto_submit=_env_bool("CG_AUTO_SUBMIT", True),
            confirm_before_submit=_env_bool("CG_CONFIRM_BEFORE_SUBMIT", True),
            keep_browser_open=_env_bool("CG_KEEP_BROWSER_OPEN", False),
            result_timeout_s=_env_int("CG_RESULT_TIMEOUT", 90),
            batch_delay_min_s=_env_float("CG_BATCH_DELAY_MIN", 5.0),
            batch_delay_max_s=_env_float("CG_BATCH_DELAY_MAX", 10.0),
            batch_skip_full_score=_env_bool("CG_BATCH_SKIP_FULL_SCORE", True),
            batch_skip_submitted=_env_bool("CG_BATCH_SKIP_SUBMITTED", True),
            max_revisions=_env_int("CG_MAX_REVISIONS", 5),
            compile_check=_env_bool("CG_COMPILE_CHECK", True),
            fetch_judge_details=_env_bool("CG_FETCH_JUDGE_DETAILS", True),
            llm_api_key=_env("DEEPSEEK_API_KEY"),
            llm_base_url=_env(
                "DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"
            ).rstrip("/"),
            llm_model=_env("DEEPSEEK_MODEL", "deepseek-chat"),
            llm_timeout_s=_env_int("DEEPSEEK_TIMEOUT", 120),
            llm_max_retries=_env_int("DEEPSEEK_MAX_RETRIES", 3),
            llm_temperature=_env_float("DEEPSEEK_TEMPERATURE", 0.2),
            llm_max_tokens=_env_int("DEEPSEEK_MAX_TOKENS", 4096),
            prompt_path=_resolve_path(
                _env("CG_PROMPT_FILE"), PROJECT_ROOT / "prompts" / "cpp_solver.txt"
            ),
            question_content_selector=_env("CG_QUESTION_CONTENT_SELECTOR"),
        )

    # ---------------- 派生属性 ----------------
    @property
    def llm_endpoint(self) -> str:
        """兼容用户把 base_url 填成 .../v1 或 .../chat/completions 两种写法。"""
        if self.llm_base_url.endswith("/chat/completions"):
            return self.llm_base_url
        return f"{self.llm_base_url}/chat/completions"

    @property
    def answers_dir(self) -> Path:
        return self.workspace_dir / "answers"

    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)

    def masked_account(self) -> str:
        user = self.username
        if len(user) <= 6:
            return mask_secret(user, keep=1)
        return f"{user[:4]}****{user[-2:]}"

    def ensure_dirs(self) -> None:
        for path in (
            self.workspace_dir,
            self.artifacts_dir,
            self.logs_dir,
            self.user_data_dir,
            self.storage_state_path.parent,
            self.answer_path.parent,
            self.answers_dir,
            self.submissions_dir,
            self.prompt_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def describe(self) -> list[tuple[str, str]]:
        """--check 用的可读配置清单（不含明文密码/密钥）。"""
        return [
            ("站点", self.base_url),
            ("登录页", self.login_url),
            ("账号", self.masked_account() if self.username else "(未设置)"),
            ("密码", "(已设置)" if self.password else "(未设置)"),
            ("验证码", f"人工输入，最多等待 {self.login_timeout_s}s"),
            ("导航模式", self.nav_mode),
            ("课程", self.course_name),
            ("目标练习", self.exercise_name),
            ("目标题目", f"{self.question_name}（编程题第 {self.question_index} 题）"),
            ("浏览器", "headless" if self.headless else "有头（可见）"),
            ("浏览器资料目录", str(self.user_data_dir)),
            ("登录态文件", str(self.storage_state_path)),
            ("答案文件", str(self.answer_path)),
            ("归档目录", str(self.submissions_dir)),
            ("结束后打开目录", "是" if self.auto_open_folder else "否"),
            ("自动提交", "是" if self.auto_submit else "否（仅生成代码）"),
            ("提交前确认", "是" if self.confirm_before_submit else "否"),
            ("未满分最多重写", f"{self.max_revisions} 次"),
            ("提交前本地编译", "是" if self.compile_check else "否"),
            ("抓取详细用例", "是" if self.fetch_judge_details else "否"),
            (
                "批量延迟",
                f"{self.batch_delay_min_s:g}~{self.batch_delay_max_s:g} 秒/题",
            ),
            (
                "批量跳过",
                " / ".join(
                    part
                    for part in (
                        "满分" if self.batch_skip_full_score else "",
                        "已提交" if self.batch_skip_submitted else "",
                    )
                    if part
                )
                or "不跳过",
            ),
            ("LLM 接口", self.llm_endpoint),
            ("LLM 模型", self.llm_model),
            ("DeepSeek Key", mask_secret(self.llm_api_key)),
            (
                "题目正文选择器",
                self.question_content_selector
                or "内置候选（优先 .cgProblemContentClass）",
            ),
            ("日志目录", str(self.logs_dir)),
        ]
