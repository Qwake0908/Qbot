"""List visible roles and validate a requested switch before saving it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from astrbot.api.event import AstrMessageEvent

from ..roles.persona import resolve_role, visible_roles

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
    pages = [""]
    for label in labels:
        if len(pages[-1]) + len(label) > 170:
            pages.append("")
        pages[-1] += "\n" + label
    if not 1 <= page <= len(pages):
        return f"角色列表共 {len(pages)} 页。"
    return f"可用角色（{page}/{len(pages)}）{pages[page - 1]}"


async def switch_role(event: AstrMessageEvent, plugin: QbotPlugin) -> str:
    parts = event.get_message_str().split()
    if len(parts) != 2:
        return "用法：/切换角色 角色标识，或 /切换角色 默认"

    async def validate(role_id: str | None) -> None:
        role = await asyncio.to_thread(
            resolve_role,
            plugin.data_dir,
            role_id,
            audience=plugin.permissions.audience(event),
            strict=True,
        )
        plugin._check_provider(role)

    try:
        role_id = None if parts[1] == "默认" else parts[1]
        return await plugin.roles.switch(event, role_id, validate)
    except (OSError, ValueError, RecursionError):
        return "角色不可用，请检查角色标识和配置。"
    except Exception as exc:
        plugin.logger.error("Qbot 角色切换失败（%s）。", type(exc).__name__)
        return "无法确认角色切换结果，请检查插件存储。"
