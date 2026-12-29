"""Safe user-facing failures, independent of the raw diagnostic kept by AstrBot."""

import re

from astrbot.api.event import AstrMessageEvent, ResultContentType
from astrbot.api.message_components import Plain

GENERIC = "模型暂时无法回答，请稍后重试。"
TIMEOUT = "这次回答超时了。请稍后重试，或把问题拆成几步。"
CONNECTION = "模型连接暂时异常，请稍后重试。"
_BUSY = "模型当前繁忙，请稍后重试。"
_TOO_LARGE = "本次内容过多，请减少图片或分开发送。"
_UNAVAILABLE = "当前模型不可用，请联系管理员检查配置。"

_NOTICES = (
    (re.compile(r"timeout|timed out|超时|\b(?:408|504)\b", re.I), TIMEOUT),
    (re.compile(
        r"\b413\b|context_length_exceeded|maximum context length|payload too large", re.I
    ), _TOO_LARGE),
    (re.compile(r"\b429\b|rate.?limit", re.I), _BUSY),
    (re.compile(r"\b(?:401|403)\b|authenticationerror|invalid_api_key", re.I), _UNAVAILABLE),
    (re.compile(r"\b(?:5\d\d|EOF)\b|connection|ECONNRESET|broken pipe|network", re.I), CONNECTION),
)


def prepare_error_reply(event: AstrMessageEvent) -> None:
    # AstrBot reads this event field on failures, including during streaming.
    event.set_extra("persona_custom_error_message", GENERIC)


def set_error_reply(event: AstrMessageEvent, error: str | None) -> None:
    detail = str(error or "")
    notice = next((value for pattern, value in _NOTICES if pattern.search(detail)), GENERIC)
    event.set_extra("persona_custom_error_message", notice)
    event.set_extra("qbot_failure_notice", notice)


def decorate_error(event: AstrMessageEvent) -> bool:
    """Keep the final error copyable without replacing earlier tool messages."""
    notice = event.get_extra("qbot_failure_notice")
    if not notice:
        return False
    result = event.get_result()
    if not result or result.result_content_type != ResultContentType.LLM_RESULT:
        return False
    text = result.get_plain_text().strip()
    native_error = text.startswith((
        "LLM 响应错误:", "LLM response error:", "All chat models failed:",
        "Error occurred during AI execution.",
    ))
    raw_timeout = notice == TIMEOUT and text.startswith(("TimeoutError", "APITimeoutError"))
    if text != notice and not native_error and not raw_timeout:
        return False
    event.set_extra("qbot_failure_notice", None)
    result.chain = [Plain(notice)]
    result.use_t2i(False).use_markdown(False)
    return True
