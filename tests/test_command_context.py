"""Synthetic history through AstrBot's own group tool and executor."""

import asyncio
import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class CommandContextTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.entry = importlib.import_module(f"{root.name}.main")
        from astrbot.api import ToolSet
        from astrbot.core.astr_agent_runtime.tools.message_tools import GetGroupMessageHistoryTool

        self.services = Mock(spec=self.entry.Context)
        self.services.message_history_manager = Mock()
        self.settings = dict(group_message_history_enable=True, group_message_history_max_cnt=700)
        self.services.get_config.return_value = dict(provider_ltm_settings=self.settings)
        self.rows = []
        self.read = self.services.message_history_manager.get = AsyncMock(return_value=self.rows)
        self.native = GetGroupMessageHistoryTool()
        self.tools = ToolSet(tools=[self.native])
        self.storage = {}
        self.plugin = self.new_plugin()
        self.group = self.event()
        from astrbot.core.star.filter.command import CommandFilter
        from astrbot.core.star.star_handler import star_handlers_registry

        self.registry = self.enterContext(patch.object(
            star_handlers_registry,
            "get_handlers_by_event_type",
            return_value=[
                SimpleNamespace(event_filters=[CommandFilter("帮助", alias={"qhelp"})]),
                SimpleNamespace(event_filters=[CommandFilter("model")]),
            ],
        ))

    def new_plugin(self):
        plugin = self.entry.QbotPlugin(self.services)
        plugin.get_kv_data = AsyncMock(side_effect=self.storage.get)
        plugin.put_kv_data = AsyncMock(side_effect=self.storage.__setitem__)
        plugin.logger = Mock()
        return plugin

    def event(self, group="group", platform="demo"):
        from astrbot.api.platform import (
            AstrBotMessage, AstrMessageEvent, MessageMember, MessageType, PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.sender = MessageMember(user_id="member", nickname="demo")
        msg.message = []
        return AstrMessageEvent(
            "问题", msg, PlatformMetadata("qq_official", "demo", platform), group or "dm"
        )

    def add(self, row, text, *, sender="Alice", role="user", quote=None):
        from astrbot.core.db.po import PlatformMessageHistory

        parts = [{"type": "plain", "text": text}]
        if quote:
            parts.insert(0, {"type": "reply", "text": quote, "sender_name": "bot"})
        self.rows.append(PlatformMessageHistory(
            id=row, platform_id="demo", user_id=self.group.unified_msg_origin,
            sender_id=sender, sender_name=sender, content={"type": role, "message": parts},
        ))

    async def request(self, event, tools=None, parts=None):
        from astrbot.api.provider import ProviderRequest

        req = ProviderRequest(func_tool=tools or self.tools, extra_user_content_parts=parts or [])
        await self.plugin.filter_command_context(event, req)
        return req

    async def invoke(self, event=None, **kwargs):
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

        event = event or self.group
        req = await self.request(event)
        ctx = AgentContextWrapper(context=AstrAgentContext(self.services, event))
        tool = req.func_tool.get_tool(self.native.name)
        result, = [r async for r in FunctionToolExecutor.execute(tool, ctx, **kwargs)]
        return result.content[0].text

    async def mark(self, row):
        event = self.event()
        event.set_extra("handlers_parsed_params", {"demo.handler": {}})
        event.set_extra("_current_platform_message_history_id", row)
        await self.plugin.mark_group_command(event)

    async def test_native_pagination_search_and_current_message(self):
        for i, text in enumerate(["较早", "/帮助", "保留甲", "/qhelp", "保留乙", "/model 1", "当前"], 1):
            self.add(i, text, sender="Bob" if i == 5 else "Alice")
        self.group.set_extra("_current_platform_message_history_id", 7)
        page = await self.invoke(limit=2)
        self.assertIn("保留甲", page)
        self.assertIn("保留乙", page)
        self.assertIn("next_before_id=3", page)
        self.assertNotIn("当前", page)
        self.assertNotIn("/model", page)
        self.assertNotIn("/qhelp", page)
        older = await self.invoke(before_id=3)
        self.assertIn("较早", older)
        self.assertIn("has_more=false", older)
        self.assertNotIn("/帮助", older)
        filtered = await self.invoke(sender="alice", keyword="保留")
        self.assertIn("保留甲", filtered)
        self.assertNotIn("较早", filtered)
        self.assertNotIn("保留乙", filtered)
        self.read.assert_awaited_with(platform_id="demo", user_id=self.group.unified_msg_origin, page_size=700)

    async def test_history_preview_expand_and_filter(self):
        body = "长" * 430 + '重点,"原文"\n下一行' + "文" * 240
        self.add(1, "来问问题" * 70)
        self.add(2, body, role="bot")
        self.add(3, "/帮助")
        self.add(4, "当前")
        self.group.set_extra("_current_platform_message_history_id", 4)
        page = await self.invoke()
        self.assertIn("来问问题" * 70, page)
        self.assertIn("message_id=2", page)
        self.assertNotIn("长" * 161, page)
        self.assertNotIn("重点", page)
        self.assertIn("重点", await self.invoke(keyword="重点"))
        self.assertNotIn("来问问题", await self.invoke(role="bot"))
        self.assertNotIn("长长", await self.invoke(role="user"))
        full = await self.invoke(message_id=2)
        self.assertIn("长" * 430, full)
        self.assertIn("下一行" + "文" * 240, full)
        self.assertNotIn("来问问题", full)
        self.assertEqual(self.rows[1].content["message"][0]["text"], body)
        for row_id in (3, 4, 5, -1, True, 2.0):
            result = await self.invoke(message_id=row_id)
            self.assertNotIn("长长", result)
            self.assertNotIn("/帮助", result)
            self.assertNotIn("当前", result)
        self.settings["group_message_history_enable"] = False
        self.assertIn("disabled", await self.invoke(message_id=2))

    async def test_empty_history_search_preserves_native_footer(self):
        self.add(1, "普通发言")
        result = await self.invoke(keyword="无关联的查询")
        self.assertTrue(result.startswith("id,time,role,sender,text\nhas_more=false"))
        self.assertIn("notice=", result)
        self.assertNotIn("普通发言", result)

    async def test_history_deduplication_is_local_to_one_request(self):
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext

        self.add(1, "较早")
        self.add(2, "测试同文")
        self.add(3, "测试同文")
        req = await self.request(self.group)
        ctx = AgentContextWrapper(context=AstrAgentContext(self.services, self.group))
        tool = req.func_tool.get_tool(self.native.name)
        self.assertIn("message_id", tool.parameters["properties"])
        self.assertNotIn("message_id", self.native.parameters["properties"])
        first, second = await asyncio.gather(
            tool.call(ctx, limit=2), tool.call(ctx, limit=2)
        )
        self.assertEqual((first + second).count("测试同文"), 2)
        self.assertIn("next_before_id=2", first)
        self.assertIn("next_before_id=2", second)
        self.assertIn("较早", await tool.call(ctx, before_id=2))
        self.assertIn("测试同文", await tool.call(ctx, message_id=2))
        self.assertIn("测试同文", await self.invoke())
        other = AgentContextWrapper(context=AstrAgentContext(self.services, self.event("other")))
        self.assertNotIn("测试同文", await tool.call(other, message_id=2))
        self.assertNotIn("测试同文", await tool.call(ctx, message_id=1))

    async def test_markers_persist_per_group_and_platform(self):
        self.add(1, "旧别名")
        await self.mark(1)
        self.plugin = self.new_plugin()
        self.assertNotIn("旧别名", await self.invoke())
        self.assertIn("旧别名", await self.invoke(self.event("other")))
        self.assertIn("旧别名", await self.invoke(self.event(platform="other")))
        self.assertEqual(list(self.storage.values()), [[1]])

    async def test_marker_pruning_and_concurrent_updates(self):
        self.settings["group_message_history_max_cnt"] = 3
        await asyncio.gather(*(self.mark(i) for i in [4, 2, 3, 1]))
        self.assertEqual(list(self.storage.values()), [[2, 3, 4]])
        self.add(4, "指令")
        await self.invoke()
        self.assertEqual(list(self.storage.values()), [[4]])

    async def test_ordinary_chat_and_unknown_commands_survive(self):
        examples = ["怎么使用 /model 指令？", "/models", "/abc", "/off", "a,b\n/帮助"]
        for i, text in enumerate(examples, 1):
            self.add(i, text)
        self.add(7, "/model 指令说明", role="bot")
        self.add(8, "带引用", quote="普通文字")
        result = await self.invoke()
        for text in [*examples, "/model 指令说明", "普通文字"]:
            self.assertIn(text, result)

    async def test_quoted_commands_and_menu_leave_question_intact(self):
        from astrbot.core.agent.message import TextPart

        menu = "Qbot · 管理员 · 群聊\n/帮助 指令  /状态 配置"
        self.add(1, "新问题", quote=menu)
        self.add(2, "后续讨论", quote="/model 2")
        result = await self.invoke()
        self.assertIn("新问题", result)
        self.assertIn("后续讨论", result)
        self.assertNotIn("管理员", result)
        self.assertNotIn("/model", result)
        self.assertEqual(self.rows[0].content["message"][0]["text"], menu)
        parts = [TextPart(text=f"<Quoted Message>\n(bot): {text}\n</Quoted Message>")
                 for text in (menu, "/qhelp", "普通引用")]
        req = await self.request(self.group, parts=parts)
        self.assertEqual(len(req.extra_user_content_parts), 1)
        self.assertIn("普通引用", req.extra_user_content_parts[0].text)

    async def test_recent_reply_fingerprints_are_scoped(self):
        self.group.set_extra("handlers_parsed_params", {"demo.handler": {}})
        self.group.set_result(self.group.plain_result("合成状态页"))
        await self.plugin.mark_command_reply(self.group)
        self.add(1, "提问", quote="合成状态页")
        self.add(2, "合成状态页", role="bot")
        self.assertNotIn("合成状态页", await self.invoke())
        self.assertIn("合成状态页", await self.invoke(self.event("other")))

    async def test_disabled_private_and_missing_tool(self):
        from astrbot.api import ToolSet

        self.assertIs((await self.request(self.event(None))).func_tool, self.tools)
        req = await self.request(self.group)
        self.assertIsNot(req.func_tool, self.tools)
        self.assertIs(self.tools.get_tool(self.native.name), self.native)
        empty = self.entry.ProviderRequest(func_tool=ToolSet())
        await self.plugin.filter_command_context(self.group, empty)
        self.assertFalse(empty.func_tool.tools)
        self.plugin.config["exclude_commands_from_context"] = False
        self.assertIs((await self.request(self.group)).func_tool, self.tools)
        await self.mark(1)
        self.assertFalse(self.storage)
        self.add(1, "/帮助")
        self.assertIn("/帮助", await self.invoke())

    async def test_filter_failure_never_exposes_raw_history(self):
        self.add(1, "private-synthetic")
        self.registry.side_effect = RuntimeError("private-synthetic")
        result = await self.invoke()
        self.assertIn("error:", result)
        self.assertNotIn("private-synthetic", result)
        self.assertNotIn("private-synthetic", str(self.plugin.logger.mock_calls))
        self.assertFalse(self.group.is_stopped())

    async def test_native_persistence_marks_id_without_editing_original(self):
        from astrbot.api.message_components import Plain
        from astrbot.builtin_stars.astrbot.main import Main
        from astrbot.core.db.po import PlatformMessageHistory
        from astrbot.core.platform_message_history_mgr import PlatformMessageHistoryManager

        event = self.event()
        event.message_obj.message = [Plain("/retired")]
        event.set_extra("handlers_parsed_params", {"plugin.retired": {}})
        db = Mock()
        db.insert_platform_message_history = AsyncMock(
            return_value=PlatformMessageHistory(id=43)
        )
        builtin = SimpleNamespace(context=self.services)
        manager = PlatformMessageHistoryManager(db)
        with patch.object(self.services, "message_history_manager", manager):
            await Main.persist_group_message(builtin, event)
            await self.plugin.mark_group_command(event)
        content = db.insert_platform_message_history.await_args.kwargs["content"]
        self.assertEqual(content["message"][0]["text"], "/retired")
        self.assertEqual(list(self.storage.values()), [[43]])
        self.add(43, "/retired")
        self.assertNotIn("/retired", await self.invoke())

    async def test_native_disabled_group_history_and_private_quotes(self):
        from astrbot.core.agent.message import TextPart

        self.settings["group_message_history_enable"] = False
        self.assertIn("disabled", await self.invoke())
        self.read.assert_not_awaited()
        event = self.event(None)
        part = TextPart(text="<Quoted Message>\n/qhelp\n</Quoted Message>")
        req = await self.request(event, parts=[part])
        self.assertEqual(req.extra_user_content_parts, [])
        self.plugin.config["exclude_commands_from_context"] = False
        req = await self.request(event, parts=[part])
        self.assertEqual(req.extra_user_content_parts, [part])
