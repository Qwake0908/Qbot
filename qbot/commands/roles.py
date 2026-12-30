"""List visible roles and validate a requested switch before saving it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from astrbot.api.event import AstrMessageEvent

from ..menus import TEXT_LIMIT, Group, Menu, Row, text_requested
from ..roles.conversations import RepeatedSwitch
from ..roles.persona import Persona, resolve_role, role_choices, visible_roles
from ..roles.sessions import SaveSelection

if TYPE_CHECKING:
    from ...main import QbotPlugin


async def list_roles(event: AstrMessageEvent, plugin: QbotPlugin) -> Menu | str:
    args = event.get_message_str().split()[1:]
    plain = text_requested(args)
    if not args:
        page = 1
    elif len(args) == 1 and args[0].isascii() and args[0].isdigit() and len(args[0]) <= 5:
        page = int(args[0])
    else:
        return "用法：/角色列表 或 /角色列表 页码"

    audience = plugin.permissions.audience(event)
    switch = plugin.permissions.can_switch_role(event)
    try:
        choices = await asyncio.to_thread(role_choices, plugin.data_dir, audience)
    except (OSError, ValueError, RecursionError):
        plugin.logger.warning("Qbot 角色列表读取失败。")
        return "暂时无法读取角色列表。"
    if (
        audience != plugin.permissions.audience(event)
        or switch != plugin.permissions.can_switch_role(event)
    ):
        return "会话或权限已变化，请重新查询。"
    if not choices:
        return "当前会话暂无可用角色。"
    hint = "\n/切换角色 标识 [开场编号]" if switch else ""

    def compact(item):
        return f"{item.role_id} {item.name} {item.openings or '—'}"

    pages, size = [[]], 0
    for item in choices:
        width = len(compact(item)) + 1
        if pages[-1] and (len(pages[-1]) >= 14 or size + width > TEXT_LIMIT - 50):
            pages.append([])
            size = 0
        pages[-1].append(item)
        size += width
    if not 1 <= page <= len(pages):
        return f"角色列表共 {len(pages)} 页。"
    items = pages[page - 1]
    count = f"{page}/{len(pages)}"
    if page < len(pages):
        hint += f"\n下页 /角色列表 {page + 1}"
    text = f"可用角色（{count}）\n" + "\n".join(item.label for item in items) + hint
    if len(text) > TEXT_LIMIT:
        text = f"标识 名称 开场数（{count}）\n" + "\n".join(map(compact, items)) + hint
    if plain:
        return text

    async def check(current):
        now = await asyncio.to_thread(
            visible_roles, plugin.data_dir, plugin.permissions.audience(current)
        )
        if now != [item.label for item in choices]:
            raise PermissionError

    rows = [
        Row(
            f"/切换角色 {item.role_id}" if switch else item.role_id, item.name,
            state=f"{item.openings} 个开场" if item.openings else "",
        )
        for item in items
    ]
    if page < len(pages):
        rows.append(Row(f"/角色列表 {page + 1}", "下一页"))
    elif page > 1:
        rows.append(Row(f"/角色列表 {page - 1}", "上一页"))
    first = next((item for item in items if item.openings), None)
    tip = "文字版  /角色列表 文字"
    if first and switch:
        tip = f"另开剧情时加开场编号，如 /切换角色 {first.role_id} 1"
    elif switch:
        tip = "恢复默认角色用 /切换角色 默认"
    subtitle = f"共 {len(choices)} 个" + (f" · 第 {count} 页" if len(pages) > 1 else "")
    return Menu("角色列表", subtitle, [Group("", rows)], text, tip, check)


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
        previous = await plugin._persona(event)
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
