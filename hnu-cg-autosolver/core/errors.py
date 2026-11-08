"""项目内的异常类型：让 main 能按阶段给出不同的排错提示。"""

from __future__ import annotations


class AutomationError(RuntimeError):
    """所有可预期错误的基类。"""


class ConfigError(AutomationError):
    """配置缺失或非法。"""


class BrowserError(AutomationError):
    """浏览器启动/页面操作失败。"""


class LoginError(AutomationError):
    """登录没有完成。"""


class NavigationError(AutomationError):
    """没有进入目标练习/题目页面。"""


class ExtractionError(AutomationError):
    """题目正文提取失败。"""


class LLMError(AutomationError):
    """大模型接口调用或代码解析失败。"""


class SubmissionError(AutomationError):
    """文件注入或提交按钮点击失败。"""
