"""List visible roles and validate a requested switch before saving it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from astrbot.api.event import AstrMessageEvent

from ..roles.conversations import RepeatedSwitch
from ..roles.persona import Persona, resolve_role, visible_roles
from ..roles.sessions import SaveSelection

if TYPE_CHECKING:
    from ...main import QbotPlugin


async def list_roles(event: AstrMessageEvent, plugin: QbotPlugin) -> str:
    parts = event.get_message_str().split()
    if len(parts) == 1:
        page = 1
    elif (
        len(parts) == 2
        and parts[1].isascii()
        and parts[1].isdigit()
        and len(parts[1]) <= 5
    ):
        page = int(parts[1])
    else:
        return "用法：/角色列表 或 /角色列表 页码"

    try:
        labels = await asyncio.to_thread(
            visible_roles, plugin.data_dir, plugin.permissions.audience(event)
        )
    except (OSError, ValueError, RecursionError):
        plugin.logger.warning("Qbot 角色列表读取失败。")
        return "暂时无法读取角色列表。"
    if not labels:
        return "当前会话暂无可用角色。"
    hint = "\n/切换角色 标识 [开场编号]" if plugin.permissions.can_switch_role(event) else ""
    if hint:
        hint += "\n/酒馆 查看剧情、预设与记忆"
    pages = [""]
    for label in labels:
        if len(pages[-1]) + len(label) + len(hint) > 170:
            pages.append("")
        pages[-1] += "\n" + label
    if not 1 <= page <= len(pages):
        return f"角色列表共 {len(pages)} 页。"
    return f"可用角色（{page}/{len(pages)}）{pages[page - 1]}{hint}"


async def switch_role(event: AstrMessageEvent, plugin: QbotPlugin) -> str:
    parts = event.get_message_str().split()
    opening = None
    if len(parts) == 3 and parts[2].isascii() and parts[2].isdigit() and len(parts[2]) <= 5:
        opening = int(parts[2])
    elif len(parts) != 2:
        return "用法：/切换角色 角色标识 [开场编号]，或 /切换角色 默认"

    async def validate(role_id: str | None) -> Persona:
        role = await asyncio.to_thread(
            resolve_role,
            plugin.data_dir,
            role_id,
            audience=plugin.permissions.audience(event),
            strict=True,
        )
        plugin._check_provider(role)
        count = len(role.tavern.openings(bool(event.get_group_id()))) if role.tavern else 0
        if opening is not None and not 1 <= opening <= count:
            raise InvalidOpening(count)
        return role

    async def activate(role: Persona, save: SaveSelection) -> str:
        previous = await plugin._persona(event) if role.tavern else None
        greeting = await plugin.chats.route(
            event, role, previous=previous, opening=opening, save=save
        )
        plugin._personas[event] = role
        return greeting

    try:
        role_id = None if parts[1] == "默认" else parts[1]
        async with plugin.roles.lock(event):
            return await plugin.roles.switch(event, role_id, validate, activate)
    except RepeatedSwitch:
        return "这条切换指令已处理，未重复执行。"
    except InvalidOpening as exc:
        count = exc.args[0]
        if count:
            return f"开场编号应为 1 至 {count}。"
        return "该角色没有可选开场。"
    except (OSError, ValueError, RecursionError):
        return "角色不可用，请检查角色标识和配置。"
    except Exception as exc:
        plugin.logger.error("Qbot 角色切换失败（%s）。", type(exc).__name__)
        return "无法确认角色切换结果，请检查插件存储。"


class InvalidOpening(ValueError):
    """Opening index outside the authorized card's range."""
