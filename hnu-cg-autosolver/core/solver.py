"""调用大模型（DeepSeek，OpenAI 兼容 /chat/completions）生成 C++ 代码。

为了少装依赖，这里用标准库 urllib 发 HTTP 请求：
- 不需要 requests / openai；
- 仍然支持超时、429/5xx 重试、错误信息透传。
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from config.settings import Settings
from core.errors import LLMError
from core.models import Question, SolveResult

DEFAULT_SYSTEM_PROMPT = (
    "你是一名 C++ 程序设计助教。你只输出完整、可编译的 C++17 代码，"
    "不要输出解释。代码必须使用标准输入输出，不能读写文件。"
)

_FENCE_RE = re.compile(
    r"```[ \t]*([A-Za-z0-9_+#.\-]*)[ \t]*\r?\n(.*?)```", re.DOTALL
)
_GENERIC_FENCE_RE = re.compile(r"```(.*?)```", re.DOTALL)
_INCLUDE_RE = re.compile(r"(?m)^[ \t]*#\s*include\b")
_MAIN_RE = re.compile(r"\b(?:int|void)\s+main\s*\(")


# ---------------------------------------------------------------------------
# 纯函数：从模型回复中提取代码（可单测）
# ---------------------------------------------------------------------------
def _score_block(block: str) -> int:
    score = 0
    if "#include" in block:
        score += 10
    if _MAIN_RE.search(block):
        score += 10
    if "using namespace std" in block:
        score += 2
    if len(block) >= 80:
        score += 2
    return score


def _clean_block(block: str) -> str:
    block = block.replace("\r\n", "\n").replace("\r", "\n").strip("\n").rstrip()
    # 某些回复会把语言标记和代码放在同一行：```cpp int main...
    block = re.sub(r"^(?:cpp|cxx|cc|c\+\+)\s*\n?", "", block, flags=re.IGNORECASE)
    # 去掉代码块前残留的一句解释（但保留注释开头）
    first_include = _INCLUDE_RE.search(block)
    if first_include and first_include.start() > 0:
        prefix = block[: first_include.start()].strip()
        if prefix and not prefix.startswith(("//", "/*")):
            block = block[first_include.start():]
    block = block.replace("```", "").strip()
    return block


def extract_cpp_code(response_text: str) -> str:
    """从 LLM 回复里提取 C++ 代码；没有代码块时按 #include 起点裁剪。"""
    if not response_text or not response_text.strip():
        raise LLMError("模型返回为空。")

    matches = list(_FENCE_RE.finditer(response_text))
    if matches:
        blocks = [_clean_block(match.group(2)) for match in matches]
    else:
        blocks = [_clean_block(m.group(1)) for m in _GENERIC_FENCE_RE.finditer(response_text)]

    if blocks:
        best = max(blocks, key=lambda item: (_score_block(item), len(item)))
        code = best
    else:
        code = _clean_block(response_text)

    if len(code.strip()) < 20:
        raise LLMError(f"没有从模型回复中解析出有效代码：{response_text[:200]!r}")
    return code if code.endswith("\n") else code + "\n"


def save_code(code: str, path: Path) -> Path:
    """原子写入 UTF-8 + LF 文件。

    先写同目录的 .tmp，flush + fsync 后再 os.replace 覆盖目标。
    这样即使进程在写一半时被 Ctrl+C / 断网杀掉，也不会留下半截 .cpp。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(code)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


# ---------------------------------------------------------------------------
# LLM 客户端
# ---------------------------------------------------------------------------
class LLMSolver:
    def __init__(
        self,
        settings: Settings,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.logger = logger or logging.getLogger("cg.solver")

    # ------------------------------------------------------------------
    def _load_prompt_template(self) -> str:
        path = self.settings.prompt_path
        if path.exists():
            return path.read_text(encoding="utf-8")
        self.logger.warning("[llm] 提示词文件不存在，使用内置提示词：%s", path)
        return "请解答下面的题目，只输出完整的 C++17 代码：\n\n{question}\n"

    def build_prompt(self, question: Question) -> str:
        template = self._load_prompt_template()
        # 用 replace 而不是 format：题面里可能有 { } 字符
        return template.replace("{question}", question.text)

    # ------------------------------------------------------------------
    def _post_chat(self, payload: dict) -> dict:
        if not self.settings.llm_api_key:
            raise LLMError(
                "没有配置 DEEPSEEK_API_KEY。请编辑项目根目录的 .env，"
                "填入 https://platform.deepseek.com/api_keys 申请的 Key。"
            )

        endpoint = self.settings.llm_endpoint
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "User-Agent": "hnu-cg-autosolver/1.0",
        }

        attempts = max(1, self.settings.llm_max_retries)
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(
                endpoint, data=body, headers=headers, method="POST"
            )
            self.logger.info(
                "[llm] 调用 %s（第 %d/%d 次，模型 %s）",
                endpoint,
                attempt,
                attempts,
                self.settings.llm_model,
            )
            try:
                with urllib.request.urlopen(
                    request, timeout=self.settings.llm_timeout_s
                ) as response:
                    raw = response.read()
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:500]
                except OSError:
                    pass
                last_error = exc
                if exc.code in (429, 500, 502, 503, 504) and attempt < attempts:
                    wait_s = 2 ** (attempt - 1)
                    self.logger.warning(
                        "[llm] HTTP %s，%d 秒后重试。响应：%s",
                        exc.code,
                        wait_s,
                        detail,
                    )
                    time.sleep(wait_s)
                    continue
                raise LLMError(
                    f"LLM 接口返回 HTTP {exc.code}。响应：{detail or exc.reason}"
                ) from exc
            except urllib.error.URLError as exc:
                last_error = exc
                if attempt < attempts:
                    wait_s = 2 ** (attempt - 1)
                    self.logger.warning(
                        "[llm] 网络错误：%s，%d 秒后重试。", exc.reason, wait_s
                    )
                    time.sleep(wait_s)
                    continue
                raise LLMError(
                    f"无法连接 LLM 接口：{exc.reason}。请检查网络/代理与 DEEPSEEK_BASE_URL。"
                ) from exc
            except (ConnectionError, http.client.HTTPException) as exc:
                # 服务端/代理直接断开（RemoteDisconnected 也属于这一类）
                last_error = exc
                if attempt < attempts:
                    wait_s = 2 ** (attempt - 1)
                    self.logger.warning(
                        "[llm] 连接被断开：%s，%d 秒后重试。", exc, wait_s
                    )
                    time.sleep(wait_s)
                    continue
                raise LLMError(f"LLM 连接被断开：{exc}") from exc
            except TimeoutError as exc:
                last_error = exc
                if attempt < attempts:
                    self.logger.warning("[llm] 请求超时，准备重试。")
                    time.sleep(2)
                    continue
                raise LLMError("LLM 请求超时，请调大 DEEPSEEK_TIMEOUT。") from exc
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise LLMError(f"LLM 响应不是合法 JSON：{exc}") from exc

        raise LLMError(f"LLM 调用失败：{last_error}")

    # ------------------------------------------------------------------
    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, dict, str]:
        """通用对话接口：编程题、选择题、填空题都复用这一条 HTTP 通路。"""
        payload: dict = {
            "model": self.settings.llm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": (
                self.settings.llm_temperature
                if temperature is None
                else temperature
            ),
            "stream": False,
        }
        token_limit = (
            self.settings.llm_max_tokens if max_tokens is None else max_tokens
        )
        if token_limit > 0:
            payload["max_tokens"] = token_limit

        data = self._post_chat(payload)
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"LLM 响应结构异常：{str(data)[:500]}") from exc

        if not content or not str(content).strip():
            raise LLMError("LLM 返回的 message.content 为空。")

        if choice.get("finish_reason") == "length":
            self.logger.warning(
                "[llm] 回复因 max_tokens 被截断，结果可能不完整。"
            )
        usage = data.get("usage") or {}
        return str(content), usage, data.get("model", self.settings.llm_model)

    # ------------------------------------------------------------------
    def solve(
        self, question: Question, answer_path: Path | None = None
    ) -> SolveResult:
        content, usage, model = self.complete(
            DEFAULT_SYSTEM_PROMPT, self.build_prompt(question)
        )

        code = extract_cpp_code(content)
        target = answer_path or self.settings.answer_path
        saved_path = save_code(code, target)
        self.logger.info(
            "[llm] 生成完成：%d 行 / %d 字符，token 用量：%s",
            code.count("\n"),
            len(code),
            usage or "未知",
        )
        self.logger.info("[llm] 已保存：%s", saved_path)

        return SolveResult(
            code=code,
            model=model,
            raw_response=content,
            answer_path=saved_path,
            usage=usage,
        )

    # ------------------------------------------------------------------
    def revise(
        self,
        question: Question,
        previous_code: str,
        feedback: str,
        score: float | None,
        max_score: float | None,
        revision: int,
        answer_path: Path,
    ) -> SolveResult:
        """拿上一版代码 + 评测反馈，让模型修改后重新生成完整代码。"""
        prompt_path = self.settings.prompt_path.parent / "cpp_revise.txt"
        if prompt_path.exists():
            template = prompt_path.read_text(encoding="utf-8")
        else:
            template = (
                "题目：\n{question}\n\n上一版代码：\n{previous_code}\n\n"
                "评测反馈：\n{feedback}\n\n请只输出修改后的完整 C++17 代码。"
            )
        prompt = (
            template.replace("{question}", question.text)
            .replace("{previous_code}", previous_code)
            .replace("{feedback}", (feedback or "无反馈")[:8000])
            .replace("{score}", f"{score:g}" if score is not None else "未知")
            .replace(
                "{max_score}",
                f"{max_score:g}" if max_score is not None else "未知",
            )
            .replace("{attempt}", str(revision))
        )

        self.logger.info(
            "[llm] 第 %d 次修改：把上一版代码和评测反馈发回模型。", revision
        )
        content, usage, model = self.complete(
            "你是严谨的 C++ 程序设计助教。只输出修改后的完整代码，不要解释。",
            prompt,
            temperature=0.5,
        )
        code = extract_cpp_code(content)
        saved_path = save_code(code, answer_path)
        self.logger.info(
            "[llm] 第 %d 次修改完成：%d 行，已保存：%s",
            revision,
            code.count("\n"),
            saved_path,
        )
        return SolveResult(
            code=code,
            model=model,
            raw_response=content,
            answer_path=saved_path,
            usage=usage,
        )
