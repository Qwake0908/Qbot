"""Qbot's public AstrBot entry point."""

import asyncio

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Star, StarTools

from .persona import load_persona


class QbotPlugin(Star):
    async def initialize(self) -> None:
        self.data_dir = StarTools.get_data_dir("astrbot_plugin_qbot")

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
