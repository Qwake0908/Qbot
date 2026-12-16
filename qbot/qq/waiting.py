"""One progress notice per interactive, non-streaming QQ turn."""

import asyncio
import re

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, ResultContentType
from astrbot.api.message_components import Plain

from .replies import PLATFORMS

WAIT_SECONDS = 180
WAIT_NOTICE = "还在处理这个问题，请稍候，不用重复发送。"
TIMEOUT_NOTICE = "这次回答超时了。请稍后重试，或把问题拆成几步。"
_TIMEOUT = re.compile(r"timeout|timed out|超时|\b(?:408|504)\b", re.I)


async def _notify(event: AstrMessageEvent) -> None:
    await asyncio.sleep(WAIT_SECONDS)
    if event.is_stopped() or event.get_extra("agent_stop_requested"):
        return
    try:
        async with asyncio.timeout(5):
            await event.send(event.plain_result(WAIT_NOTICE))
    except Exception as exc:
        logger.warning("Qbot 等待提示发送失败（%s）。", type(exc).__name__)


class QQWaiting:
    def __init__(self) -> None:
        self.pending: dict[AstrMessageEvent, asyncio.Task] = {}

    def begin(self, event: AstrMessageEvent) -> None:
        if (
            event.get_platform_name() not in PLATFORMS
            or event.event_kind != "message"
            or getattr(event, "source", None) is not None
            or event.get_extra("enable_streaming") is not False
            or event.get_extra("qbot_wait_started")
        ):
            return
        event.set_extra("qbot_wait_started", True)
        self.pending[event] = asyncio.create_task(_notify(event))

    async def finish(self, event: AstrMessageEvent, reason, error) -> None:
        task = self.pending.pop(event, None)
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if reason == "error" and _TIMEOUT.search(error or ""):
            event.set_extra("qbot_timed_out", True)

    @staticmethod
    def decorate(event: AstrMessageEvent) -> bool:
        # Replace AstrBot's generated error in place so it is only delivered once.
        if not event.get_extra("qbot_timed_out"):
            return False
        result = event.get_result()
        if not result or result.result_content_type != ResultContentType.LLM_RESULT:
            return False
        event.set_extra("qbot_timed_out", False)
        result.chain = [Plain(TIMEOUT_NOTICE)]
        result.use_t2i(False).use_markdown(False)
        return True

    async def close(self) -> None:
        tasks = list(self.pending.values())
        self.pending.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
