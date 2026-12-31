"""Exercise the actual command registry, QQ parser and plugin config offline."""

import asyncio
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ADMIN = "AA" * 16
USER = "B3" * 16
OTHER = "C4" * 16
BOT = "D5" * 16
GROUP = "E6" * 16


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class PermissionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.entry = importlib.import_module(f"{root.name}.main")
        self.policy = importlib.import_module(f"{root.name}.qbot.permissions")

        from astrbot.api import AstrBotConfig
        from astrbot.api.star import Context
        from astrbot.core.star.filter.command import CommandFilter
        from astrbot.core.star.star_handler import star_handlers_registry

        self.path = Path(tmp) / "plugin.json"
        self.schema = json.loads((root / "_conf_schema.json").read_text())
        self.config = AstrBotConfig(str(self.path), schema=self.schema)
        self.config.save_config({"excluded_qq_groups": ["demo:123:group"]})
        self.plugin = self.entry.QbotPlugin(Mock(spec=Context), self.config)
        self.gateway = self.enterContext(patch(
            f"{root.name}.qbot.chat.effort_catalog._download",
            return_value={
                "minimax-cn/DeepSeek-Flash": ("low", "high", "max"),
                "codex/gpt-6.2-sol": ("high", "xhigh"),
                "codex/gpt-6.3-astra": ("high", "xhigh"),
                "openai/gpt-6.3-astra": ("high", "xhigh"),
            },
        ))
        self.commands = {
            f.command_name: handler
            for handler in star_handlers_registry.get_handlers_by_module_name(
                self.entry.__name__
            )
            for f in handler.event_filters
            if isinstance(f, CommandFilter)
        }
        self.assertEqual(
            set(self.commands),
            {
                "帮助", "状态", "权限", "高级用户列表", "添加高级用户", "移除高级用户",
                "切换角色", "角色列表", "当前角色", "codex", "effort", "model", "长图样式", "生图模型",
                "reset", "酒馆",
            },
        )

    def event(self, text, *, sender=ADMIN, platform="demo", group=""):
        from astrbot.api.message_components import At, Plain
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.sender = MessageMember(user_id=sender, nickname="管理员")
        msg.self_id = BOT
        msg.group_id = group
        msg.message = [At(qq=BOT if group else "qq_official"), Plain(text)]
        event = AstrMessageEvent(
            text,
            msg,
            PlatformMetadata("qq_official", "demo", platform),
            group or sender,
        )
        event.role = "admin" if sender == ADMIN else "member"
        event.is_at_or_wake_command = True
        return event

    async def qq_group(self, body, mentions, *, webhook=False):
        from astrbot.api.platform import MessageType
        from astrbot.core.platform.sources.qqofficial import (
            qqofficial_platform_adapter as ws,
        )
        from astrbot.core.platform.sources.qqofficial_webhook import (
            qo_webhook_adapter as wh,
        )

        raw = ws.PatchedGroupMessage(
            Mock(),
            "event",
            {
                "id": "message",
                "author": {"member_openid": ADMIN},
                "group_openid": GROUP,
                "content": f"<@!{BOT}> /{body}",
                "mentions": [{"id": BOT, "is_you": True, "bot": True}, *mentions],
            },
        )
        msg = await ws.QQOfficialPlatformAdapter._parse_from_qqofficial(
            raw, MessageType.GROUP_MESSAGE
        )
        msg.group_id = msg.session_id = GROUP
        module, cls = (
            (wh, wh.QQOfficialWebhookPlatformAdapter)
            if webhook
            else (ws, ws.QQOfficialPlatformAdapter)
        )
        with patch.object(module, "botClient", return_value=Mock()):
            config = {
                "id": "demo",
                "appid": "123",
                "secret": "test-only",
                "enable_group_c2c": True,
                "enable_guild_direct_message": False,
            }
            event = cls(config, {}, asyncio.Queue()).create_event(msg)
        # WakingCheckStage removes the wake prefix before the command filter.
        self.assertTrue(event.get_message_str().startswith("/"))
        event.message_str = event.get_message_str()[1:].strip()
        event.is_at_or_wake_command = True
        event.role = "admin"
        return event

    async def invoke(self, event, *, bypass_filter=False, command=None):
        handler = self.commands[command or event.get_message_str().split()[0]]
        if not bypass_filter:
            self.assertTrue(all(f.filter(event, {}) for f in handler.event_filters))
        result = await getattr(self.plugin, handler.handler_name)(event)
        self.assertTrue(event.call_llm)
        return result.chain[0].text

    async def test_group_help_aliases_mark_original_message_and_reply(self):
        self.plugin.context.get_config.return_value = {}
        self.plugin.get_kv_data = AsyncMock(return_value=[])
        self.plugin.put_kv_data = AsyncMock()
        handler = self.commands["帮助"]
        for webhook in [False, True]:
            for alias in ["帮助", "qhelp"]:
                event = await self.qq_group(alias, [], webhook=webhook)
                text = await self.invoke(event, command="帮助")
                event.set_extra("handlers_parsed_params", {
                    handler.handler_full_name: event.get_extra("parsed_params")
                })
                event.set_extra("_current_platform_message_history_id", 17)
                await self.plugin.mark_group_command(event)
                self.assertEqual(self.plugin.put_kv_data.await_args.args[1], [17])
                event.set_result(event.plain_result(text))
                await self.plugin.mark_command_reply(event)
                self.assertIn("/帮助 指令", text)
                self.assertEqual(len(self.plugin.command_index.replies), 1)

    async def test_help_tracks_current_permissions_and_chat_scope(self):
        common = {"/生图模型", "/长图样式", "/权限", "/帮助", "/状态", "/当前角色", "/角色列表", "/sid"}
        settings = {"/model", "/effort"}
        switch = {"/切换角色"}
        management = {"/高级用户列表", "/添加高级用户", "/移除高级用户", "/provider"}
        restricted = settings | switch | management | {"/codex"}
        self.assertEqual(self.commands["帮助"].handler_name, "show_help")

        async def check(event, allowed):
            reply = await self.invoke(event, command="帮助")
            self.assertLessEqual(len(reply), 200)
            for name in common | allowed:
                self.assertIn(name, reply)
            for name in restricted - allowed:
                self.assertNotIn(name, reply)
            self.assertEqual(
                "/clear" in reply, not event.get_group_id() or "/model" in allowed
            )
            self.assertEqual("/长图样式 [名称或默认]" in reply, "/model" in allowed)
            self.assertEqual("/生图模型 [序号或名称]" in reply, "/model" in allowed)
            if "/codex" in allowed:
                self.assertIn("/codex 帮助", reply)

        private = self.event("帮助", sender=USER)
        group = self.event("帮助", sender=USER, group=GROUP)
        await check(private, set())
        await check(group, set())
        await self.invoke(self.event("添加高级用户 " + USER))
        await check(private, settings | switch)
        await check(group, settings)
        await check(self.event("帮助", sender=USER, platform="other"), set())
        await self.invoke(self.event("移除高级用户 " + USER))
        await check(private, set())
        await check(group, set())

        await check(self.event("帮助"), restricted)
        for webhook in (False, True):
            for name in ("帮助", "qhelp"):
                event = await self.qq_group(name, [], webhook=webhook)
                await check(event, management | settings | switch)

        for field in ("get_sender_id", "get_platform_id", "get_session_id"):
            event = self.event("帮助")
            with patch.object(event, field, return_value=""):
                reply = await self.invoke(event)
                self.assertTrue(reply.strip())
                self.assertLessEqual(len(reply), 200)
                for name in restricted:
                    self.assertNotIn(name, reply)

    def native_reset(self):
        from astrbot.builtin_stars.builtin_commands.main import Main
        from astrbot.core.star.star import StarMetadata

        context = self.plugin.context
        context.get_config.return_value = {"agent": {"runtime": "astrbot"}}
        context.get_locale.return_value = "zh-CN"
        context.conversation_manager = Mock(
            get_curr_conversation_id=AsyncMock(return_value="current"),
            update_conversation=AsyncMock(),
        )
        context.get_registered_star.return_value = StarMetadata(
            name="builtin_commands", reserved=True, star_cls=Main(context),
            star_handler_full_names=["builtin_reset"],
        )
        return context.conversation_manager

    async def test_reset_alias_uses_native_qq_session_once(self):
        from astrbot.core.utils.active_event_registry import active_event_registry

        conversations = self.native_reset()
        stop = self.enterContext(patch.object(active_event_registry, "stop_all"))
        for webhook in (False, True):
            for name in ("clear", "reset"):
                event = await self.qq_group(name, [], webhook=webhook)
                event.set_extra("handlers_parsed_params", {
                    self.commands["reset"].handler_full_name: {}
                })
                reply = await self.invoke(event, command="reset")
                self.assertIn("上下文已清空", reply)
                self.assertFalse(event.get_result().use_t2i_)
                self.assertTrue(event.get_extra("_clean_group_context_session"))
                umo = event.unified_msg_origin
                stop.assert_called_once_with(umo, exclude=event)
                conversations.get_curr_conversation_id.assert_awaited_once_with(umo)
                conversations.update_conversation.assert_awaited_once_with(
                    umo, "current", history=[]
                )
                conversations.reset_mock()
                stop.reset_mock()
        # With both entries enabled on first install the built-in command runs itself.
        duplicate = self.event("reset", group=GROUP)
        duplicate.set_extra("handlers_parsed_params", {"builtin_reset": {}})
        self.assertIsNone(await self.plugin.reset_context(duplicate))
        stop.assert_not_called()
        conversations.update_conversation.assert_not_awaited()

    async def test_reset_permissions_scope_and_revocation(self):
        conversations = self.native_reset()
        group = self.event("clear", sender=USER, group=GROUP)
        self.assertIn("仅限高级用户", await self.invoke(group, command="reset"))
        self.assertIn("已添加", await self.invoke(self.event("添加高级用户 " + USER)))
        isolated = self.event("clear", sender=OTHER, group=GROUP)
        isolated.set_extra("_session_isolated", True)
        isolated.session_id = f"{OTHER}_{GROUP}"
        for event in (
            group,
            self.event("reset", sender=USER, group="another"),
            self.event("reset", sender=OTHER),
            self.event("clear", sender=OTHER, platform="another"),
            isolated,
        ):
            self.assertIn("已清空", await self.invoke(event, command="reset"))
            conversations.update_conversation.assert_awaited_once_with(
                event.unified_msg_origin, "current", history=[]
            )
            conversations.reset_mock()
        other = self.event("reset", sender=USER, group=GROUP, platform="another")
        self.assertIn("仅限高级用户", await self.invoke(other))
        await self.invoke(self.event("移除高级用户 " + USER))
        for name in ("reset", "clear"):
            revoked = self.event(name, sender=USER, group=GROUP)
            self.assertIn("仅限高级用户", await self.invoke(revoked, command="reset"))
        conversations.update_conversation.assert_not_awaited()

    async def test_reset_rejects_ambiguous_or_untrusted_requests(self):
        event = self.event("clear 另一个群", group=GROUP)
        self.assertIn("不带参数", await self.invoke(event, command="reset"))
        for attr in ("get_group_id", "get_platform_id", "get_sender_id", "get_session_id"):
            event = self.event("reset", group=GROUP)
            with patch.object(event, attr, return_value=""):
                self.assertIn("无法清空", await self.invoke(event))
        background = self.event("reset")
        background.source = "cron"
        untrusted = self.event("clear")
        untrusted.set_extra("_api_key_allow_admin_role", False)
        different = self.event("reset", group=GROUP)
        different.session_id = "another"
        private = self.event("clear")
        private.session_id = OTHER
        foreign = self.event("reset", group=GROUP)
        foreign.session.platform_id = "another"
        missing = self.event("clear")
        missing.message_obj.type = None
        for event in (background, untrusted, different, private, foreign, missing):
            self.assertIn("无法清空", await self.invoke(event, command="reset"))
        self.plugin.context.get_registered_star.assert_not_called()

    async def test_reset_unavailable_or_failed_never_reports_success(self):
        context = self.plugin.context
        context.get_registered_star.return_value = None
        self.assertIn("未清空", await self.invoke(self.event("reset")))
        conversations = self.native_reset()
        conversations.update_conversation.side_effect = RuntimeError("private detail")
        event = self.event("clear")
        text = await self.invoke(event, command="reset")
        self.assertIn("无法确认", text)
        self.assertNotIn("private detail", text)
        self.assertFalse(event.get_extra("_clean_group_context_session"))

    async def test_qq_theme_scope_reset_and_revocation(self):
        saved = {}
        self.plugin.get_kv_data = AsyncMock(side_effect=saved.get)
        self.plugin.put_kv_data = AsyncMock(side_effect=saved.__setitem__)
        self.plugin.delete_kv_data = AsyncMock(side_effect=saved.pop)
        self.assertEqual(self.schema["qq_card_theme"]["options"], ["白瓷蓝", "朱墨笺", "松间手记", "公文版"])
        for group in ("", GROUP):
            query = self.event("长图样式", sender=USER, group=group)
            choose = self.event("长图样式 白瓷蓝", sender=USER, group=group)
            reset = self.event("长图样式 默认", sender=USER, group=group)
            self.assertIn("跟随默认", await self.invoke(query))
            self.assertIn("仅高级用户", await self.invoke(choose))
            await self.invoke(self.event("添加高级用户 " + USER))
            self.assertIn("固定为白瓷蓝", await self.invoke(choose))
            self.assertIn("固定", await self.invoke(query))
            self.assertEqual(list(saved.values()), ["白瓷蓝"])
            for other in (
                self.event("长图样式", sender=USER, platform="other", group=group),
                self.event("长图样式", sender=USER, group=OTHER if group else GROUP),
                self.event("长图样式", sender=OTHER),
            ):
                self.assertIn("跟随默认", await self.invoke(other))
            if group:
                for webhook in (False, True):
                    other = await self.qq_group("长图样式", [], webhook=webhook)
                    self.assertIn("固定", await self.invoke(other))
            await self.invoke(self.event("移除高级用户 " + USER))
            self.assertIn("仅高级用户", await self.invoke(reset))
            self.assertIn("固定", await self.invoke(query))
            reset.role = "admin"
            self.assertIn("已跟随默认", await self.invoke(reset))
            self.assertFalse(saved)

    async def test_qq_theme_names_and_retired_preferences(self):
        cards = self.plugin.qq_replies.themes
        expected = ["白瓷蓝", "朱墨笺", "松间手记", "公文版"]
        self.assertEqual(cards.default, "朱墨笺")
        self.assertEqual(self.schema["qq_card_theme"]["default"], cards.default)
        self.assertEqual(type(cards)(self.plugin, "paper").default, "朱墨笺")
        self.plugin.get_kv_data = AsyncMock(return_value="paper")
        self.plugin.put_kv_data = AsyncMock()
        text = await self.invoke(self.event("长图样式"))
        self.assertIn("朱墨笺（跟随默认）", text)
        self.assertIn("、".join(expected), text)
        self.assertNotIn("书卷", text)
        for name in expected:
            result = await self.invoke(self.event("长图样式 " + name))
            self.assertIn("固定为" + name, result)
            self.assertEqual(self.plugin.put_kv_data.await_args.args[1], name)
            self.plugin.get_kv_data.return_value = name
            self.assertIn(name + "（固定）", await self.invoke(self.event("长图样式")))

    async def test_qq_theme_invalid_or_untrusted_commands(self):
        self.plugin.put_kv_data = AsyncMock()
        self.plugin.delete_kv_data = AsyncMock()
        for name in ("jade", "夜航", "书卷", "paper", "书卷 默认", "01", "2", "05", "10", "../unknown"):
            self.assertIn("可选样式", await self.invoke(self.event("长图样式 " + name)))
        for field in ("get_sender_id", "get_session_id", "get_platform_id", "get_group_id"):
            event = self.event("长图样式 白瓷蓝", group=GROUP)
            with patch.object(event, field, return_value=""):
                self.assertIn("无法核验", await self.invoke(event))
        event = self.event("长图样式 paper")
        event.source = "cron"
        self.assertIn("无法核验", await self.invoke(event))
        event = self.event("长图样式 默认")
        with patch.object(event, "get_platform_name", return_value="telegram"):
            self.assertIn("仅适用于 QQ", await self.invoke(event))
            event.message_str = "帮助"
            self.assertNotIn("长图样式", await self.invoke(event))
        self.plugin.put_kv_data.assert_not_awaited()
        self.plugin.delete_kv_data.assert_not_awaited()

    def magpie_provider(self, model):
        provider = Mock(spec=self.entry.Provider)
        provider.provider_config = {
            "provider_source_id": "magpie", "api_base": "https://gateway.invalid/v1",
        }
        provider.get_model.return_value = model
        provider.get_current_key.return_value = "example"
        return provider

    def status_setup(self):
        from astrbot.core.provider import func_tool_manager

        self.plugin.data_dir = self.path.parent
        self.plugin.get_kv_data = AsyncMock(return_value=None)
        self.plugin.put_kv_data = AsyncMock()
        ctx = self.plugin.context
        self.provider = self.magpie_provider("minimax-cn/DeepSeek-Flash")
        self.provider.provider_config["custom_extra_body"] = {"web_search_options": {}}
        ctx.get_using_provider_async.return_value = self.provider
        ctx.get_config.return_value = {
            "provider_ltm_settings": {"group_message_history_enable": True}
        }
        ctx.get_all_stars.return_value = []
        manager = func_tool_manager.FunctionToolManager()
        ctx.get_llm_tool_manager.return_value = manager
        self.enterContext(patch.object(func_tool_manager, "legacy_setting", AsyncMock(return_value={})))
        settings = self.enterContext(patch.object(func_tool_manager, "sp"))
        settings.get_async = AsyncMock(
            side_effect=lambda scope, origin, key, default:
            {"permission": "admin"} if key.endswith("/audit") else {}
        )
        for name in ("mcp__zhihu__hot_list", "audit", "disabled"):
            manager.func_list.append(self.entry.FunctionTool(
                name=name, description="private description", parameters={},
                active=name != "disabled", handler=AsyncMock(),
            ))
        return manager

    async def test_status_permissions_tools_and_qq_adapters(self):
        manager = self.status_setup()
        private = await self.invoke(self.event("状态", sender=USER))
        for expected in (
            "assistant", "长图样式 朱墨笺", "DeepSeek-Flash", "high", "联网搜索", "知乎热榜", "不可新建"
        ):
            self.assertIn(expected, private)
        for hidden in ("群历史", "disabled", "audit", "private description", USER):
            self.assertNotIn(hidden, private)
        self.assertLessEqual(len(private), 200)
        for webhook in (False, True):
            group = await self.qq_group("qstatus", [], webhook=webhook)
            reply = await self.invoke(group, command="状态")
            for expected in ("群历史检索", "audit", "定时任务"):
                self.assertIn(expected, reply)
            self.assertNotIn("不可新建", reply)
        for tool in manager.func_list:
            tool.handler.assert_not_called()
        self.plugin.put_kv_data.assert_not_awaited()
        self.provider.text_chat.assert_not_called()

    def image_setup(self):
        manager = self.status_setup()
        self.store = {}
        self.plugin.get_kv_data.side_effect = self.store.get
        self.plugin.put_kv_data.side_effect = self.store.__setitem__
        self.plugin.delete_kv_data = AsyncMock(side_effect=lambda key: self.store.pop(key, None))
        self.mag = importlib.import_module(f"{self.entry.__package__}.qbot.chat.magpie")
        self.models = ["codex/gpt-image-2", "minimax-cn/MiniMax-H3-Image",
                       "grok/grok-imagine-image-quality"]
        self.schema_model = {
            "type": "string", "enum": list(self.models),
            "description": "Image model (now codex/gpt-image-2).",
        }
        self.generate = self.entry.FunctionTool(
            name=self.mag.GENERATE, description="native",
            parameters={"type": "object", "properties": {"model": self.schema_model}},
            handler=AsyncMock(return_value="sent"),
        )
        manager.func_list.append(self.generate)
        return manager

    async def test_image_model_menu_permissions_and_group_adapters(self):
        self.image_setup()
        member = self.event("生图模型", sender=USER, group=GROUP)
        menu = await self.invoke(member)
        self.assertIn("1. GPT Image 2 ✓", menu)
        self.assertIn("2. MiniMax H3 Image", menu)
        self.assertIn("3. Grok Imagine", menu)
        self.assertNotIn("/生图模型", menu)
        self.assertLessEqual(len(menu), 200)
        choose = self.event("生图模型 gRoK", sender=USER, group=GROUP)
        self.assertIn("仅高级用户", await self.invoke(choose))
        await self.invoke(self.event("添加高级用户 " + USER))
        self.assertIn("本群默认使用 Grok", await self.invoke(choose))
        self.assertEqual(list(self.store.values()), [self.models[2]])
        self.assertRegex(next(iter(self.store)), r"^image_model_v1_[0-9a-f]{64}$")
        for webhook in (False, True):
            msg = await self.qq_group("生图模型", [], webhook=webhook)
            self.assertIn("Grok Imagine ✓", await self.invoke(msg))
            result = await self.plugin.image_model_command(msg)
            self.assertFalse(result.use_t2i_)
        status = await self.invoke(self.event("状态", sender=OTHER, group=GROUP))
        self.assertIn("生图模型 Grok Imagine", status)
        await self.invoke(self.event("移除高级用户 " + USER))
        reset = self.event("生图模型 默认", sender=USER, group=GROUP)
        self.assertIn("仅高级用户", await self.invoke(reset))
        self.assertIn("Grok Imagine ✓", await self.invoke(member))
        reset.role = "admin"
        self.assertIn("跟随", await self.invoke(reset))
        self.assertFalse(self.store)
        self.generate.handler.assert_not_called()
        self.provider.text_chat.assert_not_called()

    async def test_image_choices_persist_by_id_across_sessions_and_reload(self):
        self.image_setup()
        self.assertIn("H3", await self.invoke(self.event("生图模型 2")))
        self.assertIn("Grok", await self.invoke(self.event("生图模型 Grok", group=ADMIN)))
        self.schema_model["enum"].reverse()
        old = self.plugin
        self.plugin = self.entry.QbotPlugin(old.context, old.config)
        self.plugin.data_dir = old.data_dir
        self.plugin.get_kv_data = old.get_kv_data
        self.assertIn("2. MiniMax H3 Image ✓", await self.invoke(self.event("生图模型")))
        other = self.event("生图模型", sender=USER, group=ADMIN)
        other.session.session_id = "isolated-member"
        self.assertIn("1. Grok Imagine ✓", await self.invoke(other))
        for event in (self.event("生图模型", group=OTHER), self.event("生图模型", sender=USER),
                      self.event("生图模型", platform="telegram")):
            self.assertIn("跟随默认", await self.invoke(event))
        self.assertEqual(len(self.store), 2)

    async def test_image_generation_uses_session_default_and_one_time_override(self):
        from copy import deepcopy
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext

        manager = self.image_setup()
        registry = manager.get_full_tool_set()
        shared = deepcopy(self.generate.parameters)
        self.plugin.context.provider_manager = Mock()
        self.assertIn("Grok", await self.invoke(self.event("生图模型 Grok", group=GROUP)))
        self.assertIn("H3", await self.invoke(self.event("生图模型 H3")))

        async def prepare(group, question):
            event = self.event(question, group=group)
            context = AgentContextWrapper(context=AstrAgentContext(self.plugin.context, event))
            req = self.entry.ProviderRequest(model="chat", func_tool=registry, prompt=question)
            await self.plugin.filter_command_context(event, req)
            self.assertEqual(req.model, "chat")
            return req.func_tool.get_tool(self.mag.GENERATE), context

        (group, ctx), (private, person) = await asyncio.gather(
            prepare(GROUP, "画一只猫"), prepare("", "画一只猫")
        )
        self.assertEqual(group.parameters["properties"]["model"]["default"], self.models[2])
        self.assertEqual(private.parameters["properties"]["model"]["default"], self.models[1])
        self.assertEqual(self.generate.parameters, shared)
        await group.call(ctx, prompt="cat", size="1:1")
        self.generate.handler.assert_awaited_with(
            ctx.context.event, model=self.models[2], prompt="cat", size="1:1"
        )
        await private.call(person, prompt="cat")
        self.generate.handler.assert_awaited_with(
            person.context.event, model=self.models[1], prompt="cat"
        )
        once, ctx = await prepare(GROUP, "这次用 H3 画一朵花")
        await once.call(ctx, model=self.models[1], prompt="rose")
        self.generate.handler.assert_awaited_with(
            ctx.context.event, model=self.models[1], prompt="rose"
        )
        next_turn, ctx = await prepare(GROUP, "再画一只小狗")
        await next_turn.call(ctx, prompt="dog")
        self.generate.handler.assert_awaited_with(
            ctx.context.event, model=self.models[2], prompt="dog"
        )
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)
        self.plugin.context.provider_manager.set_provider.assert_not_called()
        self.schema_model["enum"].remove(self.models[2])
        stale, ctx = await prepare(GROUP, "画个茶杯")
        await stale.call(ctx, prompt="cup")
        self.generate.handler.assert_awaited_with(ctx.context.event, prompt="cup")

    async def test_image_models_use_current_tools_and_reject_invalid_names(self):
        self.image_setup()
        for bad in ("0", "-1", "4", "H3 2", "grok/other", "9" * 1000):
            self.assertIn("未修改", await self.invoke(self.event("生图模型 " + bad)))
        self.assertFalse(self.store)
        for alias in ("h3", "MiniMax H3 Image", "H3 Image", self.models[1]):
            self.assertIn("H3", await self.invoke(self.event("生图模型 " + alias)))
        self.schema_model["enum"] = [self.models[0], "future/draw"]
        query = self.event("生图模型")
        menu = await self.invoke(query)
        self.assertNotIn("H3", menu)
        self.assertIn("原选择不可用", menu)
        self.assertIn("GPT Image 2 ✓", menu)
        self.assertIn("未修改", await self.invoke(self.event("生图模型 H3")))
        self.assertIn("future/draw", await self.invoke(self.event("生图模型 2")))
        self.schema_model.pop("enum")
        self.assertIn("没有可选", await self.invoke(query))
        self.assertIn("跟随", await self.invoke(self.event("生图模型 default")))
        self.assertFalse(self.store)

    async def test_image_model_respects_role_and_native_permissions(self):
        manager = self.image_setup()
        query = self.event("生图模型", sender=USER)
        choose = self.event("生图模型 Grok")
        self.generate.active = False
        self.assertIn("没有可选", await self.invoke(choose))
        self.generate.active = True
        with patch.object(manager, "_check_tool_permission", AsyncMock(return_value="denied")):
            self.assertNotIn("Grok", await self.invoke(query))
            self.assertNotIn("生图模型", await self.invoke(self.event("状态")))
            self.assertIn("没有可选", await self.invoke(choose))
        self.provider.provider_config["modalities"] = ["text"]
        self.assertIn("不支持", await self.invoke(choose))
        self.provider.provider_config["modalities"] = ["text", "tool_use"]
        self.plugin._persona = AsyncMock(return_value=self.entry.Persona(
            "private", False, disable=(self.mag.GENERATE,)
        ))
        self.assertIn("没有可选", await self.invoke(choose))
        self.assertFalse(self.store)

    async def test_image_preference_is_not_kept_in_a_reused_tool_set(self):
        manager = self.image_setup()
        event = self.event("生图模型 Grok")
        await self.invoke(event)
        req = self.entry.ProviderRequest(func_tool=manager.get_full_tool_set())
        for _ in range(2):
            await self.plugin.filter_command_context(event, req)
        tool = req.func_tool.get_tool(self.mag.GENERATE)
        self.assertEqual(tool.parameters["properties"]["model"]["default"], self.models[2])
        self.assertNotIsInstance(tool.native, self.mag.ImageGeneration)
        await self.plugin.filter_command_context(self.event("画只猫", group=GROUP), req)
        other = req.func_tool.get_tool(self.mag.GENERATE)
        self.assertNotIn("default", other.parameters["properties"]["model"])
        self.assertNotIn("default", self.schema_model)
        self.assertEqual(tool.parameters["properties"]["model"]["default"], self.models[2])

    async def test_image_model_untrusted_identity_or_permission_change(self):
        self.image_setup()
        for event in (self.event("生图模型 1", sender=""), self.event("生图模型 1", platform="")):
            self.assertIn("无法核验", await self.invoke(event))
        agent = self.event("生图模型 默认")
        agent.source = "cron"
        self.assertIn("无法核验", await self.invoke(agent))
        event = self.event("生图模型 1", group=GROUP)

        async def revoke(umo):
            event.role = "member"
            return self.provider

        self.plugin.context.get_using_provider_async.side_effect = revoke
        self.assertIn("权限已变化", await self.invoke(event))
        self.plugin.put_kv_data.assert_not_awaited()
        self.plugin.delete_kv_data.assert_not_awaited()

    async def test_status_only_shows_statistics_with_all_authorized_hub_tools(self):
        magpie = importlib.import_module(f"{self.entry.__package__}.qbot.chat.magpie")
        manager = self.status_setup()
        names = [*sorted(magpie.HUB), magpie.CODE, magpie.GENERATE, magpie.RESULT,
                 "mcp__magpie_hub__unexpected"]
        for name in names:
            manager.func_list.append(self.entry.FunctionTool(
                name=name, description="demo", parameters={}, handler=AsyncMock(),
            ))
        status = await self.invoke(self.event("状态", sender=USER))
        self.assertIn("统计计算", status)
        self.assertIn("图片搜索", status)
        self.assertEqual(status.count("订阅生图"), 1)
        self.assertNotIn("unexpected", status)
        next(t for t in manager.func_list if t.name == magpie.IMAGES).active = False
        status = await self.invoke(self.event("状态", sender=USER))
        self.assertNotIn("统计计算", status)
        self.assertNotIn("图片搜索", status)

    async def test_status_effort_and_requests_share_the_current_gateway_catalog(self):
        self.status_setup()
        self.plugin._persona = AsyncMock(return_value=None)
        self.provider.get_model.return_value = "example/new-chat-model"
        self.gateway.return_value = {"example/new-chat-model": ("low", "high")}
        self.plugin.get_kv_data.return_value = "low"
        self.assertIn("思考等级 low", await self.invoke(self.event("状态")))
        self.assertIn("可选 low / high。", await self.invoke(self.event("effort")))
        req = self.entry.ProviderRequest()
        await self.plugin.apply_effort(self.event("问题"), req)
        self.assertEqual(req.model, "example/new-chat-model:low")
        self.gateway.assert_awaited_once()

    async def test_status_role_overrides_effort_and_filters_without_opening_saves(self):
        self.status_setup()
        self.plugin._persona = AsyncMock(return_value=self.entry.Persona(
            "Private prompt", False, role_id="museum", display_name="讲解员",
            model="minimax-cn/DeepSeek-Flash", provider="pinned",
            resources=("private.md",), role_state=True,
            disable=("qbot_save_state", "mcp__zhihu__hot_list", "future_task"),
        ))
        self.plugin.get_kv_data.return_value = "xhigh"
        self.provider.get_model.return_value = "codex/gpt-6.2-sol"
        self.plugin.context.get_provider_by_id.return_value = self.provider
        reply = await self.invoke(self.event("状态", sender=USER))
        for expected in ("讲解员", "DeepSeek-Flash", "high", "角色资料", "读取存档"):
            self.assertIn(expected, reply)
        for hidden in (
            "知乎", "Private", "private.md", "定时任务", "保存存档", "xhigh", "gpt"
        ):
            self.assertNotIn(hidden, reply)
        self.assertFalse((self.plugin.data_dir / "role-state.sqlite3").exists())
        self.plugin.context.get_using_provider_async.assert_not_called()
        self.plugin.context.get_provider_by_id.assert_called_once_with("pinned")
        self.plugin.put_kv_data.assert_not_awaited()

    async def test_status_unavailable_or_unsupported_model_and_revocation(self):
        self.status_setup()
        self.provider.provider_config = {"modalities": ["text"]}
        reply = await self.invoke(self.event("状态"))
        self.assertIn("DeepSeek-Flash", reply)
        self.assertNotIn("high", reply)
        self.assertIn("可用工具 无", reply)
        lookup = self.plugin.context.get_using_provider_async
        lookup.side_effect = ValueError("private config")
        failed = await self.invoke(self.event("状态"))
        self.assertIn("模型 不可用", failed)
        self.assertNotIn("private config", failed)
        revoked = self.event("状态")

        async def revoke(umo):
            revoked.role = "member"
            return self.provider

        lookup.side_effect = revoke
        self.assertIn("权限已变化", await self.invoke(revoked))
        self.assertIn("无法核验", await self.invoke(self.event("状态", sender="")))
        self.plugin.put_kv_data.assert_not_awaited()

    async def test_status_respects_native_selections_and_reports_inspection_errors(self):
        self.status_setup()
        ctx = self.plugin.context
        ctx.get_config.return_value = {
            "agent": {"config": {"persona": {"persona_id": "demo"}}},
            "provider_settings": {"proactive_capability": {"add_cron_tools": False}},
        }
        ctx.persona_manager = Mock()
        ctx.persona_manager.get_persona_v3_by_id.return_value = {
            "tools": [{"kind": "tool", "source": "astrbot", "items": ["audit"]}]
        }
        reply = await self.invoke(self.event("状态", group=GROUP))
        self.assertIn("audit", reply)
        for hidden in ("群历史", "定时任务", "知乎"):
            self.assertNotIn(hidden, reply)
        ctx.get_llm_tool_manager.side_effect = ValueError("private config")
        failed = await self.invoke(self.event("状态"))
        self.assertIn("暂无法核验", failed)
        self.assertIn("DeepSeek-Flash", failed)
        self.assertNotIn("private config", failed)

    async def test_status_pages_are_bounded(self):
        manager = self.status_setup()
        for n in range(8):
            manager.func_list.append(self.entry.FunctionTool(
                name=f"test_tool_{n}_" + "x" * 48, description="sample", parameters={}
            ))
        pages = []
        for page in range(1, 10):
            text = await self.invoke(self.event(f"状态 {page}"))
            self.assertLessEqual(len(text), 200)
            pages.append(text)
            if "下一页" not in text:
                break
        self.assertGreater(len(pages), 1)
        for n in range(8):
            self.assertEqual("".join(pages).count(f"test_tool_{n}_"), 1)
        for arg in ("0", "-3", "2 x", "1" * 500):
            self.assertIn("用法", await self.invoke(self.event("状态 " + arg)))
        self.assertIn("共", await self.invoke(self.event("状态 99")))

    async def test_qq_group_chat_settings_use_qbot_permissions(self):
        self.plugin._persona = AsyncMock(return_value=None)
        self.plugin.put_kv_data = AsyncMock()
        provider = self.magpie_provider("minimax-cn/DeepSeek-Flash")
        self.plugin.context.get_using_provider_async.return_value = provider
        for webhook in (False, True):
            event = await self.qq_group("effort low", [], webhook=webhook)
            self.assertIn("low", await self.invoke(event))
            self.assertEqual(self.plugin.put_kv_data.await_args.args[1], "low")
            self.plugin.context.get_all_providers.return_value = [provider]
            listing = await self.qq_group("model", [], webhook=webhook)
            self.assertIn("DeepSeek-Flash", await self.invoke(listing))
        user = self.event("effort max", sender=USER)
        self.assertIn("高级用户", await self.invoke(user))
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)

    async def test_model_and_effort_use_current_advanced_membership(self):
        from astrbot.api.provider import ProviderType

        first = self.magpie_provider("minimax-cn/DeepSeek-Flash")
        second = self.magpie_provider("codex/gpt-6.2-sol")
        first.meta.return_value.id = "primary"
        second.meta.return_value.id = "secondary"
        providers = [first, second]
        selected = {}
        ctx = self.plugin.context
        ctx.get_all_providers.return_value = providers
        ctx.get_using_provider_async.side_effect = lambda umo: selected.get(umo, first)

        async def change(provider_id, provider_type, umo):
            self.assertEqual(provider_type, ProviderType.CHAT_COMPLETION)
            self.assertTrue(umo)
            selected[umo] = next(p for p in providers if p.meta().id == provider_id)

        change_provider = AsyncMock(side_effect=change)
        ctx.provider_manager = Mock(set_provider=change_provider)
        self.plugin._persona = AsyncMock(return_value=None)
        self.plugin.get_kv_data = AsyncMock(return_value=None)
        self.plugin.put_kv_data = AsyncMock()
        await self.invoke(self.event("添加高级用户 " + USER))
        private = self.event("model 2", sender=USER)
        group = self.event("model 2", sender=USER, group=GROUP)
        for event in (private, group):
            self.assertIn("gpt-6.2-sol", await self.invoke(event))
            change_provider.assert_awaited_with(
                provider_id="secondary",
                provider_type=ProviderType.CHAT_COMPLETION,
                umo=event.unified_msg_origin,
            )
        self.assertEqual(len(selected), 2)
        listing = await self.invoke(self.event("model", group=GROUP))
        self.assertIn("2. gpt-6.2-sol ✓", listing)
        self.assertIn("1. DeepSeek-Flash ✓", await self.invoke(self.event("model")))
        for group_id in ("", GROUP):
            level = self.event("effort xhigh", sender=USER, group=group_id)
            self.assertIn("xhigh", await self.invoke(level))
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)
        self.assertIn("DeepSeek-Flash", await self.invoke(self.event("model 1", group=GROUP)))
        self.assertIs(selected[private.unified_msg_origin], second)
        self.assertIs(selected[group.unified_msg_origin], first)
        for bad in ("model tts 1", "model stt 1", "model --inherit", "model 0",
                    "model -1", "model 3", "model 1 2", "model primary"):
            self.assertIn("/model", await self.invoke(self.event(bad, sender=USER)))
        self.assertEqual(change_provider.await_count, 3)
        automated = self.event("model 2", sender=USER)
        automated.source = "cron"
        for denied in (
            automated, self.event("model 1", sender=USER, platform="other"),
            self.event("model", sender=OTHER), self.event("model 1", sender=OTHER),
            self.event("model 1", sender=""),
        ):
            self.assertIn("高级用户", await self.invoke(denied))
        await self.invoke(self.event("移除高级用户 " + USER))
        for event in (private, group, level):
            self.assertIn("高级用户", await self.invoke(event))
        self.assertEqual(change_provider.await_count, 3)
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)

    async def test_astra_routes_keep_distinct_labels_and_session_ids(self):
        self.status_setup()
        ctx = self.plugin.context
        ctx.provider_manager = Mock(set_provider=AsyncMock())
        self.plugin._persona = AsyncMock(return_value=None)
        routes = ("codex", "openai")
        labels = ("GPT-6.3 Astra（订阅）", "GPT-6.3 Astra（API）")
        providers = []
        for route in routes:
            provider = self.magpie_provider(f"{route}/gpt-6.3-astra")
            provider.meta.return_value.id = f"magpie/{route}/gpt-6.3-astra"
            providers.append(provider)
        ctx.get_all_providers.return_value = providers
        for i, provider in enumerate(providers):
            ctx.get_using_provider_async.return_value = provider
            menu = await self.invoke(self.event("model"))
            self.assertIn(f"{i + 1}. {labels[i]} ✓", menu)
            self.assertIn(labels[1 - i], menu)
            self.assertEqual(menu.count("✓"), 1)
            event = self.event(f"model {i + 1}")
            self.assertIn(labels[i], await self.invoke(event))
            selected = ctx.provider_manager.set_provider.await_args.kwargs
            self.assertEqual(selected["provider_id"], provider.meta().id)
            self.assertEqual(selected["umo"], event.unified_msg_origin)
            self.assertIn(labels[i], await self.invoke(self.event("状态")))
            self.assertIn(labels[i], await self.invoke(self.event("effort")))
            req = self.entry.ProviderRequest()
            await self.plugin.apply_effort(self.event("问题"), req)
            self.assertEqual(req.model, f"{routes[i]}/gpt-6.3-astra:high")

    async def test_model_switch_acknowledges_write_with_old_message_snapshot(self):
        ctx = self.plugin.context
        first = Mock(spec=self.entry.Provider)
        second = Mock(spec=self.entry.Provider)
        second.get_model.return_value = "codex/gpt-6.2-sol"
        second.meta.return_value.id = "secondary"
        ctx.get_all_providers.return_value = [first, second]
        ctx.get_using_provider_async.return_value = first
        ctx.provider_manager = Mock(set_provider=AsyncMock())
        self.plugin._persona = AsyncMock(return_value=None)
        reply = await self.invoke(self.event("model 2"))
        self.assertIn("gpt-6.2-sol", reply)
        self.assertIn("下一条消息生效", reply)
        ctx.provider_manager.set_provider.assert_awaited_once()
        self.plugin._persona.return_value = Mock(provider="fixed", model=None)
        self.assertIn("角色配置", await self.invoke(self.event("model 2")))

    async def test_model_rechecks_before_write_and_reports_failed_switch(self):
        ctx = self.plugin.context
        provider = Mock(spec=self.entry.Provider)
        provider.meta.return_value.id = "one"
        ctx.get_all_providers.return_value = [provider]
        change = AsyncMock(side_effect=OSError("private failure detail"))
        ctx.provider_manager = Mock(set_provider=change)
        await self.invoke(self.event("添加高级用户 " + USER))

        async def revoke(_):
            await self.invoke(self.event("移除高级用户 " + USER))

        self.plugin._persona = AsyncMock(side_effect=revoke)
        self.assertIn("权限", await self.invoke(self.event("model 1", sender=USER)))
        change.assert_not_awaited()
        self.plugin._persona = AsyncMock(return_value=None)
        reply = await self.invoke(self.event("model 1"))
        self.assertIn("/model", reply)
        self.assertNotIn("private failure detail", reply)
        change.assert_awaited_once()

    async def test_codex_command_admin_private_and_no_llm_fallback(self):
        self.plugin.data_dir = self.path.parent
        text = await self.invoke(self.event("codex 帮助"))
        self.assertIn("/codex 开发", text)
        group = self.event("codex 开发 example", group=GROUP)
        self.assertIn("私聊", await self.invoke(group))
        untrusted = self.event("codex 开发 example", sender=USER)
        self.assertIn("管理员", await self.invoke(untrusted, bypass_filter=True))

    async def test_role_matrix_and_instance_boundary(self):
        Role, Action = self.policy.Role, self.policy.Action
        self.assertEqual(
            {a for a in Action if Role.ADVANCED.allows(a)},
            {
                Action.CREATE_PRIVATE_TASK, Action.SWITCH_ROLE_CARD,
                Action.ADJUST_CHAT, Action.CLEAR_GROUP_CONTEXT,
            },
        )
        for action in Action:
            self.assertTrue(Role.ADMIN.allows(action))
            self.assertFalse(Role.MEMBER.allows(action))
        self.assertIn("管理员", await self.invoke(self.event("权限")))
        self.assertIn("已添加", await self.invoke(self.event("添加高级用户 " + USER)))
        for group in ["", GROUP, "another"]:
            self.assertIn(
                "高级用户",
                await self.invoke(self.event("权限", sender=USER, group=group)),
            )
        for event in [
            self.event("权限", sender=OTHER),
            self.event("权限", sender=USER, platform="other"),
        ]:
            self.assertIn("普通用户", await self.invoke(event))

    async def test_qq_mention_then_revoke_in_another_chat(self):
        from astrbot.api import AstrBotConfig, ToolSet
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.provider import ProviderRequest
        from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool

        for webhook in [False, True]:
            event = await self.qq_group(
                f'添加高级用户 <qqbot-at-user id="{USER}" />',
                [{"id": USER}],
                webhook=webhook,
            )
            self.assertIn("已添加", await self.invoke(event))
            reloaded = AstrBotConfig(str(self.path), schema=self.schema)
            self.assertEqual(
                reloaded,
                {
                    "advanced_users": ["demo:" + USER],
                    "exclude_commands_from_context": True,
                    "menu_text_platforms": [],
                    "excluded_qq_groups": ["demo:123:group"],
                    "qq_card_theme": self.schema["qq_card_theme"]["default"],
                    "web_fallback_proxy": "",
                    "skill_profiles": [],
                },
            )
            user = self.event("权限", sender=USER)
            self.assertEqual(
                self.policy.Permissions(reloaded).role(user), self.policy.Role.ADVANCED
            )
            req = ProviderRequest(func_tool=ToolSet(tools=[FutureTaskTool()]))
            await self.plugin.guard_private_tasks(user, req)
            tool = req.func_tool.get_tool("future_task")
            ctx = AgentContextWrapper(
                context=AstrAgentContext(self.plugin.context, user)
            )
            self.assertTrue(tool._can_create(ctx))
            self.assertIn(
                "已移出", await self.invoke(self.event("移除高级用户 " + USER))
            )
            self.assertIn(
                "未创建任务", await tool.call(ctx, action="create", note="demo")
            )
            self.assertEqual(json.loads(self.path.read_bytes())["advanced_users"], [])

    async def test_verified_mention_and_private_list(self):
        event = await self.qq_group(
            "添加高级用户 <@!member>", [{"id": "member", "member_openid": USER}]
        )
        self.assertIn("已添加", await self.invoke(event))
        self.assertIn(USER, await self.invoke(self.event("高级用户列表")))
        # A different private OpenID never inherits the group's membership.
        self.assertIn("普通用户", await self.invoke(self.event("权限", sender=OTHER)))
        self.assertIn("不在", await self.invoke(self.event("移除高级用户 " + OTHER)))
        self.assertIn(
            "高级用户", await self.invoke(self.event("权限", sender=USER, group=GROUP))
        )
        self.assertNotIn(
            USER, await self.invoke(self.event("高级用户列表", group=GROUP))
        )
        self.assertNotIn(
            USER, await self.invoke(self.event("高级用户列表", platform="other"))
        )
        event = await self.qq_group(f"移除高级用户 <@{USER}>", [{"id": USER}])
        self.assertIn("已移出", await self.invoke(event))

    async def test_deny_unauthorized_or_untrusted_callers(self):
        await self.invoke(self.event("添加高级用户 " + USER))
        previous = self.path.read_bytes()
        for text in ["高级用户列表", "添加高级用户 " + OTHER, "移除高级用户 " + USER]:
            for uid in [USER, OTHER]:
                event = self.event(text, sender=uid)
                handler = self.commands[text.split()[0]]
                self.assertFalse(
                    all(f.filter(event, {}) for f in handler.event_filters)
                )
                result = await self.invoke(event, bypass_filter=True)
                self.assertIn("只有", result)
                self.assertNotIn(USER, result)
            for bad in ["cron", "plugin", "background_task"]:
                event = self.event(text)
                event.source = bad
                self.assertIn("无法核验", await self.invoke(event))
            for field in ["get_sender_id", "get_platform_id", "get_session_id"]:
                event = self.event(text)
                with patch.object(event, field, return_value=""):
                    self.assertIn("无法核验", await self.invoke(event))
        self.assertEqual(self.path.read_bytes(), previous)

    async def test_reject_ambiguous_or_forged_targets(self):
        from astrbot.api.message_components import AtAll

        for body, mentions in [
            ("@nickname", []),
            (USER, []),
            (f"<@{USER}>", []),
            (f"<@{USER}> <@{OTHER}>", [{"id": USER}, {"id": OTHER}]),
            (f"<@{USER}> extra", [{"id": USER}]),
            (f"<@{USER}>", [{"id": USER, "bot": True}]),
            (f"<@{USER}> <@{USER}>", [{"id": USER}]),
        ]:
            event = await self.qq_group("添加高级用户 " + body, mentions)
            self.assertIn("用法", await self.invoke(event))
        event = await self.qq_group(f"添加高级用户 <@{USER}>", [{"id": USER}])
        event.message_obj.message.append(AtAll())
        self.assertIn("用法", await self.invoke(event))
        for target in ["", "all", "*", "123", "demo:" + USER, USER + " " + OTHER, BOT]:
            self.assertIn(
                "用法", await self.invoke(self.event("添加高级用户 " + target))
            )
        self.assertEqual(self.config["advanced_users"], [])

    async def test_serialized_idempotent_updates(self):
        replies = await asyncio.gather(
            *(
                self.invoke(self.event("添加高级用户 " + uid))
                for uid in (USER, OTHER, USER)
            )
        )
        self.assertEqual(sum("已添加" in s for s in replies), 2)
        self.assertCountEqual(
            json.loads(self.path.read_bytes())["advanced_users"],
            ["demo:" + USER, "demo:" + OTHER],
        )
        self.assertIn("已移出", await self.invoke(self.event("移除高级用户 " + USER)))
        self.assertIn("不在", await self.invoke(self.event("移除高级用户 " + USER)))
        self.assertEqual(self.config["advanced_users"], ["demo:" + OTHER])

    async def test_failed_save_does_not_grant_even_temporarily(self):
        self.plugin.logger = Mock()
        observed = []

        async def fail(config, patch):
            config.update(patch)
            observed.append(await self.invoke(self.event("权限", sender=USER)))
            raise OSError("private path")

        previous = self.path.read_bytes()
        with patch.object(type(self.config), "save_config_async", fail):
            result = await self.invoke(self.event("添加高级用户 " + USER))
        self.assertIn("失败", result)
        self.assertNotIn("private path", str(self.plugin.logger.mock_calls) + result)
        self.assertIn("普通用户", observed[0])
        self.assertEqual(self.config["advanced_users"], [])
        self.assertEqual(self.path.read_bytes(), previous)

    async def test_pipeline_sends_one_reply_without_agent_fallback(self):
        from types import SimpleNamespace
        from astrbot.builtin_stars.astrbot.main import Main
        from astrbot.core.star.star_handler import star_handlers_registry
        from astrbot.core.config.default import DEFAULT_CONFIG
        from astrbot.core.pipeline.process_stage.stage import (
            ProcessStage,
            StarRequestSubStage,
        )
        from astrbot.core.pipeline.respond.stage import RespondStage
        from astrbot.core.pipeline.scheduler import PipelineScheduler
        from astrbot.core.star.star import star_map

        context = SimpleNamespace(astrbot_config=DEFAULT_CONFIG)
        process = ProcessStage()
        process.ctx = context
        process.star_request_sub_stage = StarRequestSubStage()
        await process.star_request_sub_stage.initialize(context)
        process.agent_sub_stage = Mock()
        process.agent_sub_stage.process.side_effect = AssertionError(
            "Unexpected agent request"
        )
        respond = RespondStage()
        await respond.initialize(context)
        scheduler = PipelineScheduler(context)
        scheduler.stages = [process, respond]
        metadata = SimpleNamespace(plugin_id="demo", name="demo", display_name="Qbot")
        # The isolated runner has no plugin loader to bind the built-in reply hook.
        builtin = Main.__new__(Main)
        builtin.group_chat_context = None
        hook = next(
            h for h in star_handlers_registry.get_handlers_by_module_name(Main.__module__)
            if h.handler_name == "after_message_sent"
        )
        callback = AsyncMock(wraps=builtin.after_message_sent)
        self.enterContext(patch.object(hook, "handler", callback))
        self.image_setup()
        for name, expected in (
            ("权限", "管理员"), ("帮助", "/状态"), ("状态", "知乎热榜"), ("生图模型", "GPT Image 2 ✓"),
        ):
            handler = self.commands[name]
            event = self.event(name)
            event.set_extra("activated_handlers", [handler])
            event.send = AsyncMock()
            with (
                patch.dict(star_map, {self.entry.__name__: metadata}),
                patch.object(handler, "handler", getattr(self.plugin, handler.handler_name)),
            ):
                await scheduler._process_stages(event)
            event.send.assert_awaited_once()
            callback.assert_awaited_with(event)
            self.assertIn(expected, event.send.await_args.args[0].get_plain_text())
        self.assertEqual(callback.await_count, 4)
        process.agent_sub_stage.process.assert_not_called()

    async def test_newer_config_is_not_overwritten(self):
        self.plugin.logger = Mock()

        async def superseded(config, update):
            config.update(update)
            config.save_config({"advanced_users": ["demo:" + OTHER]})
            return False

        with patch.object(type(self.config), "save_config_async", superseded):
            self.assertIn("失败", await self.invoke(self.event("添加高级用户 " + USER)))
        self.assertEqual(self.config["advanced_users"], ["demo:" + OTHER])
        self.assertIn("普通用户", await self.invoke(self.event("权限", sender=USER)))
        self.assertIn("高级用户", await self.invoke(self.event("权限", sender=OTHER)))

    async def test_cancelled_command_finishes_pending_config_write(self):
        started = asyncio.Event()
        proceed = asyncio.Event()
        original = type(self.config).save_config_async

        async def slow_save(config, update):
            started.set()
            await proceed.wait()
            return await original(config, update)

        with patch.object(type(self.config), "save_config_async", slow_save):
            task = asyncio.create_task(self.invoke(self.event("添加高级用户 " + USER)))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            proceed.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(
            json.loads(self.path.read_bytes())["advanced_users"], ["demo:" + USER]
        )
        self.assertIn("高级用户", await self.invoke(self.event("权限", sender=USER)))
