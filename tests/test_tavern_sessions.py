"""Test the native conversation manager and provider hooks without an external bot."""

import asyncio
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.import_v3 import import_cards


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class TavernFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=str(self.root)))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.main = importlib.import_module(f"{root.name}.main")
        from astrbot.core.conversation_mgr import ConversationManager
        from astrbot.core.db.sqlite import SQLiteDatabase
        from astrbot.core.utils.shared_preferences import SharedPreferences

        db = SQLiteDatabase(str(self.root / "test.db"))
        self.addAsyncCleanup(db.engine.dispose)
        await db.initialize()
        prefs = SharedPreferences(db, str(self.root / "prefs.json"))
        await prefs.initialize()
        self.addAsyncCleanup(prefs.close)
        self.enterContext(patch("astrbot.core.conversation_mgr.sp", prefs))
        self.enterContext(patch("astrbot.core.utils.plugin_kv_store.sp", prefs))
        self.manager = ConversationManager(db)
        self.plugin = self.main.QbotPlugin(SimpleNamespace(conversations=self.manager), {})
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.plugin_id = "test/tavern"
        self.plugin.data_dir = self.root
        self.access = self.root / "library/access.toml"
        paths = []
        for role in ("ferry", "train"):
            card = self.root / f"{role}.v3.json"
            card.write_text(
                json.dumps(
                    {
                        "spec": "chara_card_v3",
                        "spec_version": "3.0",
                        "data": {
                            "name": role,
                            "description": "Guide " + role,
                            "first_mes": "Welcome to {{char}}, {{user}}",
                            "alternate_greetings": ["Next stop: {{char}}"],
                            "mes_example": "<START>\n{{user}}: Hello\n{{char}}: Hi",
                            "character_book": {
                                "entries": [
                                    {
                                        "keys": ["map"],
                                        "content": "Northern route",
                                        "position": "after_char",
                                    },
                                ]
                            },
                        },
                    }
                )
            )
            paths.append(str(card))
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, paths, apply=True)
        self.origin = self.event().unified_msg_origin

    def event(
        self,
        text="hello",
        *,
        uid="123",
        group="",
        instance="one",
        platform="qq_official",
        admin=True,
        session=None,
        mid="",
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
        msg.group_id, msg.self_id, msg.message_id = group, "bot", mid
        msg.sender = MessageMember(user_id=uid, nickname="  Pat\nLee ")
        msg.message = []
        meta = PlatformMetadata(platform, "test", instance)
        event = AstrMessageEvent(text, msg, meta, session or group or uid)
        event.role = "admin" if admin else "member"
        event.is_at_or_wake_command = True
        return event

    async def switch(self, target, **kw):
        event = self.event("切换角色 " + target, **kw)
        result = await self.plugin.switch_role(event)
        return result.chain[0].text

    async def current(self, origin=None):
        origin = origin or self.origin
        cid = await self.manager.get_curr_conversation_id(origin)
        return await self.manager.get_conversation(origin, cid) if cid else None

    async def request(self, event, conversation=None):
        from astrbot.api import FunctionTool, ToolSet
        from astrbot.api.provider import ProviderRequest

        conversation = conversation or await self.current(event.unified_msg_origin)
        tools = ToolSet(tools=[FunctionTool(name="test", description="stub", parameters={})])
        req = ProviderRequest(
            system_prompt="base",
            prompt=event.message_str,
            conversation=conversation,
            contexts=json.loads(conversation.history),
            func_tool=tools,
        )
        await self.plugin.inject_persona(event, req)
        return req

    async def command(self, text, **kw):
        event = self.event(text, **kw)
        response = await self.plugin.tavern_command(event)
        return response.chain[0].text

    async def append(self, *lines):
        current = await self.current()
        history = json.loads(current.history)
        for index, text in enumerate(lines):
            history.append({"role": "assistant" if index % 2 else "user", "content": text})
        await self.manager.update_conversation(self.origin, current.cid, history=history)


class TavernSessionTest(TavernFixture):
    async def test_open_resume_restore_assistant_and_ephemeral_lore(self):
        menu = (await self.plugin.list_roles(self.event("角色列表"))).chain[0].text
        self.assertIn("ferry · 2 个开场", menu)
        self.assertIn("/切换角色 标识 [开场编号]", menu)
        self.assertLessEqual(len(menu), 200)
        initial = [{"role": "user", "content": "before"}]
        assistant = await self.manager.new_conversation(self.origin, content=initial)
        self.assertIn("1 至 2", await self.switch("ferry 0"))
        self.assertIn("没有可选开场", await self.switch("assistant 1"))
        self.assertEqual((await self.current()).cid, assistant)
        self.assertEqual(await self.switch("ferry"), "Welcome to ferry, Pat Lee")
        first = await self.current()
        self.assertNotEqual(first.cid, assistant)
        event = self.event("map")
        await self.plugin.prepare_qq_reply(event)
        req = await self.request(event)
        await self.plugin.inject_persona(event, req)
        self.assertFalse(event.is_stopped())
        self.assertEqual(req.system_prompt.count("Northern route"), 1)
        self.assertEqual(req.system_prompt.count("Pat Lee: Hello"), 1)
        self.assertIsNone(req.func_tool)
        self.assertEqual(
            req.contexts, [{"role": "assistant", "content": "Welcome to ferry, Pat Lee"}]
        )
        self.assertEqual(json.loads((await self.current()).history), req.contexts)
        await self.switch("train 2")
        second = await self.current()
        self.assertNotEqual(first.cid, second.cid)
        other = self.event()
        await self.plugin.prepare_qq_reply(other)
        req = await self.request(other)
        self.assertNotIn("Northern route", req.system_prompt)
        self.assertNotIn("ferry", req.system_prompt)
        self.assertIn("已切换", await self.switch("ferry"))
        self.assertEqual((await self.current()).cid, first.cid)
        self.assertIn("默认", await self.switch("默认"))
        self.assertEqual((await self.current()).cid, assistant)
        self.assertEqual(json.loads((await self.current()).history), initial)

    async def test_idempotent_retries_races_and_new_opening(self):
        replies = await asyncio.gather(*(self.switch("train 2", mid="one") for _ in range(3)))
        self.assertEqual(replies.count("Next stop: train"), 1)
        self.assertEqual(sum("未重复执行" in r for r in replies), 2)
        cid = (await self.current()).cid
        self.assertEqual(await self.switch("train 2", mid="two"), "Next stop: train")
        self.assertNotEqual((await self.current()).cid, cid)
        await self.switch("ferry")
        active = await self.current()
        self.assertIn("未重复执行", await self.switch("train 2", mid="one"))
        self.assertEqual((await self.current()).cid, active.cid)
        self.assertEqual(await self.plugin.roles.selected(self.event()), "ferry")

    async def test_same_account_different_platforms_groups_and_isolated_members(self):
        qq = self.event()
        tg = self.event(platform="telegram", instance="two")
        webhook = self.event(platform="qq_official_webhook", instance="three")
        await self.switch("ferry")
        await self.switch("train", platform="telegram", instance="two")
        self.assertEqual(await self.plugin.roles.selected(qq), "ferry")
        self.assertEqual(await self.plugin.roles.selected(tg), "train")
        self.assertIsNone(await self.plugin.roles.selected(webhook))
        self.assertIsNone(await self.plugin.roles.selected(self.event(uid="456")))
        self.assertIn("不可用", await self.switch("train", group="123"))
        self.assertIn("仅管理员", await self.switch("train", group="123", admin=False))
        self.assertIsNone(await self.current(self.event(group="123").unified_msg_origin))
        self.access.write_text(
            '[roles.train]\nenabled=true\nplatforms=["qq"]\nvisibility="restricted"\ngroups=["one:123"]'
        )
        self.assertIn("不可用", await self.switch("train", group="456"))
        await self.switch("train", group="123")
        group = self.event(group="123", uid="456", admin=False)
        self.assertEqual(await self.plugin.roles.selected(group), "train")
        isolated = self.event(group="123", uid="456", session="123:456", admin=False)
        await self.plugin.prepare_qq_reply(isolated)
        self.assertFalse(isolated.is_stopped())
        self.assertEqual(json.loads((await self.current(isolated.unified_msg_origin)).history), [])
        current_ids = {
            (await self.current(e.unified_msg_origin)).cid for e in (group, isolated, tg, qq)
        }
        self.assertEqual(len(current_ids), 4)

    async def test_revoke_after_prepare_blocks_injection_and_restores_assistant(self):
        saved = await self.manager.new_conversation(self.origin)
        await self.switch("train")
        event = self.event()
        await self.plugin.prepare_qq_reply(event)
        self.access.write_text("[roles.train]\nenabled=false")
        req = await self.request(event)
        self.assertTrue(event.is_stopped())
        self.assertEqual(req.system_prompt, "base")
        next_event = self.event()
        await self.plugin.prepare_qq_reply(next_event)
        self.assertEqual((await self.current()).cid, saved)
        self.assertNotIn("Guide train", (await self.request(next_event)).system_prompt)
        self.assertFalse(next_event.is_stopped())

    async def test_update_keeps_conversation_but_invalidates_old_prompt(self):
        await self.switch("ferry")
        event = self.event()
        await self.plugin.prepare_qq_reply(event)
        previous = await self.current()
        path = self.root / "ferry.v3.json"
        card = json.loads(path.read_bytes())
        card["data"]["description"] = "Updated identity"
        path.write_text(json.dumps(card))
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, [str(path)], apply=True, replace=True)
        req = await self.request(event)
        self.assertTrue(event.is_stopped())
        self.assertEqual(req.system_prompt, "base")
        next_event = self.event()
        await self.plugin.prepare_qq_reply(next_event)
        req = await self.request(next_event)
        self.assertFalse(next_event.is_stopped())
        self.assertIn("Updated identity", req.system_prompt)
        self.assertEqual(req.conversation.cid, previous.cid)
        self.assertEqual(req.conversation.history, previous.history)

    async def test_late_turn_cannot_enter_another_opening_or_use_a_foreign_cid(self):
        await self.switch("ferry")
        waiting = self.event()
        await self.plugin.prepare_qq_reply(waiting)
        await self.switch("ferry 2")
        req = await self.request(waiting)
        self.assertTrue(waiting.is_stopped())
        self.assertEqual(req.system_prompt, "base")
        now = self.event()
        await self.plugin.prepare_qq_reply(now)
        conv = await self.current()
        conv.user_id = self.event(uid="other").unified_msg_origin
        req = await self.request(now, conv)
        self.assertTrue(now.is_stopped())
        self.assertEqual(req.system_prompt, "base")

    async def test_native_blank_chat_is_adopted_only_for_the_current_role(self):
        await self.switch("train")
        blank = await self.manager.new_conversation(self.origin)
        await self.plugin.prepare_qq_reply(self.event())
        self.assertEqual((await self.current()).cid, blank)
        await self.manager.new_conversation(
            self.origin, content=[{"role": "user", "content": "unknown"}]
        )
        await self.plugin.prepare_qq_reply(self.event())
        self.assertEqual((await self.current()).cid, blank)
        await self.switch("ferry")
        await self.manager.delete_conversation(self.origin, blank)
        self.assertEqual(await self.switch("train"), "Welcome to train, Pat Lee")
        self.assertNotEqual((await self.current()).cid, blank)

    async def test_rollback_if_revoked_during_switch_or_selection_save_fails(self):
        await self.switch("train")
        original = await self.current()
        create = self.manager.new_conversation
        rules = self.access.read_bytes()

        async def revoke(*args, **kwargs):
            cid = await create(*args, **kwargs)
            self.access.write_text("[roles.ferry]\nenabled=false")
            return cid

        with patch.object(self.manager, "new_conversation", revoke):
            self.assertIn("不可用", await self.switch("ferry"))
        self.assertEqual((await self.current()).cid, original.cid)
        self.access.write_bytes(rules)
        save = self.plugin.put_kv_data

        async def fail(key, value):
            if key.startswith("role_v1_"):
                raise RuntimeError("test storage failure")
            await save(key, value)

        with patch.object(self.plugin, "put_kv_data", fail):
            self.assertIn("无法确认", await self.switch("ferry 2", mid="retry"))
        self.assertEqual((await self.current()).cid, original.cid)
        self.assertEqual(await self.plugin.roles.selected(self.event()), "train")
        self.assertEqual(await self.switch("ferry 2", mid="retry"), "Next stop: ferry")
        self.assertEqual(len(await self.manager.get_conversations(self.origin)), 2)
