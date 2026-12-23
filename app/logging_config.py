"""日志配置与脱敏过滤器。

脱敏覆盖：
- ``Authorization: Bearer xxx`` / ``Basic xxx`` 请求头
- ``TYPESAFE_API_KEY=...``、``HUBSPOT_ACCESS_TOKEN=...``、``password=...``、``secret=...`` 等键值
- JSON 形式的 ``"api_key": "..."``
- URL 查询参数中的 ``?api_key=...`` / ``&token=...``
- HubSpot Private App Token 形态 ``pat-xx-...``
- 已加载配置中的真实密钥原文（即使出现在任意上下文中也会被替换）
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable

REDACTED = "***REDACTED***"

_SENSITIVE_KEYS = (
    r"authorization|proxy-authorization|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"token|password|passwd|secret|typesafe_api_key|hubspot_access_token|app_secret_key|"
    r"jev_llm_api_key|openai_api_key|xai_api_key"
)

_NON_SECRET_LITERALS = {"true", "false", "none", "null"}


def _redact_quoted(m: re.Match[str]) -> str:
    if m.group(3).strip().lower() in _NON_SECRET_LITERALS:
        return m.group(0)
    return m.group(1) + m.group(2) + REDACTED + m.group(2)


def _redact_plain(m: re.Match[str]) -> str:
    value = m.group(2)
    # 保留结尾标点，例如 "token=False}" 里的 "}"
    stripped = value.rstrip("}).]")
    tail = value[len(stripped):]
    if stripped.lower() in _NON_SECRET_LITERALS:
        return m.group(0)
    return m.group(1) + REDACTED + tail


_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization: Bearer xxx / Basic xxx
    (
        re.compile(r"(?i)\b((?:proxy-)?authorization\b[\"']?\s*[:=]\s*[\"']?)(?:bearer|basic|token)?\s*[^\s\"',;}]+"),
        r"\1" + REDACTED,
    ),
    # "key": "value with spaces" / key='value' （带引号的值整体替换）
    (
        re.compile(
            r"(?i)([\"']?\b[\w-]*(?:" + _SENSITIVE_KEYS + r")[\w-]*\b[\"']?\s*[:=]\s*)([\"'])(.*?)\2"
        ),
        _redact_quoted,
    ),
    # key=value / key: value（不带引号）
    (
        re.compile(
            r"(?i)([\"']?\b[\w-]*(?:" + _SENSITIVE_KEYS + r")[\w-]*\b[\"']?\s*[:=]\s*)([^\s\"',;&}]+)"
        ),
        _redact_plain,
    ),
    # Bearer <token> 单独出现
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-~+/=]{8,}"), r"\1 " + REDACTED),
    # HubSpot private app token
    (re.compile(r"\bpat-[a-z0-9]{2,4}-[A-Za-z0-9\-]{8,}\b"), REDACTED),
]


def redact_text(text: str, secret_values: Iterable[str] = ()) -> str:
    if not text:
        return text
    for secret in secret_values:
        if secret:
            text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """把日志消息和参数中的敏感信息替换为占位符。"""

    def __init__(self, secret_values: Iterable[str] = ()) -> None:
        super().__init__()
        self._secret_values: list[str] = [s for s in secret_values if s]

    def set_secret_values(self, secret_values: Iterable[str]) -> None:
        self._secret_values = [s for s in secret_values if s]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - 参数格式错误时退回原始 msg
            message = str(record.msg)
        if record.name == "uvicorn.access" and isinstance(record.args, tuple):
            # uvicorn 访问日志格式化器直接解包 record.args（客户端、方法、路径、协议、状态码），
            # 所以这里保留参数结构，只逐个脱敏其中的字符串（例如路径里的 ?token=...）。
            record.args = tuple(
                redact_text(a, self._secret_values) if isinstance(a, str) else a for a in record.args
            )
            if isinstance(record.msg, str):
                record.msg = redact_text(record.msg, self._secret_values)
        else:
            redacted = redact_text(message, self._secret_values)
            if redacted != message or record.args:
                # 用脱敏后的完整消息替换，并清空参数。用 () 而不是 None，避免下游格式化器出错。
                record.msg = redacted
                record.args = () if not isinstance(record.args, dict) else {}
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text, self._secret_values)
        return True


_redacting_filter = RedactingFilter()


def get_redacting_filter() -> RedactingFilter:
    return _redacting_filter


def configure_logging(level: str = "INFO", secret_values: Iterable[str] = ()) -> None:
    """配置根日志与 uvicorn 日志，所有 handler 都挂上脱敏过滤器。"""
    _redacting_filter.set_secret_values(secret_values)
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        root.addHandler(handler)
    root.setLevel(level)
    for logger_name in ("", "uvicorn", "uvicorn.error", "uvicorn.access", "inquiry_intelligence"):
        lg = logging.getLogger(logger_name)
        if _redacting_filter not in lg.filters:
            lg.addFilter(_redacting_filter)
        for handler in lg.handlers:
            if _redacting_filter not in handler.filters:
                handler.addFilter(_redacting_filter)
