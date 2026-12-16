"""Bind a validated role ID to one private account or shared group."""

import hashlib
import json
from collections.abc import Awaitable, Callable

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType
from astrbot.api.star import Star

from ..permissions import Permissions
from .persona import _valid_name


def _session_key(event: AstrMessageEvent) -> str | None:
    if not isinstance(event, AstrMessageEvent):
        return None
    kind = event.get_message_type()
    if kind == MessageType.FRIEND_MESSAGE:
        target = event.get_sender_id()
    elif kind == MessageType.GROUP_MESSAGE:
        # AstrBot may isolate conversations by sender within the same group.
        target = event.get_group_id()
    else:
        return None
    platform = event.get_platform_id()
    for value in (platform, target, event.get_session_id()):
        if not isinstance(value, str) or not value or value.strip() != value:
            return None
    identity = json.dumps([platform, kind.value, target], separators=(",", ":"))
    return "role_v1_" + hashlib.sha256(identity.encode()).hexdigest()


class RoleSessions:
    def __init__(self, star: Star, permissions: Permissions) -> None:
        self.star = star
        self.permissions = permissions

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
        validate: Callable[[str | None], Awaitable[None]],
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
        await validate(role_id)
        if (
            key != _session_key(event)
            or sender != event.get_sender_id()
            or audience != self.permissions.audience(event)
            or not self.permissions.can_switch_role(event)
        ):
            return "会话或权限已变化，未切换角色。"

        await self.star.put_kv_data(key, role_id)
        if role_id is None:
            return "当前会话已恢复默认角色。"
        return "当前会话已切换角色。"
