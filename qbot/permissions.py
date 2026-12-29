"""Qbot access rules for one AstrBot platform instance across all its chats."""

import asyncio
from enum import Enum, auto

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType

from .roles.access import Audience


class Action(Enum):
    CREATE_PRIVATE_TASK = auto()
    SWITCH_ROLE_CARD = auto()
    MANAGE_ADVANCED_USERS = auto()
    ADJUST_CHAT = auto()
    CLEAR_GROUP_CONTEXT = auto()
    CONFIGURE_BOT = auto()
    DEVELOP_QBOT = auto()


class Role(Enum):
    MEMBER = "普通用户"
    ADVANCED = "高级用户"
    ADMIN = "管理员"

    def allows(self, action: Action) -> bool:
        if self is Role.ADMIN:
            return isinstance(action, Action)
        return self is Role.ADVANCED and action in (
            Action.CREATE_PRIVATE_TASK,
            Action.SWITCH_ROLE_CARD,
            Action.ADJUST_CHAT,
            Action.CLEAR_GROUP_CONTEXT,
        )


class Permissions:
    def __init__(self, config: AstrBotConfig | dict) -> None:
        self.config = config
        self._lock = asyncio.Lock()
        self._before_save: list | None = None

    def _entries(self) -> list:
        # AstrBot updates the dict before the atomic file replacement finishes.
        if self._before_save is not None:
            return self._before_save
        value = self.config.get("advanced_users", [])
        return value if isinstance(value, list) else []

    def members(self, platform: str) -> list[str]:
        users = set()
        for item in self._entries():
            if isinstance(item, str):
                instance, sep, uid = item.strip().rpartition(":")
                if sep and instance == platform and uid and uid.isprintable():
                    users.add(uid)
        return sorted(users)

    def role(self, event: AstrMessageEvent, *, allow_admin: bool = True) -> Role | None:
        if event.get_message_type() not in (
            MessageType.FRIEND_MESSAGE,
            MessageType.GROUP_MESSAGE,
        ):
            return None
        # Programmatic wakeups can impersonate the session's sender.
        if getattr(event, "source", None) in ("cron", "plugin", "background_task"):
            return None
        platform, sender = event.get_platform_id(), event.get_sender_id()
        for value in (platform, sender, event.get_session_id()):
            if not isinstance(value, str) or not value or value.strip() != value:
                return None
        if (
            allow_admin is True
            and event.is_admin() is True
            and event.get_extra("_api_key_allow_admin_role") is not False
        ):
            return Role.ADMIN
        if sender in self.members(platform):
            return Role.ADVANCED
        return Role.MEMBER

    def audience(self, event: AstrMessageEvent) -> Audience:
        """Keep platform type, bot instance and trusted chat identity separate."""
        if not isinstance(event, AstrMessageEvent):
            return Audience("")
        platform = event.get_platform_name()
        if platform in ("qq_official", "qq_official_webhook"):
            platform = "qq"
        # Agent wakeups may inherit the sender and even admin privileges.
        if getattr(event, "source", None) is not None or event.event_kind != "message":
            return Audience(platform)
        rank = self.role(event)
        if rank is None:
            return Audience(platform)
        instance = event.get_platform_id()
        group = event.get_group_id()
        if event.get_message_type() == MessageType.GROUP_MESSAGE:
            if isinstance(group, str) and group and group.strip() == group:
                return Audience(platform, group=f"{instance}:{group}")
        elif not group:
            return Audience(
                platform,
                user=f"{instance}:{event.get_sender_id()}",
                admin=rank is Role.ADMIN,
            )
        return Audience(platform)

    def can_develop(self, event: AstrMessageEvent) -> bool:
        """Accept only direct, human QQ messages with verified admin privileges."""
        try:
            if (
                not isinstance(event, AstrMessageEvent)
                or event.get_platform_name()
                not in ("qq_official", "qq_official_webhook")
                or getattr(event, "source", None) is not None
                or event.event_kind != "message"
                or event.get_extra("_api_key_allow_admin_role") is not None
                # AstrBot can default an unknown message type to a private session.
                or event.message_obj.type is not MessageType.FRIEND_MESSAGE
                or event.session.message_type is not MessageType.FRIEND_MESSAGE
                or event.get_group_id()
                or event.get_session_id() != event.get_sender_id()
            ):
                return False
            role = self.role(event)
            return role is not None and role.allows(Action.DEVELOP_QBOT)
        except Exception:
            return False

    def can_adjust_chat(self, event: AstrMessageEvent) -> bool:
        """Authorize model, effort and card style changes for a human in this session."""
        if (
            not isinstance(event, AstrMessageEvent)
            or getattr(event, "source", None) is not None
            or event.event_kind != "message"
            or event.get_extra("_api_key_allow_admin_role") is False
        ):
            return False
        role = self.role(event)
        return role is not None and role.allows(Action.ADJUST_CHAT)

    def can_clear_context(self, event: AstrMessageEvent) -> bool:
        """Keep personal resets available, including AstrBot's isolated group sessions."""
        if (
            not isinstance(event, AstrMessageEvent)
            or getattr(event, "source", None) is not None
            or event.event_kind != "message"
            or event.get_extra("_api_key_allow_admin_role") is False
            or getattr(event.message_obj, "type", None) is not event.session.message_type
            or event.get_platform_id() != event.session.platform_id
        ):
            return False
        role = self.role(event)
        if role is None:
            return False
        group = event.get_group_id()
        if event.get_message_type() == MessageType.FRIEND_MESSAGE:
            return not group and event.get_session_id() == event.get_sender_id()
        if not isinstance(group, str) or not group or group.strip() != group:
            return False
        if event.get_extra("_session_isolated") is True:
            return event.get_session_id() != group
        return event.get_session_id() == group and role.allows(Action.CLEAR_GROUP_CONTEXT)

    def can_switch_role(self, event: AstrMessageEvent) -> bool:
        """Only a human administrator can change a shared group role."""
        if getattr(event, "source", None) is not None or event.event_kind != "message":
            return False
        role = self.role(event)
        if event.get_message_type() == MessageType.GROUP_MESSAGE:
            return role is Role.ADMIN
        return role is not None and role.allows(Action.SWITCH_ROLE_CARD)

    def can_manage_tavern(self, event: AstrMessageEvent, *, admin=False, private=False) -> bool:
        """Commands change one verified human session, never a programmatic wakeup."""
        if (
            not isinstance(event, AstrMessageEvent)
            or not self.can_switch_role(event)
            or event.get_extra("_api_key_allow_admin_role") is not None
            or event.message_obj.type is not event.session.message_type
            or event.get_platform_id() != event.session.platform_id
            or (admin and self.role(event) is not Role.ADMIN)
        ):
            return False
        audience = self.audience(event)
        if audience.user:
            return event.get_session_id() == event.get_sender_id()
        return bool(not private and audience.group and (
            event.get_session_id() == event.get_group_id()
            or event.get_extra("_session_isolated") is True
        ))

    async def change(self, event: AstrMessageEvent, uid: str, *, add: bool) -> bool:
        """Serialize edits. Return False only for a membership already as requested."""
        async with self._lock:
            role = self.role(event)
            if role is None or not role.allows(Action.MANAGE_ADVANCED_USERS):
                raise PermissionError
            old = self.config.get("advanced_users")
            if not isinstance(old, list) or not all(isinstance(x, str) for x in old):
                raise ValueError("Invalid advanced_users configuration")
            if not uid or ":" in uid or uid.strip() != uid or not uid.isprintable():
                raise ValueError("Invalid user ID")
            key = f"{event.get_platform_id()}:{uid}"
            remaining = [item for item in old if item.strip() != key]
            listed = len(remaining) != len(old)
            if listed == add:
                return False
            new = [*old, key] if add else remaining
            # Cancelling the handler cannot cancel AstrBot's background disk write.
            save = asyncio.create_task(self._save(old, new))
            try:
                await asyncio.shield(save)
            except asyncio.CancelledError:
                await save
                raise
            return True

    async def _save(self, old: list, new: list[str]) -> None:
        if self.config.get("advanced_users") is not old:
            raise RuntimeError("Concurrent configuration update")
        self._before_save = old
        try:
            committed = await self.config.save_config_async({"advanced_users": new})
            if not committed or self.config.get("advanced_users") is not new:
                raise RuntimeError("Concurrent configuration update")
        except Exception:
            if self.config.get("advanced_users") is new:
                self.config["advanced_users"] = old
            raise
        finally:
            self._before_save = None
