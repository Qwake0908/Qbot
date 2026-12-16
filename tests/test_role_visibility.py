"""Exercise role commands and prompt injection with synthetic AstrBot chats."""

import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ACCESS = """[roles.museum]
enabled = true
visibility = "private"
platforms = ["qq"]
users = ["demo:vip"]

[roles.gallery]
enabled = true
visibility = "restricted"
platforms = ["qq"]
groups = ["demo:group"]

[roles.closed]
enabled = false
visibility = "private"
platforms = ["qq"]
users = ["demo:vip"]
"""


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class RoleVisibilityTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        entry = importlib.import_module(f"{root.name}.main")
        config = {"advanced_users": ["demo:vip", "demo:other", "second:vip"]}
        self.plugin = entry.QbotPlugin(Mock(), config)
        self.plugin.data_dir = Path(tmp)
        store = {}
        self.plugin.get_kv_data = AsyncMock(side_effect=store.get)
        self.plugin.put_kv_data = AsyncMock(side_effect=store.__setitem__)

        root = self.plugin.data_dir / "library"
        for role in ("assistant", "museum", "gallery", "closed", "unlisted"):
            folder = root / "roles" / role
            (folder / "prompts").mkdir(parents=True)
            (folder / "prompts/intro.md").write_text(f"Sample prompt for {role}")
            (folder / "role.toml").write_text(
                f'id = "{role}"\nname = "{role}"\nmodules = ["intro"]\n'
            )
        self.access = root / "access.toml"
        self.access.write_text(ACCESS)

    def event(
        self,
        text,
        *,
        user="vip",
        admin=False,
        group="",
        instance="demo",
        platform="qq_official",
    ):
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.group_id = group
        msg.sender = MessageMember(user_id=user, nickname="vip")
        msg.message = []
        meta = PlatformMetadata(platform, "test", instance)
        event = AstrMessageEvent(text, msg, meta, group or user)
        event.role = "admin" if admin else "member"
        event.is_at_or_wake_command = True
        return event

    async def command(self, text, **chat):
        handler = {
            "角色列表": self.plugin.list_roles,
            "当前角色": self.plugin.current_role,
            "切换角色": self.plugin.switch_role,
        }[text.split()[0]]
        result = await handler(self.event(text, **chat))
        return "".join(part.text for part in result.chain)

    async def check_active(self, role, **chat):
        from astrbot.api.provider import ProviderRequest

        current = await self.command("当前角色", **chat)
        self.assertIn(role, current)
        event = self.event("Hello", **chat)
        req = ProviderRequest(prompt="Hello", system_prompt="Existing")
        await self.plugin.prepare_qq_reply(event)
        await self.plugin.inject_persona(event, req)
        self.assertIn("Existing", req.system_prompt)
        self.assertIn(f"Sample prompt for {role}", req.system_prompt)
        if role != "museum":
            self.assertNotIn("museum", current)
            self.assertNotIn("Sample prompt for museum", req.system_prompt)

    async def test_allowlist_and_live_revocation(self):
        roles = await self.command("角色列表")
        self.assertIn("assistant", roles)
        self.assertIn("museum", roles)
        for hidden in ("unlisted", "closed", "gallery", "Sample prompt"):
            self.assertNotIn(hidden, roles)
        await self.command("切换角色 museum")
        await self.check_active("museum")
        await self.check_active("assistant", instance="second")
        self.access.write_text(ACCESS.replace("demo:vip", "demo:other"))
        self.assertNotIn("museum", await self.command("角色列表"))
        await self.check_active("assistant")

    async def test_admin_promotion_and_demotion(self):
        chat = {"user": "other"}
        self.assertNotIn("museum", await self.command("角色列表", **chat))
        self.assertEqual(
            await self.command("切换角色 museum", **chat),
            await self.command("切换角色 missing", **chat),
        )
        self.plugin.put_kv_data.assert_not_awaited()
        roles = await self.command("角色列表", admin=True, **chat)
        self.assertIn("museum", roles)
        self.assertNotIn("closed", roles)
        await self.command("切换角色 museum", admin=True, **chat)
        await self.check_active("museum", admin=True, **chat)
        await self.check_active("assistant", **chat)

    async def test_admin_cannot_override_platform_or_group_boundaries(self):
        for chat in (
            {"platform": "telegram"},
            {"group": "group"},
            {"group": "elsewhere"},
        ):
            with self.subTest(chat=chat):
                roles = await self.command("角色列表", admin=True, **chat)
                self.assertNotIn("museum", roles)
                self.assertEqual("gallery" in roles, chat.get("group") == "group")
                await self.command("切换角色 museum", admin=True, **chat)
                await self.check_active("assistant", admin=True, **chat)
        self.plugin.put_kv_data.assert_not_awaited()
        await self.command("切换角色 gallery", group="group", admin=True)
        await self.check_active("gallery", group="group", user="member")
        await self.check_active("assistant", group="elsewhere", user="member")

    async def test_only_human_admin_can_use_admin_only_private_default(self):
        from astrbot.api.provider import ProviderRequest

        self.access.write_text(ACCESS.replace('users = ["demo:vip"]', "users = []"))
        (self.access.parent / "config.toml").write_text('default_role = "museum"')
        await self.check_active(
            "museum", user="owner", admin=True, platform="qq_official_webhook"
        )
        await self.check_active("assistant", user="vip")
        await self.check_active("assistant", user="owner", admin=True, group="group")
        for source in ("cron", "plugin", "background_task"):
            event = self.event("Hello", user="owner", admin=True)
            event.source = source
            event.event_kind = "agent_wakeup"
            request = ProviderRequest()
            await self.plugin.inject_persona(event, request)
            self.assertIn("Sample prompt for assistant", request.system_prompt)
            self.assertNotIn("museum", request.system_prompt)

    async def test_no_implicit_qq_access_to_telegram_private_role(self):
        self.access.write_text(
            '[roles.museum]\nenabled=true\nvisibility="private"\nplatforms=["telegram"]'
        )
        chat = {"admin": True, "user": "owner"}
        self.assertNotIn("museum", await self.command("角色列表", **chat))
        self.assertIn(
            "museum", await self.command("角色列表", platform="telegram", **chat)
        )
        await self.command("切换角色 museum", platform="telegram", **chat)
        await self.check_active("museum", platform="telegram", **chat)
        await self.check_active("assistant", **chat)
        await self.check_active("assistant", platform="telegram", group="group", **chat)
        self.access.write_text("[roles.museum]\nenabled=false")
        await self.check_active("assistant", platform="telegram", **chat)

    async def test_revocation_also_blocks_local_assets(self):
        from astrbot.api.provider import ProviderRequest

        folder = self.access.parent / "roles/museum"
        with (folder / "role.toml").open("a") as stream:
            stream.write('resources = ["guide.md"]\n')
        (folder / "resources").mkdir()
        (folder / "resources/guide.md").write_text("Private museum guide")
        await self.command("切换角色 museum")
        allowed = ProviderRequest()
        await self.plugin.inject_persona(self.event("Hello"), allowed)
        self.assertIsNotNone(allowed.func_tool.get_tool("qbot_read_resource"))
        self.access.unlink()
        denied = ProviderRequest()
        await self.plugin.inject_persona(self.event("Hello"), denied)
        self.assertIsNone(denied.func_tool)
        self.assertNotIn("museum", denied.system_prompt)
        self.assertIn("assistant", denied.system_prompt)
