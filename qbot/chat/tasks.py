"""Authorize private task creation while keeping AstrBot's native scheduler."""

from astrbot.api import FunctionTool, ToolExecResult
from astrbot.api.agents import AgentContextWrapper
from astrbot.api.platform import MessageType

from ..permissions import Action, Permissions


class PrivateTaskTool(FunctionTool):
    def __init__(self, native: FunctionTool, permissions: Permissions) -> None:
        super().__init__(
            name=native.name,
            description=native.description,
            parameters=native.parameters,
            active=native.active,
            execution_timeout=native.execution_timeout,
        )
        self.native = native
        self.permissions = permissions

    def _can_create(self, context: AgentContextWrapper) -> bool:
        agent = context.context
        event = agent.event
        if event.get_message_type() != MessageType.FRIEND_MESSAGE:
            return False
        role = self.permissions.role(event, allow_admin=agent.permissions.is_admin)
        return role is not None and role.allows(Action.CREATE_PRIVATE_TASK)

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
