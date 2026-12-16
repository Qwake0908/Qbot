"""Extract command targets from trusted message components and format replies."""

import re

from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import At, AtAll, Plain
from astrbot.api.platform import MessageType

from ..permissions import Action, Permissions


def _target(event: AstrMessageEvent) -> str | None:
    # CommandFilter matches the command but silently ignores undeclared arguments.
    parts = event.get_message_str().strip().split(maxsplit=1)
    arg = parts[1] if len(parts) == 2 else ""
    official = event.get_platform_name() in ("qq_official", "qq_official_webhook")
    private = event.get_message_type() == MessageType.FRIEND_MESSAGE
    self_id = str(event.get_self_id())
    targets = []
    for part in event.get_messages():
        if isinstance(part, Plain):
            continue
        if not isinstance(part, At) or isinstance(part, AtAll) or str(part.qq) == "all":
            return None
        mention = str(part.qq)
        if mention != self_id and not (official and mention == "qq_official"):
            targets.append(mention)

    if private:
        if targets or arg == self_id:
            return None
        pattern = r"[A-Fa-f0-9]{32}" if official else r"[\w.-]{1,128}"
        return arg if re.fullmatch(pattern, arg) else None

    if len(targets) != 1 or not event.get_group_id():
        return None
    uid = targets[0]
    tag = re.escape(uid)
    if arg and not re.fullmatch(rf'<@!?{tag}>|<qqbot-at-user\s+id="{tag}"\s*/>', arg):
        return None
    if official:
        raw = event.message_obj.raw_message
        if getattr(raw, "group_openid", None) != event.get_group_id():
            return None
        matches = [m for m in getattr(raw, "mentions", ()) or () if str(m.id) == uid]
        if (
            len(matches) != 1
            or getattr(matches[0], "is_you", False)
            or getattr(matches[0], "bot", False)
        ):
            return None
        uid = getattr(matches[0], "member_openid", None) or uid
        if not re.fullmatch(r"[A-Fa-f0-9]{32}", uid):
            return None
    return uid if re.fullmatch(r"[\w.-]{1,128}", uid) and uid != self_id else None


def _list_users(event: AstrMessageEvent, permissions: Permissions) -> str:
    users = permissions.members(event.get_platform_id())
    if event.get_message_type() != MessageType.FRIEND_MESSAGE:
        return f"当前平台的高级用户名单共 {len(users)} 人。请私聊查看完整名单。"
    if not users:
        return "当前平台的高级用户名单为空。管理员自动拥有高级用户权限。"
    parts = event.get_message_str().split()
    if len(parts) > 2 or (
        len(parts) == 2 and not re.fullmatch(r"[1-9][0-9]{0,5}", parts[1])
    ):
        return "用法：/高级用户列表 [页码]"
    page = int(parts[1]) if len(parts) == 2 else 1
    # Keep QQ OpenIDs copyable under the 200-character text limit.
    size = (
        5 if event.get_platform_name() in ("qq_official", "qq_official_webhook") else 10
    )
    pages = (len(users) + size - 1) // size
    if page > pages:
        return f"共 {pages} 页，请重新输入页码。"
    return f"当前平台高级用户（第 {page}/{pages} 页）\n" + "\n".join(
        users[(page - 1) * size : page * size]
    )


async def handle_command(
    event: AstrMessageEvent, permissions: Permissions, command: str
) -> str:
    role = permissions.role(event)
    if role is None:
        return "无法核验当前账号的身份。"
    if command == "权限":
        return f"你的 Qbot 权限等级是{role.value}。"
    if not role.allows(Action.MANAGE_ADVANCED_USERS):
        return "只有 AstrBot 管理员可以管理高级用户。"
    if command == "高级用户列表":
        return _list_users(event, permissions)
    if command not in ("添加高级用户", "移除高级用户"):
        raise ValueError("Unknown permission command")
    uid = _target(event)
    if not uid:
        return f"用法：群聊中 /{command} @一位成员，或私聊发送 /{command} 用户UID。UID 可通过 /sid 获取。"
    add = command == "添加高级用户"
    changed = await permissions.change(event, uid, add=add)
    if add:
        return (
            "已添加高级用户，当前平台下相同 UID 的私聊和群聊均已生效。"
            if changed
            else "该用户已在高级用户名单中。"
        )
    if not changed:
        return "该用户不在高级用户名单中。"
    return "已移出该 UID。管理员权限和已有定时任务不受影响。"
