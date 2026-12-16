"""Qbot's public AstrBot entry point."""

import asyncio

from astrbot.api import AstrBotConfig, ToolSet
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.platform import MessageType
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from .persona import load_persona
from .private_tasks import PrivateTaskTool
from .qq_group_scene import QQGroupScenes


class QbotPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config if config is not None else {}
        self.scenes = QQGroupScenes(self, self.config.get("excluded_qq_groups", []))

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
    async def guard_private_tasks(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Replace only the current request's native scheduling tool."""
        tools = req.func_tool
        if not tools:
            return
        try:
            if event.get_message_type() != MessageType.FRIEND_MESSAGE:
                return
            native = tools.get_tool("future_task")
            if not native or not native.active or isinstance(native, PrivateTaskTool):
                return

            scoped = ToolSet(tools=list(tools))
            scoped.add_tool(PrivateTaskTool(native, self.config))
            req.func_tool = scoped
        except Exception:
            # AstrBot logs hook exceptions and otherwise continues with the old tools.
            req.func_tool = None
            event.stop_event()
            self.logger.error("Qbot 私聊任务权限检查初始化失败，已停止本次请求。")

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
