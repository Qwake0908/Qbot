"""One progress notice per interactive, non-streaming QQ turn."""

import asyncio

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

from .replies import PLATFORMS

WAIT_SECONDS = 180
WAIT_NOTICE = "还在处理这个问题，请稍候，不用重复发送。"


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

    async def finish(self, event: AstrMessageEvent) -> None:
        task = self.pending.pop(event, None)
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self.pending.values())
        self.pending.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
