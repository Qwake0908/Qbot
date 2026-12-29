"""Non-destructive operations on the native CIDs owned by one role and UMO."""

import asyncio
import json
import re

from ..roles.conversations import (
    _key,
    _owner,
    _receipt,
    _slot,
    free_name,
    speaker,
    story_names,
    story_scope,
)
from ..roles.persona import resolve_role
from .compression import compact, needs_compaction, rewind
from .journal import Journal, JournalData, Point
from .memory import StoryError
from .worldbook import visible_messages


def label(name):
    if not re.fullmatch(r"[\w-]{1,24}", name) or name.isdecimal():
        raise StoryError("名称使用 1 至 24 个汉字、字母、数字、下划线或短横线，不能是纯数字。")
    return name


def number(value: str, maximum=10000):
    if value.isascii() and value.isdecimal() and len(value) <= 6 and 1 <= int(value) <= maximum:
        return int(value)
    raise StoryError("数字超出范围。")


def history_of(conversation):
    messages = json.loads(conversation.history or "[]")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("Invalid conversation history")
    return messages


class StorySession:
    """Caller holds RoleSessions.lock. Recheck authorization across host/provider awaits."""

    def __init__(self, plugin, event, role, *, command=True):
        self.plugin, self.event, self.role = plugin, event, role
        self.command = command
        self.admin_required = False
        self.manager = plugin.context.conversations
        self.origin = event.unified_msg_origin
        self.audience = plugin.permissions.audience(event)
        self.sender = event.get_sender_id()
        self.owner = _owner(event)
        self.slot, self.key = _slot(role), _key(self.origin)
        self.receipt = _receipt(event) if command else ""
        self.store = Journal(plugin.data_dir)

    async def check(self):
        selected = await self.plugin.roles.selected(self.event)
        current = await asyncio.to_thread(
            resolve_role, self.plugin.data_dir, selected, audience=self.audience, strict=True
        )
        if (
            self.owner != _owner(self.event)
            or self.sender != self.event.get_sender_id()
            or self.audience != self.plugin.permissions.audience(self.event)
            or (
                self.command
                and not self.plugin.permissions.can_manage_tavern(
                    self.event, admin=self.admin_required
                )
            )
            or getattr(self.event, "source", None) is not None
            or self.event.event_kind != "message"
            or current != self.role
        ):
            raise PermissionError
        self.plugin._check_provider(current)

    async def open(self):
        if not self.role or not self.role.tavern:
            raise StoryError("请先用 /切换角色 选择酒馆角色卡。")
        await self.check()
        self.state = await self.plugin.get_kv_data(self.key, None)
        self.cid = await self.manager.get_curr_conversation_id(self.origin)
        if (
            not self.cid
            or not self.state
            or self.state.get("owner", self.owner) != self.owner
            or (self.state["active"] != self.slot or self.state["links"].get(self.slot) != self.cid)
        ):
            raise StoryError("当前对话未与此角色绑定，请重新切换角色。")
        self.names = story_names(self.state, self.slot)
        self.scope = story_scope(self.event, self.role, self.cid)
        self.history = history_of(await self.conversation(self.cid))
        self.data = await asyncio.to_thread(self.store.read, self.scope, self.receipt)
        if not self.history and self.data.has_timeline():
            self.data.reset_context()
        self.at = self.data.offset + len(visible_messages(self.history))
        if self.receipt and self.receipt in self.state.get("receipts", []):
            raise StoryError("这条指令已处理，未重复执行。")
        return self

    async def conversation(self, cid):
        if cid not in self.names:
            raise StoryError("本角色没有这个剧情。")
        conv = await self.manager.get_conversation(self.origin, cid)
        if not conv or conv.user_id != self.origin or conv.cid != cid:
            raise StoryError("原生对话不存在或无法访问。")
        return conv

    def find(self, name):
        for index, (cid, title) in enumerate(self.names.items(), 1):
            if name in (str(index), title):
                return cid
        raise StoryError("没有此剧情。可用 /剧情 列表 查看。")

    async def authorize(self, *, history=False):
        await self.check()
        if not await self.plugin.chats.current(self.event, self.role, self.cid):
            raise PermissionError
        if history and history_of(await self.conversation(self.cid)) != self.history:
            raise StoryError("对话已更新，请重试。")

    async def commit(self):
        await self.authorize(history=True)
        await asyncio.to_thread(self.store.commit, self.scope, self.data, self.receipt)

    async def save(self, name):
        await self.authorize(history=True)
        await asyncio.to_thread(
            self.store.save_point, self.scope, self.history, label(name), self.receipt
        )
        return f"已存档「{name}」。"

    async def _bind(self, target, names):
        receipts = self.state.get("receipts", [])
        if self.receipt:
            receipts = [*receipts[-63:], self.receipt]
        updated = dict(
            self.state,
            owner=self.owner,
            links={**self.state["links"], self.slot: target},
            stories={**self.state.get("stories", {}), self.slot: names},
            receipts=receipts,
        )
        if target != self.cid:
            updated["undo"] = {**self.state.get("undo", {}), self.slot: self.cid}
        await self.check()
        if (
            await self.manager.get_curr_conversation_id(self.origin) != target
            or await self.plugin.get_kv_data(self.key, None) != self.state
        ):
            raise StoryError("对话已切换，请重试。")
        try:
            await self.plugin.put_kv_data(self.key, updated)
        except BaseException:
            # A host may durably write before reporting a failed acknowledgement.
            if await self.plugin.get_kv_data(self.key, None) == updated:
                await self.plugin.put_kv_data(self.key, self.state)
            raise

    async def rename(self, title):
        if label(title) in self.names.values():
            raise StoryError("剧情名称已存在。")
        await self.authorize()
        await self._bind(self.cid, {**self.names, self.cid: title})
        return f"已命名为「{title}」。"

    async def change(self, *, target=None, point=None, title=""):
        if target == self.cid:
            return "已经在这个剧情中。"
        names = dict(self.names)
        if target:
            await self.conversation(target)
        elif not point or label(title) in names.values():
            raise StoryError("剧情名称已存在。")
        await self.authorize(history=True)
        fresh = target is None
        created = installed = False
        try:
            if fresh:
                target = await self.manager.new_conversation(
                    self.origin, self.event.get_platform_id(), content=point.history, title=title
                )
                if not target or target in names:
                    raise ValueError("Invalid new conversation")
                created = True
                names[target] = title
                scope = story_scope(self.event, self.role, target)
                await asyncio.to_thread(self.store.install, scope, point)
                installed = True
            else:
                await self.manager.switch_conversation(self.origin, target)
            await self._bind(target, names)
        except BaseException:
            try:
                await self.manager.switch_conversation(self.origin, self.cid)
                if created:
                    await self.manager.delete_conversation(self.origin, target)
            finally:
                if installed:
                    await asyncio.to_thread(self.store.discard, scope)
            raise
        self.plugin.chats.pin(self.event, target)
        self.bound_scope = story_scope(self.event, self.role, target)
        self.event.set_extra("_clean_group_context_session", True)
        return f"已切到「{names[target]}」，/剧情 撤销 可返回。"

    async def new(self, name, index=""):
        card = self.role.tavern
        group = bool(self.event.get_group_id())
        options = card.openings(group)
        greeting = ""
        if options or index:
            n = number(index or "1", len(options))
            greeting = card.greeting(n, speaker(self.event), group)
        history = [{"role": "assistant", "content": greeting}] if greeting else []
        data = JournalData(options=dict(self.data.options))
        result = await self.change(point=Point(history, data), title=label(name))
        return greeting or result

    async def restore(self, name):
        point = await asyncio.to_thread(self.store.load, self.scope, label(name))
        return await self.change(point=point, title=free_name(self.names, "读档"))

    async def branch(self, name: str, turns=0):
        point = await asyncio.to_thread(self.store.capture, self.scope, self.history)
        if turns:
            rewind(point, turns)
        return await self.change(
            point=point, title=label(name) if name else free_name(self.names, "回退")
        )

    async def compress(self, *, automatic=False):
        profile = self.role.profile
        if automatic and not await asyncio.to_thread(needs_compaction, self.history, profile):
            return ""
        point = await asyncio.to_thread(self.store.capture, self.scope, self.history)
        method = await compact(point, profile, self.plugin.context)
        result = await self.change(point=point, title=free_name(self.names, "整理"))
        return f"{method}，保留最近 {profile.keep_turns} 轮。{result}"

    async def undo(self):
        target = self.state.get("undo", {}).get(self.slot)
        if not target:
            raise StoryError("没有可撤销的剧情切换。")
        return await self.change(target=target)
