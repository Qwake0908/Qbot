"""Persistent long-image preferences for QQ private chats and shared groups."""

import hashlib

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageSession, MessageType
from astrbot.api.star import Star

from ..permissions import Permissions
from .card import DEFAULT_THEME, THEMES

PLATFORMS = ("qq_official", "qq_official_webhook")


def destination(event: AstrMessageEvent, session=None) -> MessageSession | None:
    """Mirror send_message_to_user, using a shared group even with member isolation."""
    if session and str(session) != event.unified_msg_origin:
        if isinstance(session, MessageSession):
            return session
        if not isinstance(session, str):
            return None
        if ":" in session:
            try:
                return MessageSession.from_str(session)
            except ValueError:
                return None
        target = session
    elif event.get_message_type() == MessageType.GROUP_MESSAGE:
        target = event.get_group_id() or event.get_session_id()
    else:
        target = event.get_session_id()
    return MessageSession(event.get_platform_id(), event.get_message_type(), target)


def _key(target: MessageSession) -> str:
    return "qq_theme_v1_" + hashlib.sha256(str(target).encode()).hexdigest()


class CardThemes:
    def __init__(self, star: Star, default: str | None):
        self.star = star
        self.default = default if isinstance(default, str) and default in THEMES else DEFAULT_THEME

    async def _saved(self, target: MessageSession) -> str | None:
        value = await self.star.get_kv_data(_key(target), None)
        return value if isinstance(value, str) and value in THEMES else None

    async def effective(self, target: MessageSession) -> str:
        try:
            return await self._saved(target) or self.default
        except Exception as exc:
            logger.warning("Qbot 长图偏好读取失败，使用默认样式（%s）。", type(exc).__name__)
            return self.default

    async def command(self, event: AstrMessageEvent, permissions: Permissions) -> str:
        audience = permissions.audience(event)
        if audience.platform != "qq":
            return "长图样式仅适用于 QQ。"
        target = destination(event)
        if not target or not (audience.group or audience.user):
            return "无法核验当前会话。"
        if audience.user and target.session_id != event.get_sender_id():
            return "无法核验当前私聊。"
        scope = "本群" if audience.group else "本私聊"
        args = event.get_message_str().split()[1:]
        available = "、".join(THEMES.values())
        can_edit = permissions.can_adjust_chat(event)
        if not args:
            saved = await self._saved(target)
            current = THEMES[saved or self.default]
            mode = "固定" if saved else "跟随默认"
            usage = "\n/长图样式 名称 或 /长图样式 默认" if can_edit else ""
            return f"{scope}长图样式为{current}（{mode}）。\n可选样式有{available}。{usage}"
        if not can_edit:
            return "仅高级用户和管理员可修改长图样式。"
        if args == ["默认"]:
            await self.star.delete_kv_data(_key(target))
            return f"{scope}长图已跟随默认样式（{THEMES[self.default]}）。"
        for key, label in THEMES.items():
            if args == [label] or args == [key]:
                await self.star.put_kv_data(_key(target), key)
                return f"{scope}长图已固定为{label}。"
        return f"可选样式有{available}。发送 /长图样式 默认 可恢复默认。"
