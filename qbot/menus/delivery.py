"""Replace only our own pending command reply at AstrBot's decoration stage."""

from __future__ import annotations

import asyncio
from weakref import WeakKeyDictionary

from astrbot.api.event import AstrMessageEvent, MessageEventResult
from astrbot.api.message_components import Image, Plain

from ..chat.pictures import temporary_file
from . import Menu
from .render import render


def _identity(event, permissions):
    return (
        event.get_platform_name(), event.get_platform_id(), event.unified_msg_origin,
        event.get_sender_id(), event.get_session_id(), event.get_group_id(),
        event.get_message_type(), permissions.can_switch_role(event),
        permissions.role(event), permissions.audience(event),
        permissions.can_manage_tavern(event), permissions.can_develop(event),
        permissions.can_adjust_chat(event), permissions.can_clear_context(event),
    )


class MenuReplies:
    def __init__(self, plugin, browser):
        self.plugin = plugin
        self.browser = browser
        self._pending = WeakKeyDictionary()

    def reply(self, event: AstrMessageEvent, value: str | Menu) -> MessageEventResult:
        self._pending.pop(event, None)
        text = value.text if isinstance(value, Menu) else value
        result = event.plain_result(text).use_t2i(False).use_markdown(False)
        if isinstance(value, Menu):
            platforms = self.plugin.config.get("menu_text_platforms", [])
            if isinstance(platforms, list) and not any(
                p in platforms for p in ("*", event.get_platform_id(), event.get_platform_name())
            ):
                self._pending[event] = result, value, _identity(event, self.plugin.permissions)
        return result

    async def decorate(self, event: AstrMessageEvent) -> None:
        pending = self._pending.pop(event, None)
        if pending is None:
            return
        result, menu, identity = pending

        def unchanged():
            return (
                event.get_result() is result and not result.is_llm_result()
                and result.chain and len(result.chain) == 1
                and isinstance(result.chain[0], Plain) and result.chain[0].text == menu.text
            )

        if not unchanged():
            return
        if identity != _identity(event, self.plugin.permissions):
            result.chain = [Plain("会话或权限已变化，请重新查询。")]
            return
        image = None
        try:
            async with asyncio.timeout(12):
                png = await render(self.browser, menu)
                # Adapters can resolve the same local Image to bytes or a file upload.
                image = Image.fromFileSystem(await temporary_file(event, png))
        except Exception as exc:
            self.plugin.logger.warning("Qbot 菜单生成失败，保留文字（%s）。", type(exc).__name__)

        if not unchanged():
            return
        try:
            if menu.check:
                async with asyncio.timeout(5):
                    await menu.check(event)
            if identity != _identity(event, self.plugin.permissions):
                raise PermissionError
        except Exception as exc:
            self.plugin.logger.warning("Qbot 菜单复核失败（%s）。", type(exc).__name__)
            if unchanged():
                result.chain = [Plain("会话、权限或配置已变化，请重新查询。")]
            return
        if image and unchanged():
            result.chain = [image]
