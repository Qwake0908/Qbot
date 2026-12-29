"""Bind a validated role ID to one private account or shared group."""

import asyncio
from collections.abc import Awaitable, Callable
from weakref import WeakValueDictionary

from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Star

from ..context.sessions import session_key
from ..permissions import Permissions
from .persona import Persona, _valid_name

SaveSelection = Callable[[], Awaitable[None]]


def _session_key(event: AstrMessageEvent) -> str | None:
    return session_key(event, "role")


class RoleSessions:
    def __init__(self, star: Star, permissions: Permissions) -> None:
        self.star = star
        self.permissions = permissions
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def lock(self, event: AstrMessageEvent) -> asyncio.Lock:
        """Serialize history selection and role changes in the same chat."""
        key = _session_key(event)
        if key is None:
            return asyncio.Lock()
        return self._locks.setdefault(key, asyncio.Lock())

    async def selected(self, event: AstrMessageEvent) -> str | None:
        key = _session_key(event)
        if key is None:
            return None
        value = await self.star.get_kv_data(key, None)
        if value is not None and not _valid_name(value):
            raise ValueError("Invalid stored role ID")
        return value

    async def switch(
        self,
        event: AstrMessageEvent,
        role_id: str | None,
        validate: Callable[[str | None], Awaitable[Persona | None]],
        activate: Callable[[Persona, SaveSelection], Awaitable[str]] | None = None,
    ) -> str:
        key = _session_key(event)
        if key is None:
            return "无法核验当前会话，未切换角色。"
        if not self.permissions.can_switch_role(event):
            return "群聊仅管理员可切换角色，私聊需要高级用户或管理员权限。"
        if role_id is not None and not _valid_name(role_id):
            raise ValueError("Invalid role ID")

        audience = self.permissions.audience(event)
        sender = event.get_sender_id()
        origin = event.unified_msg_origin

        def authorized():
            return (
                key == _session_key(event)
                and origin == event.unified_msg_origin
                and sender == event.get_sender_id()
                and audience == self.permissions.audience(event)
                and self.permissions.can_switch_role(event)
            )

        role = await validate(role_id)
        if not authorized():
            return "会话或权限已变化，未切换角色。"

        async def save():
            # A native conversation switch may have waited on another task.
            if role and role.tavern and await validate(role_id) != role:
                raise ValueError("Card changed")
            if not authorized():
                raise PermissionError("Session or authorization changed")
            await self.star.put_kv_data(key, role_id)

        if activate and role:
            greeting = await activate(role, save)
            if greeting:
                return greeting
        else:
            await save()
        if role_id is None:
            return "当前会话已恢复默认角色。"
        return "当前会话已切换角色。"
