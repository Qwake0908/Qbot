"""Keep QQ group routing information across AstrBot restarts."""

import asyncio
import re
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.api.event import AstrMessageEvent
    from astrbot.api.star import Star


_KEY = "qq_group_scenes_v1"
_QQ = {"qq_official", "qq_official_webhook"}
# Split from the right so a platform ID can contain a colon.
_ROUTE = re.compile(r"([^\r\n]+):([A-Za-z0-9_-]+):([A-Za-z0-9_-]+)")


class QQGroupScenes:
    def __init__(self, plugin: "Star", exclusions: list[str]) -> None:
        self.plugin = plugin
        self._lock = asyncio.Lock()
        self._routes: set[str] | None = None
        self._excluded: set[str] = set()
        if not isinstance(exclusions, list):
            plugin.logger.warning("Qbot 群场景排除项应为列表，已忽略无效配置。")
            exclusions = []
        for item in exclusions:
            if isinstance(item, str) and _ROUTE.fullmatch(item.strip()):
                self._excluded.add(item.strip())
            else:
                plugin.logger.warning("Qbot 忽略格式错误的群场景排除项。")

    async def _load(self) -> set[str]:
        """Called under the lock. A failed read must never become an empty write."""
        if self._routes is None:
            saved = await self.plugin.get_kv_data(_KEY, [])
            if not isinstance(saved, list) or not all(
                isinstance(item, str) and _ROUTE.fullmatch(item) for item in saved
            ):
                raise ValueError("Invalid QQ group records")
            routes = set(saved) - self._excluded
            if len(routes) != len(saved):
                await self.plugin.put_kv_data(_KEY, sorted(routes))
            self._routes = routes
        return self._routes

    async def observe(self, event: "AstrMessageEvent") -> None:
        """QQ channels also use GROUP_MESSAGE. Only trust a matching QQ group event."""
        try:
            name = event.get_platform_name()
            if name not in _QQ:
                return
            raw = getattr(event.message_obj, "raw_message", None)
            group = getattr(raw, "group_openid", None)
            if not isinstance(group, str) or not group or group != event.get_group_id():
                return
            platform_id = event.get_platform_id()
            if not isinstance(platform_id, str) or not platform_id:
                return
            adapter = self.plugin.context.get_platform_inst(platform_id)
            if (
                adapter is None
                or adapter.meta().name != name
                or not adapter.appid
                or event.bot is None
                or event.bot is not adapter.client
            ):
                return
            route = f"{platform_id}:{adapter.appid}:{group}"
            match = _ROUTE.fullmatch(route)
            if not match or match[1] != platform_id or route in self._excluded:
                return
            async with self._lock:
                routes = await self._load()
                if route not in routes:
                    await self.plugin.put_kv_data(_KEY, sorted(routes | {route}))
                    routes.add(route)
        except Exception as exc:
            self.plugin.logger.warning("Qbot 保存群场景失败 (%s)。", type(exc).__name__)

    async def restore(self) -> None:
        """Restore on plugin reload and whenever a platform becomes available."""
        async with self._lock:
            try:
                routes = await self._load()
            except Exception as exc:
                self.plugin.logger.warning("Qbot 读取群场景失败 (%s)。", type(exc).__name__)
                return

            for route in routes:
                platform_id, appid, group = route.rsplit(":", 2)
                try:
                    adapter = self.plugin.context.get_platform_inst(platform_id)
                    if (
                        adapter is None
                        or adapter.meta().name not in _QQ
                        or not adapter.appid
                        or str(adapter.appid) != appid
                    ):
                        continue
                    # Adapter-specific in AstrBot 4.30.5. Never edit its private cache.
                    remember = adapter.remember_session_scene
                    if iscoroutinefunction(remember):
                        raise TypeError("Expected a synchronous QQ adapter")
                    remember(group, "group")
                except Exception as exc:
                    self.plugin.logger.warning(
                        "Qbot 恢复群场景失败，请检查 QQ 适配器 (%s)。", type(exc).__name__
                    )
