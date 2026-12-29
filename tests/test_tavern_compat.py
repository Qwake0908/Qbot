"""Migration and retained features share the same per-story authorization checks."""

import json

from test_tavern_sessions import TavernFixture


class UpgradeTests(TavernFixture):
    async def test_legacy_binding_and_blank_history_rebase(self):
        await self.switch("ferry")
        old = await self.current()
        await self.append("first", "reply", "second", "ok", "third", "reply")
        from hashlib import sha256

        key = "role_chats_v1_" + sha256(self.origin.encode()).hexdigest()
        state = await self.plugin.get_kv_data(key, None)
        await self.plugin.put_kv_data(key, {k: state[k] for k in ("links", "receipts", "active")})
        event = self.event()
        await self.plugin.prepare_qq_reply(event)
        self.assertEqual(old.cid, (await self.current()).cid)
        self.assertIn("剧情1", await self.command("剧情 列表"))
        self.assertIn("已记住", await self.command("记住 事实 船票有效"))
        await self.command("剧情 变量 潮位 8")
        await self.command("剧情 存档 夜间")
        await self.command("酒馆整理")
        new = await self.current()
        self.assertNotEqual(new.cid, old.cid)
        await self.manager.update_conversation(self.origin, new.cid, history=[])
        cleared = self.event("map")
        await self.plugin.prepare_qq_reply(cleared)
        req = await self.request(cleared)
        self.assertNotIn("早期对话摘要", req.system_prompt)
        self.assertNotIn("first", req.system_prompt)
        self.assertIn("船票有效", req.system_prompt)
        self.assertIn("潮位 = 8", await self.command("剧情 变量"))
        self.assertIn("夜间", await self.command("剧情 存档列表"))

    async def test_same_native_role_state_tools_are_scoped_and_denied_after_switch(self):
        from unittest.mock import Mock

        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.star import Context

        path = self.root / "library/roles/ferry/role.toml"
        path.write_text(
            path.read_text().replace(
                "enable = []",
                'enable = ["qbot_read_state","qbot_save_state"]\n[features]\nrole_state=true',
            )
        )
        await self.switch("ferry")

        async def turn():
            event = self.event()
            await self.plugin.prepare_qq_reply(event)
            request = await self.request(event)
            context = AgentContextWrapper(context=AstrAgentContext(Mock(spec=Context), event))
            return request, context

        first, ctx = await turn()
        save = first.func_tool.get_tool("qbot_save_state")
        for name in ("session", "member"):
            result = await save.call(ctx, scope=name, key="state", text=name + " x", revision=0)
            self.assertTrue(json.loads(result)["saved"])
        await self.command("剧情 存档 出发")
        await self.command("剧情 新建 另一个")
        result = await save.call(ctx, scope="session", key="state", text="late", revision=1)
        self.assertIn("无权", result)
        second, ctx2 = await turn()
        read = second.func_tool.get_tool("qbot_read_state")
        for name in ("session", "member"):
            result = await read.call(ctx2, scope=name, key="state")
            self.assertIsNone(json.loads(result)["text"])
        await self.command("剧情 读档 出发")
        third, ctx3 = await turn()
        read = third.func_tool.get_tool("qbot_read_state")
        for name in ("session", "member"):
            result = await read.call(ctx3, scope=name, key="state")
            self.assertEqual(json.loads(result)["text"], name + " x")

    async def test_inline_explicit_memory_requires_current_human_and_stream_preference_is_local(
        self,
    ):
        self.assertIsNone(await self.plugin.inline_memory(self.event("@记住：测试文字")))
        await self.switch("ferry")
        self.assertIsNone(
            await self.plugin.inline_memory(self.event("@记住：无权文字", admin=False))
        )
        result = await self.plugin.inline_memory(self.event("@记住：我讨厌台风"))
        self.assertIn("已记住", result.chain[0].text)
        self.assertIn("台风", await self.command("记忆 核心"))
        self.assertNotIn("无权文字", await self.command("记忆"))
        self.assertIn("开启", await self.command("酒馆流式 开"))
        event = self.event()
        await self.plugin.prepare_qq_reply(event)
        self.assertIs(event.get_extra("enable_streaming"), True)
        await self.switch("train")
        other = self.event()
        await self.plugin.prepare_qq_reply(other)
        self.assertIsNone(other.get_extra("enable_streaming"))

    async def test_admin_only_diagnostics_advanced_can_manage_own_journal(self):
        self.plugin.config["advanced_users"] = ["one:123"]
        self.access.write_text('[roles.ferry]\nenabled=true\nvisibility="public"\nplatforms=["qq"]')
        await self.switch("ferry", admin=False)
        for cmd in ("酒馆体检", "酒馆模拟 文字", "酒馆任务", "酒馆诊断"):
            self.assertIn("权限", await self.command(cmd, admin=False))
        self.assertIn("已记住", await self.command("记住 我的船", admin=False))
        forged = self.event("记忆")
        forged.set_extra("_api_key_allow_admin_role", False)
        self.assertNotIn("我的船", (await self.plugin.tavern_command(forged)).chain[0].text)

    async def test_stale_owner_or_forged_group_cannot_read_snapshot(self):
        await self.switch("ferry")
        await self.command("记住 甲板")
        wrong_bot = self.event("记忆")
        wrong_bot.message_obj.self_id = "wrong"
        reply = await self.plugin.tavern_command(wrong_bot)
        self.assertNotIn("甲板", reply.chain[0].text)
        await self.plugin.prepare_qq_reply(wrong_bot)
        self.assertTrue(wrong_bot.is_stopped())
        self.assertIn("甲板", await self.command("记忆"))
        self.assertIn("仅管理员", await self.command("记忆", group="other", session="123"))

    async def test_qq_group_adapter_with_and_without_mention_preserves_story(self):
        import asyncio
        from unittest.mock import Mock, patch

        from astrbot.api.platform import MessageType
        from astrbot.core.platform.sources.qqofficial import (
            qqofficial_platform_adapter as ws,
        )
        from astrbot.core.platform.sources.qqofficial_webhook import (
            qo_webhook_adapter as wh,
        )

        self.access.write_text('[roles.ferry]\nenabled=true\nvisibility="public"\nplatforms=["qq"]')

        async def make(module, cls, instance, command, mentioned):
            raw = ws.PatchedGroupMessage(
                Mock(),
                "event",
                {
                    "id": str(mentioned),
                    "author": {"member_openid": "user"},
                    "group_openid": "group",
                    "content": ("<@!bot> " if mentioned else "") + command,
                    "mentions": [{"id": "bot", "is_you": True, "bot": True}] if mentioned else [],
                },
            )
            msg = await ws.QQOfficialPlatformAdapter._parse_from_qqofficial(
                raw, MessageType.GROUP_MESSAGE
            )
            msg.group_id = msg.session_id = "group"
            with patch.object(module, "botClient", return_value=Mock()):
                config = {
                    "id": instance,
                    "appid": "123",
                    "secret": "synthetic",
                    "enable_group_c2c": True,
                    "enable_guild_direct_message": False,
                }
                event = cls(config, {}, asyncio.Queue()).create_event(msg)
            event.is_at_or_wake_command = True
            event.role = "admin"
            return event

        ids = []
        for module, cls, instance in [
            (ws, ws.QQOfficialPlatformAdapter, "first"),
            (wh, wh.QQOfficialWebhookPlatformAdapter, "second"),
        ]:
            start = await make(module, cls, instance, "切换角色 ferry", True)
            self.assertIn("Welcome", (await self.plugin.switch_role(start)).chain[0].text)
            other = await make(module, cls, instance, "map", False)
            self.assertNotEqual(other.get_self_id(), start.get_self_id())
            await self.plugin.prepare_qq_reply(other)
            self.assertFalse(other.is_stopped())
            req = await self.request(other)
            ids.append(req.conversation.cid)
            self.assertIn("Northern route", req.system_prompt)
        self.assertNotEqual(*ids)

    async def unbound_legacy_selection(self):
        # A text role has been replaced in place. Only the old role choice survives.
        from importlib import import_module

        sessions = import_module(self.main.__package__ + ".qbot.roles.sessions")
        await self.plugin.put_kv_data(sessions._session_key(self.event()), "ferry")
        history = [{"role": "user", "content": "旧角色专属的对话"}]
        return await self.manager.new_conversation(self.origin, content=history)

    async def test_replaced_text_role_first_turn_cannot_relabel_old_chat_as_assistant(self):
        old = await self.unbound_legacy_selection()
        msg = self.event()
        await self.plugin.prepare_qq_reply(msg)
        self.assertFalse(msg.is_stopped())
        first = await self.request(msg)
        self.assertEqual(first.contexts, [])
        self.assertNotEqual(first.conversation.cid, old)
        self.assertIn("默认", await self.switch("默认"))
        self.assertNotEqual((await self.current()).cid, old)
        self.assertEqual(json.loads((await self.current()).history), [])
        self.assertIn("已切换", await self.switch("ferry"))
        self.assertEqual((await self.current()).cid, first.conversation.cid)
        archived = await self.manager.get_conversation(self.origin, old)
        self.assertEqual(
            json.loads(archived.history), [{"role": "user", "content": "旧角色专属的对话"}]
        )

    async def test_replaced_text_role_first_switch_to_assistant_is_also_isolated(self):
        old = await self.unbound_legacy_selection()
        self.assertIn("默认", await self.switch("默认"))
        assistant = await self.current()
        self.assertNotEqual(assistant.cid, old)
        self.assertEqual(json.loads(assistant.history), [])
        self.assertIn("Welcome", await self.switch("ferry"))
        self.assertNotIn((await self.current()).cid, (old, assistant.cid))
        await self.switch("默认")
        self.assertEqual((await self.current()).cid, assistant.cid)

    async def test_revoked_unbound_role_cannot_leak_history_to_fallback(self):
        old = await self.unbound_legacy_selection()
        self.access.write_text("[roles.ferry]\nenabled=false")
        msg = self.event()
        await self.plugin.prepare_qq_reply(msg)
        self.assertFalse(msg.is_stopped())
        req = await self.request(msg)
        self.assertNotEqual(req.conversation.cid, old)
        self.assertEqual(req.contexts, [])
        self.assertNotIn("Guide ferry", req.system_prompt)
