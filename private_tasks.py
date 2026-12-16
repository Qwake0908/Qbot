"""Authorize private task creation while keeping AstrBot's native scheduler."""

from astrbot.api import FunctionTool, ToolExecResult
from astrbot.api.agents import AgentContextWrapper
from astrbot.api.platform import MessageType


class PrivateTaskTool(FunctionTool):
    def __init__(self, native: FunctionTool, config: dict) -> None:
        super().__init__(
            name=native.name,
            description=native.description,
            parameters=native.parameters,
            active=native.active,
            execution_timeout=native.execution_timeout,
        )
        self.native = native
        self.config = config

    def _can_create(self, context: AgentContextWrapper) -> bool:
        agent = context.context
        event = agent.event
        if event.get_message_type() != MessageType.FRIEND_MESSAGE:
            return False
        # Programmatic wakeups can use the session ID as a synthetic sender ID.
        if getattr(event, "source", None) in ("cron", "plugin", "background_task"):
            return False
        platform = event.get_platform_id()
        sender = event.get_sender_id()
        for value in (platform, sender, event.get_session_id()):
            if not isinstance(value, str) or not value or value.strip() != value:
                return False

        if event.is_admin() is True and agent.permissions.is_admin is True:
            return True

        entries = self.config.get("advanced_users", [])
        if not isinstance(entries, list) or ":" in sender:
            return False
        identity = f"{platform}:{sender}"
        return any(
            isinstance(item, str) and item.strip() == identity for item in entries
        )

    async def call(self, context: AgentContextWrapper, **kwargs) -> ToolExecResult:
        # Match the native tool's action normalization before it touches the DB.
        if str(kwargs.get("action") or "").strip().lower() == "create":
            try:
                allowed = self._can_create(context)
            except Exception:
                return "error: 无法核验私聊任务权限，未创建任务。"
            if not allowed:
                return "error: 只有 AstrBot 管理员或 Qbot 高级用户可以在私聊创建定时任务，未创建任务。"
        return await self.native.call(context, **kwargs)
