"""Exercise role selection with synthetic AstrBot events and an isolated KV store."""

import asyncio
import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class RoleSessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        module = importlib.import_module(f"{root.name}.qbot.roles.sessions")
        self.main = importlib.import_module(f"{root.name}.main")
        self.data = Path(tmp)
        self.sessions_type = module.RoleSessions
        self.config = {"advanced_users": ["demo:vip"]}
        self.permissions = module.Permissions(self.config)
        self.store = {}
        self.star = Mock()
        self.star.get_kv_data = AsyncMock(side_effect=self.store.get)
        self.star.put_kv_data = AsyncMock(side_effect=self.store.__setitem__)
        self.sessions = self.sessions_type(self.star, self.permissions)
        self.validate = AsyncMock(return_value=None)

    def event(self, sender="vip", *, group=None, platform="demo", admin=False):
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = (
            MessageType.GROUP_MESSAGE
            if group is not None
            else MessageType.FRIEND_MESSAGE
        )
        msg.group_id = group or ""
        msg.sender = MessageMember(user_id=sender, nickname="管理员")
        msg.message = []
        # Deliberately avoid using the group ID as the conversation ID.
        event = AstrMessageEvent(
            "切换角色 museum",
            msg,
            PlatformMetadata("qq_official", "test", platform),
            f"isolated:{sender}",
        )
        event.role = "admin" if admin else "member"
        return event

    async def test_private_and_shared_choices_survive_reload(self):
        private = self.event()
        group = self.event("owner", group="vip", admin=True)
        await asyncio.gather(
            self.sessions.switch(private, "museum", self.validate),
            self.sessions.switch(group, "guide", self.validate),
            self.sessions.switch(
                self.event("owner", admin=True), "poet", self.validate
            ),
        )
        self.assertEqual(len(self.store), 3)
        for key in self.store:
            self.assertRegex(key, r"^role_v1_[0-9a-f]{64}$")
        reloaded = self.sessions_type(self.star, self.permissions)
        self.assertEqual(await reloaded.selected(self.event()), "museum")
        self.assertEqual(await reloaded.selected(self.event("owner")), "poet")
        self.assertEqual(
            await reloaded.selected(self.event("other", group="vip")), "guide"
        )
        for other in (
            self.event("other"),
            self.event(platform="other"),
            self.event(group="another"),
            self.event(group="vip", platform="other"),
        ):
            self.assertIsNone(await reloaded.selected(other))
        await reloaded.switch(group, None, self.validate)
        self.validate.assert_awaited_with(None)
        self.assertIsNone(await self.sessions.selected(group))
        self.assertEqual(await self.sessions.selected(private), "museum")

    async def test_denied_switch_never_probes_the_role_or_writes(self):
        from astrbot.api.platform import MessageType

        unknown = self.event(admin=True)
        unknown.get_message_type = Mock(return_value=MessageType.OTHER_MESSAGE)
        automatic = []
        for source in ("cron", "plugin", "background_task", "unknown"):
            wakeup = self.event(admin=True)
            wakeup.source = source
            automatic.append(wakeup)
        for denied in (
            self.event("member"),
            self.event(group="group"),
            self.event(platform="other"),
            self.event("", admin=True),
            self.event(group="", admin=True),
            self.event(platform="", admin=True),
            unknown,
            *automatic,
        ):
            for target in ("museum", None):
                reply = await self.sessions.switch(denied, target, self.validate)
                self.assertNotIn("已切换", reply)
        self.validate.assert_not_awaited()
        self.star.put_kv_data.assert_not_awaited()
        simple = Mock()
        self.assertIsNone(await self.sessions.selected(simple))
        self.assertEqual(simple.mock_calls, [])
        self.assertIsNone(await self.sessions.selected(unknown))
        self.star.get_kv_data.assert_not_awaited()

    async def test_recheck_after_validation(self):
        private = self.event()
        group = self.event("admin", group="one", admin=True)

        async def revoke(_):
            self.config["advanced_users"].clear()

        async def move(_):
            group.message_obj.group_id = "two"

        await self.sessions.switch(private, "museum", revoke)
        await self.sessions.switch(group, "museum", move)
        self.star.put_kv_data.assert_not_awaited()

    async def test_invalid_or_unavailable_role_preserves_selection(self):
        event = self.event()
        await self.sessions.switch(event, "museum", self.validate)
        with self.assertRaises(ValueError):
            await self.sessions.switch(event, "../other", self.validate)
        self.validate.assert_awaited_once_with("museum")
        for error in (ValueError, OSError):
            with self.assertRaises(error):
                await self.sessions.switch(event, "other", AsyncMock(side_effect=error))
        self.assertEqual(await self.sessions.selected(event), "museum")
        self.star.put_kv_data.assert_awaited_once()
        self.star.get_kv_data.side_effect = None
        self.star.get_kv_data.return_value = "../untrusted"
        with self.assertRaises(ValueError):
            await self.sessions.selected(event)

    async def test_switch_through_plugin_filters_tools_per_request(self):
        from astrbot.api import ToolSet
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.provider import Provider, ProviderRequest
        from astrbot.api.star import Context
        from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        context = Mock(spec=Context)
        context.get_provider_by_id.return_value = Mock(spec=Provider)
        plugin = self.main.QbotPlugin(context, self.config)
        plugin.data_dir = self.data
        plugin.get_kv_data = self.star.get_kv_data
        plugin.put_kv_data = self.star.put_kv_data
        folder = self.data / "library/roles/museum"
        (folder / "prompts").mkdir(parents=True)
        (self.data / "library/access.toml").write_text(
            '[roles.museum]\nenabled=true\nvisibility="public"\nplatforms=["qq"]'
        )
        (folder / "resources").mkdir()
        (folder / "prompts/intro.md").write_text("Silent gallery")
        (folder / "resources/map.md").write_text("East wing")
        (folder / "role.toml").write_text(
            'id="museum"\nmodules=["intro"]\nresources=["map.md"]\n'
            '[model]\nprovider="demo"\nmodel="example"\n'
            '[tools]\nenable=["qbot_read_resource","future_task","send_message_to_user"]\ndisable=["send_message_to_user"]'
        )
        result = await plugin.switch_role(self.event())
        self.assertIn("已切换", result.chain[0].text)
        event = self.event()
        await plugin.prepare_qq_reply(event)
        self.assertEqual(event.get_extra("selected_provider"), "demo")
        tools = ToolSet(tools=[FutureTaskTool(), SendMessageToUserTool()])
        req = ProviderRequest(
            func_tool=tools, contexts=[{"role": "user", "content": "Earlier"}]
        )
        await plugin.guard_private_tasks(event, req)
        await plugin.inject_persona(event, req)
        self.assertEqual(req.model, "example")
        self.assertEqual(req.contexts[0]["content"], "Earlier")
        self.assertIn("Silent gallery", req.system_prompt)
        self.assertIsInstance(
            req.func_tool.get_tool("future_task"), self.main.PrivateTaskTool
        )
        self.assertIsNone(req.func_tool.get_tool("send_message_to_user"))
        reader = req.func_tool.get_tool("qbot_read_resource")
        ctx = AgentContextWrapper(context=AstrAgentContext(context, event))
        foreign = AgentContextWrapper(
            context=AstrAgentContext(context, self.event("member"))
        )
        self.assertEqual(await reader.call(ctx, path="map.md"), "East wing")
        self.assertIn("error", await reader.call(ctx, path="../role.toml"))
        self.assertIn("error", await reader.call(foreign, path="map.md"))
        self.assertIsNotNone(tools.get_tool("send_message_to_user"))
        self.assertIsNone(tools.get_tool("qbot_read_resource"))
        other = ProviderRequest(func_tool=tools)
        await plugin.inject_persona(self.event("member"), other)
        self.assertIs(other.func_tool, tools)
        self.assertNotIn("Silent gallery", other.system_prompt)

        reset = self.event()
        reset.message_str = "切换角色 默认"
        self.assertIn("恢复", (await plugin.switch_role(reset)).chain[0].text)
        self.assertIsNone(await plugin.roles.selected(self.event()))
        self.assertIn("error", await reader.call(ctx, path="map.md"))
        context.get_provider_by_id.return_value = None
        self.assertIn("不可用", (await plugin.switch_role(self.event())).chain[0].text)
        self.assertIsNone(await plugin.roles.selected(self.event()))
