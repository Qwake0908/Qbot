"""Offline QQ command checks with synthetic messages and a temporary Unix socket."""

import asyncio
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from qbot.commands import codex as commands

JOB = "01abcdef2345"
OWNER = "a" * 64


class CodexProtocolTest(unittest.IsolatedAsyncioTestCase):
    def test_request_fields_and_message_identity(self):
        prompt = '更新提示\n保留 "角色" 两字'
        command = f"codex 开发 {prompt}"
        request = commands._request(command, OWNER, "first")
        self.assertEqual(set(request), {"owner", "action", "request_id", "prompt"})
        self.assertEqual(request["action"], "start")
        self.assertEqual(request["prompt"], prompt)
        self.assertRegex(request["request_id"], "^[0-9a-f]{64}$")
        self.assertEqual(request, commands._request(command, OWNER, "first"))
        for owner, msg_id in [(OWNER, "next"), ("b" * 64, "first")]:
            other = commands._request(command, owner, msg_id)
            self.assertNotEqual(request["request_id"], other["request_id"])
        self.assertIsInstance(commands._request(command, OWNER, None), str)
        for verb, action in (
            ("状态", "status"),
            ("结果", "result"),
            ("取消", "cancel"),
            ("应用", "apply"),
        ):
            expected = {"action": action, "owner": OWNER}
            if action in ("status", "result"):
                self.assertEqual(
                    commands._request(f"codex {verb}", OWNER, None), expected
                )
            self.assertEqual(
                commands._request(f"codex {verb} {JOB}", OWNER, None),
                {**expected, "job_id": JOB},
            )

    def test_explicit_actions_and_limits(self):
        for arg in (
            "",
            "帮助",
            "未知",
            "开发",
            "开发 \x00",
            "开发 " + "字" * 4001,
            "应用",
            "取消",
            "取消 1234",
            "结果 ../",
            f"状态 {JOB} 多余",
            f"应用 {JOB.upper()}",
            f"取消 {JOB}0",
        ):
            with self.subTest(arg=arg[:20]):
                result = commands._request("codex " + arg, OWNER, "1")
                self.assertIsInstance(result, str)
        limit = commands._request("codex 开发 " + "字" * 4000, OWNER, "1")
        self.assertEqual(len(limit["prompt"]), 4000)

    async def exchange(self, response):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(tmp) / "codex.sock"
        payload = commands._request("codex 开发 首行\n下一行", OWNER, "message")
        received = []
        done = asyncio.Event()

        async def serve(reader, writer):
            try:
                received.append(await reader.readline())
                if response is None:
                    await reader.read()
                else:
                    writer.write(response)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
                done.set()

        async with await asyncio.start_unix_server(serve, path):
            result = await commands._exchange(path, payload)
            await asyncio.wait_for(done.wait(), timeout=2)
        self.assertEqual(len(received), 1)
        self.assertEqual(json.loads(received[0].decode()), payload)
        return result

    async def test_single_line_round_trip(self):
        result = await self.exchange('{"message":"已受理"}\n'.encode())
        self.assertEqual(result, "已受理")

    async def test_timeout_does_not_retry(self):
        with patch.object(commands, "_TIMEOUT", 0.1):
            result = await self.exchange(None)
        self.assertIn("超时", result)
        self.assertIn("/codex 状态", result)

    async def test_bad_or_partial_responses_do_not_escape(self):
        for response in (
            b'{"message":"private"}',
            b'{"message":"private","trace":true}\n',
            b'{"message":"private' + b"x" * 1000 + b'"}\n',
            b'{"message":"private\xff"}\n',
            b"private" + b"x" * 17000 + b"\n",
        ):
            result = await self.exchange(response)
            self.assertNotIn("private", result)
            self.assertIn("/codex 状态", result)


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class CodexAccessTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        self.root = Path(tmp)
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        policy = importlib.import_module(f"{root.name}.qbot.permissions")
        self.permissions = policy.Permissions({"advanced_users": ["demo:vip"]})
        self.send = self.enterContext(
            patch.object(commands, "_exchange", return_value="收到")
        )

    def event(self, text="codex 状态", *, user="owner", platform="qq_official"):
        from astrbot.api.message_components import At, Plain
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.FRIEND_MESSAGE
        msg.message_id = "synthetic-message"
        msg.sender = MessageMember(user_id=user, nickname="管理员")
        msg.self_id = "unknown_selfid"
        msg.message = [At(qq="qq_official"), Plain("/" + text)]
        meta = PlatformMetadata(platform, "QQ", "demo")
        event = AstrMessageEvent(text, msg, meta, user)
        event.role = "admin" if user == "owner" else "member"
        return event

    async def handle(self, event):
        return await commands.handle_codex(event, self.permissions, self.root)

    async def test_official_adapter_text_and_duplicate_delivery(self):
        from astrbot.api.platform import MessageType
        from astrbot.core.platform.sources.qqofficial import (
            qqofficial_platform_adapter as ws,
        )

        raw = ws.PatchedC2CMessage(
            Mock(),
            "event",
            {
                "id": "message",
                "author": {"user_openid": "owner"},
                "content": "/codex 开发 补充测试",
            },
        )
        msg = await ws.QQOfficialPlatformAdapter._parse_from_qqofficial(
            raw, MessageType.FRIEND_MESSAGE
        )
        for name in ("qq_official", "qq_official_webhook"):
            event = self.event(msg.message_str[1:], platform=name)
            event.message_obj = msg
            self.assertEqual(await self.handle(event), "收到")
            await self.handle(event)
            self.send.assert_awaited_once()
            path, payload = self.send.await_args.args
            self.assertEqual(path, self.root / "codex.sock")
            self.assertRegex(payload["owner"], "^[0-9a-f]{64}$")
            self.assertEqual(payload["prompt"], "补充测试")
            self.assertEqual(
                payload["request_id"], commands._digest(payload["owner"], "message")
            )
            self.send.reset_mock()

    async def test_untrusted_or_unknown_identities_never_connect(self):
        from astrbot.api.platform import MessageType

        group, unknown, mismatch, api = (self.event() for _ in range(4))
        group.message_obj.type = MessageType.GROUP_MESSAGE
        group.message_obj.group_id = "hall"
        unknown.message_obj.type = None
        mismatch.session_id = "another"
        api.set_extra("_api_key_allow_admin_role", False)
        denied = [
            object(),
            self.event(user="vip"),
            self.event(user="member"),
            self.event(user=""),
            self.event(platform="telegram"),
            group,
            unknown,
            mismatch,
            api,
        ]
        for source in ("cron", "plugin", "background_task"):
            wakeup = self.event()
            wakeup.source = source
            denied.append(wakeup)
        for event in denied:
            self.assertIn("管理员", await self.handle(event))
        with patch.object(
            self.permissions, "role", side_effect=RuntimeError("private")
        ):
            self.assertNotIn("private", await self.handle(self.event()))
        self.send.assert_not_awaited()

    async def test_only_direct_text_can_start_a_job(self):
        from astrbot.api.message_components import Forward, Plain, Reply

        for component in (
            Reply(id="reference"),
            Forward(id="forward"),
            Plain("another message"),
        ):
            event = self.event("codex 开发 补充测试")
            event.message_obj.message.insert(0, component)
            await self.handle(event)
        event = self.event("codex 开发 补充测试")
        event.message_obj.raw_message = SimpleNamespace(message_type=103)
        await self.handle(event)
        event.message_obj.raw_message = {"message_reference": {"message_id": "quote"}}
        await self.handle(event)
        event = self.event()
        event.message_str = "codex 开发 替换内容"
        await self.handle(event)
        self.assertIn("/codex 开发", await self.handle(self.event("codex 帮助")))
        self.send.assert_not_awaited()
