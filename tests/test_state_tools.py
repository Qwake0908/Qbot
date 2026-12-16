"""Exercise per-request role state tools with synthetic AstrBot messages."""

import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

READ = "qbot_read_state"
SAVE = "qbot_save_state"


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class StateToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        entry = importlib.import_module(f"{root.name}.main")
        from astrbot.api.star import Context

        self.context = Mock(spec=Context)
        self.plugin = entry.QbotPlugin(self.context, {"advanced_users": ["demo:vip"]})
        self.plugin.get_kv_data = AsyncMock(return_value=None)
        self.plugin.data_dir = Path(tmp)
        self.library = Path(tmp) / "library"
        roles = ("museum", "gallery")
        for role in roles:
            self.write_card(role)
        self.config = self.library / "config.toml"
        self.config.write_text('default_role = "museum"')
        self.access = self.library / "access.toml"
        self.access.write_text(
            "".join(
                f'[roles.{role}]\nenabled=true\nvisibility="public"\n'
                'platforms=["qq", "telegram"]\n'
                for role in roles
            )
        )

    def write_card(self, role="museum", *, enabled=True, tools=""):
        folder = self.library / "roles" / role
        (folder / "prompts").mkdir(parents=True, exist_ok=True)
        (folder / "prompts/intro.md").write_text(f"Sample {role}")
        (folder / "role.toml").write_text(
            f'id="{role}"\nname="{role}"\nmodules=["intro"]\n'
            f"[features]\nrole_state={str(enabled).lower()}\n{tools}"
        )

    async def request(
        self,
        user="guest",
        *,
        group="",
        instance="demo",
        platform="qq_official",
        bot="bot",
        source=None,
        isolated=False,
        admin=False,
        block_admin=False,
    ):
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )
        from astrbot.api.provider import ProviderRequest

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.group_id, msg.self_id = group, bot
        msg.sender = MessageMember(user_id=user, nickname="Visitor")
        msg.message = []
        meta = PlatformMetadata(platform, "test", instance)
        event = AstrMessageEvent("Hello", msg, meta, group or user)
        event.role = "admin" if admin else "member"
        if block_admin:
            event.set_extra("_api_key_allow_admin_role", False)
        event.is_at_or_wake_command = True
        if group:
            event.set_extra("_session_isolated", isolated)
        if source:
            event.source = source
            event.event_kind = "agent_wakeup"
        req = ProviderRequest(prompt="Hello", system_prompt="Existing")
        await self.plugin.inject_persona(event, req)
        return req, AgentContextWrapper(context=AstrAgentContext(self.context, event))

    async def save(self, turn, text, scope="session", key="state"):
        req, ctx = turn
        result = await req.func_tool.get_tool(SAVE).call(
            ctx, scope=scope, key=key, text=text, revision=0
        )
        self.assertEqual(json.loads(result)["revision"], 1)

    async def read(self, turn, scope="session", key="state"):
        req, ctx = turn
        value = await req.func_tool.get_tool(READ).call(ctx, scope=scope, key=key)
        return json.loads(value)

    def temporary_text(self, req):
        from astrbot.api.agents import TextPart

        parts = req.extra_user_content_parts
        for part in parts:
            self.assertIsInstance(part, TextPart)
            self.assertTrue(part.model_dump_for_context().get("_no_save"))
        return "\n".join(part.text for part in parts)

    async def test_executor_snapshot_history_and_temporary_context(self):
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

        req, ctx = turn = await self.request()
        results = [
            result
            async for result in FunctionToolExecutor.execute(
                req.func_tool.get_tool(SAVE),
                ctx,
                scope="session",
                key="state",
                text="West wing",
                revision=0,
            )
        ]
        self.assertEqual(json.loads(results[0].content[0].text)["revision"], 1)
        await self.save(turn, "Found the blue vase", key="展品")
        await self.save(turn, "Opened the door", key="进度")
        hits = await req.func_tool.get_tool(READ).call(
            ctx, scope="session", query="blue"
        )
        self.assertIn("Found the blue vase", hits)
        self.assertNotIn("Opened the door", hits)
        req, _ = later = await self.request()
        record = await self.read(later)
        self.assertEqual((record["text"], record["revision"]), ("West wing", 1))
        exhibit = await self.read(later, key="展品")
        self.assertEqual(exhibit["text"], "Found the blue vase")
        for text in ("West wing", "Found the blue vase", "Opened the door"):
            self.assertIn(text, self.temporary_text(req))
            self.assertNotIn(text, req.system_prompt)

    async def test_shared_group_only_accepts_session_scope(self):
        req, ctx = first = await self.request(group="hall")
        await self.save(first, "Shared map")
        other = await self.request("vip", group="hall")
        self.assertEqual((await self.read(other))["text"], "Shared map")
        read = await req.func_tool.get_tool(READ).call(ctx, scope="member", key="state")
        save = await req.func_tool.get_tool(SAVE).call(
            ctx, scope="member", key="state", text="Personal badge", revision=0
        )
        self.assertTrue(read.startswith("error:"))
        self.assertTrue(save.startswith("error:"))

    async def test_isolated_group_members_only_see_their_own_records(self):
        first = await self.request(group="hall", isolated=True)
        await self.save(first, "Shared map")
        await self.save(first, "Personal badge", scope="member")
        other = await self.request("vip", group="hall", isolated=True)
        self.assertEqual((await self.read(other))["text"], "Shared map")
        self.assertEqual((await self.read(other, "member"))["revision"], 0)
        self.assertNotIn("Personal badge", self.temporary_text(other[0]))
        same = await self.request(group="hall", isolated=True)
        self.assertEqual((await self.read(same, "member"))["text"], "Personal badge")
        shared, _ = await self.request(group="hall")
        self.assertNotIn("Personal badge", self.temporary_text(shared))
        elsewhere = await self.request(group="elsewhere", isolated=True)
        for scope in ("session", "member"):
            self.assertEqual((await self.read(elsewhere, scope))["revision"], 0)

    async def test_private_state_stays_with_role_user_platform_instance_and_bot(self):
        await self.save(await self.request(), "Visitor ticket")
        for changes in (
            {"user": "vip"},
            {"group": "guest"},
            {"platform": "telegram"},
            {"instance": "second"},
            {"bot": "other"},
        ):
            with self.subTest(changes=changes):
                turn = await self.request(**changes)
                self.assertEqual((await self.read(turn))["revision"], 0)
                self.assertNotIn("Visitor ticket", self.temporary_text(turn[0]))
        self.config.write_text('default_role = "gallery"')
        other = await self.request()
        self.assertIn("Sample gallery", other[0].system_prompt)
        self.assertEqual((await self.read(other))["revision"], 0)
        self.assertNotIn("Visitor ticket", self.temporary_text(other[0]))
        self.config.write_text('default_role = "museum"')
        back = await self.request()
        self.assertEqual((await self.read(back))["text"], "Visitor ticket")

    async def test_reject_tool_reuse_and_live_revocation(self):
        req, original = turn = await self.request()
        await self.save(turn, "Original")
        _, another = await self.request()
        access = self.access.read_text()
        for ctx in (another, original):
            if ctx is original:
                self.access.write_text(access.replace("enabled=true", "enabled=false"))
            read = await req.func_tool.get_tool(READ).call(
                ctx, scope="session", key="state"
            )
            save = await req.func_tool.get_tool(SAVE).call(
                ctx, scope="session", key="state", text="Changed", revision=1
            )
            self.assertTrue(read.startswith("error:"))
            self.assertNotIn("Original", read)
            self.assertTrue(save.startswith("error:"))
        self.access.write_text(access)
        self.assertEqual((await self.read(await self.request()))["text"], "Original")

    async def test_automatic_or_disabled_requests_have_no_state(self):
        await self.save(await self.request(), "Stored note")
        for source in ("cron", "plugin", "background_task", None):
            with self.subTest(source=source):
                if source is None:
                    self.write_card(enabled=False)
                req, _ = await self.request(source=source)
                self.assertIn("Sample museum", req.system_prompt)
                self.assertNotIn("Stored note", self.temporary_text(req))
                self.assertNotIn("Stored note", req.system_prompt)
                if req.func_tool:
                    self.assertIsNone(req.func_tool.get_tool(READ))
                    self.assertIsNone(req.func_tool.get_tool(SAVE))

    async def test_role_tool_filters_apply_to_state(self):
        for tools in (
            f'enable=["{READ}"]',
            f'enable=["{READ}","{SAVE}"]\ndisable=["{SAVE}"]',
        ):
            with self.subTest(tools=tools):
                self.write_card(tools=f"[tools]\n{tools}")
                req, _ = await self.request()
                self.assertIsNotNone(req.func_tool.get_tool(READ))
                self.assertIsNone(req.func_tool.get_tool(SAVE))

    async def test_private_admin_role_and_reused_request(self):
        self.access.write_text(
            '[roles.museum]\nenabled=true\nvisibility="private"\nplatforms=["qq"]\n'
        )
        await self.save(await self.request(admin=True), "Restricted")
        for opts in (
            {},
            {"admin": True, "block_admin": True},
            {"admin": True, "group": "hall"},
            {"admin": True, "platform": "telegram"},
            {"admin": True, "source": "plugin"},
        ):
            req, ctx = await self.request(admin=True)
            self.assertIn("Restricted", self.temporary_text(req))
            denied, other = await self.request(**opts)
            self.assertNotIn("Sample museum", denied.system_prompt)
            await self.plugin.inject_persona(other.context.event, req)
            self.assertNotIn("Sample museum", req.system_prompt)
            self.assertNotIn("Restricted", self.temporary_text(req))
            self.assertTrue(req.system_prompt.startswith("Existing"))
            self.assertFalse(req.func_tool and req.func_tool.get_tool(READ))
            self.assertFalse(req.func_tool and req.func_tool.get_tool(SAVE))

    async def test_snapshot_conflicts_bad_arguments_and_paging(self):
        req, ctx = turn = await self.request()
        await self.save(turn, "First")
        write = req.func_tool.get_tool(SAVE).call
        read = req.func_tool.get_tool(READ).call
        for bad in (
            {"revision": 0},
            {"revision": True},
            {"text": "界" * 3000},
            {"namespace": "other"},
            {"key": "\n"},
        ):
            args = {"scope": "session", "key": "state", "text": "Next", "revision": 1}
            self.assertTrue((await write(ctx, **(args | bad))).startswith("error:"))
        self.assertEqual((await self.read(turn))["text"], "First")
        modified = await write(
            ctx, scope="session", key="state", text="Next", revision=1
        )
        self.assertEqual(json.loads(modified)["revision"], 2)
        for i in range(6):
            await self.save(turn, "Blue " + str(i), key=f"item{i}")
        first = json.loads(await read(ctx, scope="session", query="Blue"))
        self.assertEqual(first["next_offset"], 5)
        second = json.loads(await read(ctx, scope="session", query="Blue", offset=5))
        self.assertEqual(second["records"][0]["text"], "Blue 0")
        self.assertIsNone(second["next_offset"])
