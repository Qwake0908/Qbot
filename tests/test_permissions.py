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
from unittest.mock import Mock, patch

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
        self.policy = importlib.import_module(f"{root.name}.permissions")

        from astrbot.api import AstrBotConfig
        from astrbot.api.star import Context
        from astrbot.core.star.filter.command import CommandFilter
        from astrbot.core.star.star_handler import star_handlers_registry

        self.path = Path(tmp) / "plugin.json"
        self.schema = json.loads((root / "_conf_schema.json").read_text())
        self.config = AstrBotConfig(str(self.path), schema=self.schema)
        self.config.save_config({"excluded_qq_groups": ["demo:123:group"]})
        self.plugin = self.entry.QbotPlugin(Mock(spec=Context), self.config)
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
            {"权限", "高级用户列表", "添加高级用户", "移除高级用户", "切换角色", "角色列表", "当前角色", "codex", "effort"},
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

    async def invoke(self, event, *, bypass_filter=False):
        handler = self.commands[event.get_message_str().split()[0]]
        if not bypass_filter:
            self.assertTrue(all(f.filter(event, {}) for f in handler.event_filters))
        result = await getattr(self.plugin, handler.handler_name)(event)
        self.assertTrue(event.call_llm)
        return result.chain[0].text

    async def test_effort_qq_group_command_and_admin_filter(self):
        from unittest.mock import AsyncMock

        self.plugin._persona = AsyncMock(return_value=None)
        self.plugin.put_kv_data = AsyncMock()
        provider = Mock(spec=self.entry.Provider)
        provider.provider_config = {"provider_source_id": "magpie"}
        provider.get_model.return_value = "minimax-cn/DeepSeek-Flash"
        self.plugin.context.get_using_provider_async.return_value = provider
        for webhook in (False, True):
            event = await self.qq_group("effort low", [], webhook=webhook)
            self.assertIn("low", await self.invoke(event))
            self.assertEqual(self.plugin.put_kv_data.await_args.args[1], "low")
        user = self.event("effort max", sender=USER)
        filters = self.commands["effort"].event_filters
        self.assertFalse(all(f.filter(user, {}) for f in filters))
        self.assertIn("管理员", await self.invoke(user, bypass_filter=True))
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)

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
            {Action.CREATE_PRIVATE_TASK, Action.SWITCH_ROLE_CARD},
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
                    "excluded_qq_groups": ["demo:123:group"],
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
        from unittest.mock import AsyncMock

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
        handler = self.commands["权限"]
        event = self.event("权限")
        event.set_extra("activated_handlers", [handler])
        event.send = AsyncMock()
        metadata = SimpleNamespace(plugin_id="demo", name="demo", display_name="Qbot")
        with (
            patch.dict(star_map, {self.entry.__name__: metadata}),
            patch.object(handler, "handler", self.plugin.show_permissions),
        ):
            await scheduler._process_stages(event)
        event.send.assert_awaited_once()
        self.assertIn("管理员", event.send.await_args.args[0].get_plain_text())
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
