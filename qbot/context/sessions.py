"""Private account and shared group keys scoped to an AstrBot instance."""

import hashlib
import json

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType


def session_key(event: AstrMessageEvent, namespace: str) -> str | None:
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
    return f"{namespace}_v1_" + hashlib.sha256(identity.encode()).hexdigest()
