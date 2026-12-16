"""Qbot's public AstrBot entry point."""

import asyncio

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from .persona import load_persona
from .qq_group_scene import QQGroupScenes


class QbotPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.scenes = QQGroupScenes(self, (config or {}).get("excluded_qq_groups", []))

    async def initialize(self) -> None:
        self.data_dir = StarTools.get_data_dir("astrbot_plugin_qbot")
        await self.scenes.restore()

    @filter.on_platform_loaded()
    async def restore_qq_groups(self) -> None:
        await self.scenes.restore()

    @filter.platform_adapter_type(
        filter.PlatformAdapterType.QQOFFICIAL
        | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK
    )
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=100)
    async def remember_qq_group(self, event: AstrMessageEvent) -> None:
        """Observe incoming groups without sending a reply or requesting a model."""
        await self.scenes.observe(event)

    @filter.on_llm_request()
    async def inject_persona(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Apply the deployment's role without replacing framework instructions."""
        try:
            role = await asyncio.to_thread(load_persona, self.data_dir)
        except (OSError, ValueError, RecursionError):
            # Parsing exceptions can contain private paths or source lines.
            self.logger.warning("Qbot 人设读取失败，本次请求保留原有提示词。")
            return
        if not role:
            return

        current = req.system_prompt or ""
        block = f"<qbot_persona>\n{role}\n</qbot_persona>"
        if block not in current:
            req.system_prompt = f"{current}\n\n{block}" if current else block
