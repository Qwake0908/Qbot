"""Per-session command markers and conservative matching for unmarked history."""

import asyncio
import hashlib
import re
from collections import OrderedDict


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _scope(event) -> str:
    return _digest(f"{event.get_platform_id()}\0{event.unified_msg_origin}")


def _key(event) -> str:
    return "command_ids_v1_" + _scope(event)


def _limit(settings: dict) -> int:
    try:
        return max(1, int(settings.get("group_message_history_max_cnt", 700)))
    except (TypeError, ValueError):
        return 700


def registered_commands(event, config) -> set[str]:
    # Use the same activated handlers as the wake stage. The dashboard's
    # list_commands() also reapplies saved configs to the live filters.
    from astrbot.core.star.filter.command import CommandFilter
    from astrbot.core.star.filter.command_group import CommandGroupFilter
    from astrbot.core.star.star_handler import EventType, star_handlers_registry

    handlers = star_handlers_registry.get_handlers_by_event_type(
        EventType.AdapterMessageEvent, plugins_name=event.plugins_name
    )
    prefixes = {"/", *(p for p in config.get("wake_prefix", []) if p)}
    return {
        prefix + name
        for handler in handlers
        for rule in handler.event_filters
        if isinstance(rule, (CommandFilter, CommandGroupFilter))
        for name in rule.get_complete_command_names()
        if name and " " not in name
        for prefix in prefixes
    }


def is_command(text: str, names: set[str]) -> bool:
    text = text.strip()
    if not text:
        return False
    return bool(re.match(r"^@记住\s*[:：]", text)) or text.split(maxsplit=1)[0] in names or is_menu(text)


def is_menu(text: str) -> bool:
    return text.startswith("Qbot · ") and "/帮助 指令" in text and "/状态 配置" in text


class CommandIndex:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()
        # Some adapters do not return sent message IDs. Keep only recent
        # session-scoped digests in memory for recognizing quoted command output.
        self.replies: OrderedDict[tuple[str, str], None] = OrderedDict()

    async def remember(self, event) -> None:
        if not event.get_extra("handlers_parsed_params"):
            return
        row = event.get_extra("_current_platform_message_history_id")
        if not isinstance(row, int) or row <= 0:
            return
        config = self.plugin.context.get_config(umo=event.unified_msg_origin)
        limit = _limit(config.get("provider_ltm_settings", {}))
        async with self.lock:
            key = _key(event)
            ids = set(await self.plugin.get_kv_data(key, []))
            ids.add(row)
            await self.plugin.put_kv_data(key, sorted(ids)[-limit:])

    async def retained(self, event, records) -> set[int]:
        # Native get() returns the entire retained window before pagination.
        async with self.lock:
            key = _key(event)
            ids = set(await self.plugin.get_kv_data(key, []))
            if records and ids:
                oldest = min(record.id for record in records)
                recent = {row for row in ids if row >= oldest}
                if recent != ids:
                    await self.plugin.put_kv_data(key, sorted(recent))
                ids = recent
            return ids

    def remember_reply(self, event) -> None:
        if not event.get_extra("handlers_parsed_params"):
            return
        result = event.get_result()
        text = result.get_plain_text().strip() if result else ""
        if text:
            key = (_scope(event), _digest(text))
            self.replies[key] = None
            self.replies.move_to_end(key)
            if len(self.replies) > 700:
                self.replies.popitem(last=False)

    def is_reply(self, event, text: str) -> bool:
        text = text.strip()
        return is_menu(text) or (_scope(event), _digest(text)) in self.replies

    def filter_quotes(self, event, req) -> None:
        quotes = []
        for part in req.extra_user_content_parts or ():
            text = getattr(part, "text", "")
            if text and text.startswith("<Quoted Message>\n"):
                quotes.append(part)
        if not quotes:
            return
        try:
            config = self.plugin.context.get_config(umo=event.unified_msg_origin)
            names = registered_commands(event, config)
            for part in quotes:
                text = part.text.removeprefix("<Quoted Message>\n").removesuffix(
                    "\n</Quoted Message>"
                )
                text = re.sub(r"^\([^\n]*?\): ", "", text)
                if is_command(text, names) or self.is_reply(event, text):
                    req.extra_user_content_parts.remove(part)
        except Exception as exc:
            self.plugin.logger.warning("跳过无法核验的消息引用（%s）", type(exc).__name__)
            req.extra_user_content_parts = [
                part for part in req.extra_user_content_parts if part not in quotes
            ]
