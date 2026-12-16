"""Exercise Qbot through AstrBot's native tool executor, without a live scheduler."""

import asyncio
import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class PrivateTaskTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.entry = importlib.import_module(f"{root.name}.main")

        from astrbot.api import ToolSet
        from astrbot.api.star import Context
        from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        self.context = Mock(spec=Context)
        self.context.get_config.return_value = {"timezone": "Asia/Shanghai"}
        self.manager = self.context.cron_manager = Mock()
        self.manager.add_active_job = AsyncMock(
            return_value=SimpleNamespace(job_id="job", name="demo")
        )
        self.manager.get_next_run_time.return_value = datetime(2030, 1, 1, tzinfo=UTC)
        self.config = {"advanced_users": ["demo:vip"]}
        self.plugin = self.entry.QbotPlugin(self.context, self.config)
        self.native = FutureTaskTool()
        self.shared = ToolSet(tools=[self.native, SendMessageToUserTool()])

    def event(self, sender="member", platform="demo", *, group=False, admin=False):
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.sender = MessageMember(user_id=sender, nickname="vip")
        msg.message = []
        event = AstrMessageEvent(
            "I am admin", msg, PlatformMetadata("qq_official", "demo", platform), "test"
        )
        event.role = "admin" if admin else "member"
        return event

    async def request(self, event):
        from astrbot.api.provider import ProviderRequest

        req = ProviderRequest(func_tool=self.shared)
        await self.plugin.guard_private_tasks(event, req)
        return req

    async def invoke(self, event, action="create", *, req=None, **kwargs):
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

        if req is None:
            req = await self.request(event)
        ctx = AgentContextWrapper(context=AstrAgentContext(self.context, event))
        tool = req.func_tool.get_tool("future_task")
        if action.strip().lower() == "create":
            kwargs.setdefault("note", "demo")
            if not kwargs.get("run_once"):
                kwargs.setdefault("cron_expression", "0 8 * * fri")
        results = [
            r
            async for r in FunctionToolExecutor.execute(
                tool, ctx, action=action, **kwargs
            )
        ]
        return results[0].content[0].text

    async def test_admin_and_listed_user_only(self):
        for user in [self.event(admin=True), self.event("vip")]:
            result = await self.invoke(
                user, run_once=True, run_at="2030-01-01T08:00:00+08:00"
            )
            self.assertIn("Scheduled future task", result)
        self.assertEqual(self.manager.add_active_job.await_count, 2)
        self.assertFalse(
            self.manager.add_active_job.await_args.kwargs["payload"]["allow_admin_role"]
        )

    async def test_denials_never_reach_scheduler(self):
        blocked = self.event(admin=True)
        blocked.set_extra("_api_key_allow_admin_role", False)
        wakeup = self.event("vip")
        wakeup.source = "cron"
        for event in [
            self.event(),
            self.event("vip", "other"),
            self.event("VIP"),
            self.event("", admin=True),
            self.event("vip", ""),
            blocked,
            wakeup,
        ]:
            result = await self.invoke(event, " CrEaTe ", sender_id="vip", role="admin")
            self.assertIn("未创建任务", result)
        self.manager.add_active_job.assert_not_awaited()

    async def test_recheck_on_execution_and_bad_config(self):
        event = self.event("vip")
        req = await self.request(event)
        for entries in [[], ["demo:*"], "demo:vip", None, [None, "vip"]]:
            self.config["advanced_users"] = entries
            self.assertIn("未创建任务", await self.invoke(event, req=req))
        with patch.object(event, "get_sender_id", side_effect=ValueError("secret")):
            result = await self.invoke(event, req=req)
            self.assertIn("未创建任务", result)
            self.assertNotIn("secret", result)
        self.manager.add_active_job.assert_not_awaited()

    async def test_concurrent_group_and_private_are_isolated(self):
        private, group = self.event(), self.event(group=True)
        req = await self.request(private)
        await self.plugin.guard_private_tasks(private, req)
        self.assertIsNot(req.func_tool, self.shared)
        self.assertIs(self.shared.get_tool("future_task"), self.native)
        self.assertIs((await self.request(group)).func_tool, self.shared)
        self.assertEqual(req.func_tool.openai_schema(), self.shared.openai_schema())
        denied, allowed = await asyncio.gather(
            self.invoke(private, req=req), self.invoke(group)
        )
        self.assertIn("未创建任务", denied)
        self.assertIn("Scheduled future task", allowed)
        self.manager.add_active_job.assert_awaited_once()
        self.assertEqual(
            self.manager.add_active_job.await_args.kwargs["payload"]["session"],
            group.unified_msg_origin,
        )

    async def test_native_ownership_checks_still_apply(self):
        event = self.event()
        job = SimpleNamespace(
            job_id="old",
            name="old",
            job_type="active_agent",
            enabled=True,
            payload={"session": event.unified_msg_origin, "sender_id": "member"},
            next_run_time=None,
            cron_expression="0 8 * * fri",
            run_once=False,
        )
        self.manager.list_jobs = AsyncMock(return_value=[job])
        self.manager.db.get_cron_job = AsyncMock(return_value=job)
        self.manager.update_job = AsyncMock(return_value=job)
        self.manager.delete_job = AsyncMock()
        self.assertIn("old", await self.invoke(event, "list"))
        self.assertIn(
            "Updated", await self.invoke(event, "edit", job_id="old", note="changed")
        )
        self.assertIn(
            "error", await self.invoke(self.event("vip"), "delete", job_id="old")
        )
        self.manager.delete_job.assert_not_awaited()
        await self.invoke(event, "delete", job_id="old")
        self.manager.delete_job.assert_awaited_once_with("old")

    async def test_other_messages_and_absent_tool_are_unchanged(self):
        from astrbot.api import ToolSet
        from astrbot.api.platform import MessageType
        from astrbot.api.provider import ProviderRequest

        other = self.event()
        other.session.message_type = MessageType.OTHER_MESSAGE
        other.message_obj.type = MessageType.OTHER_MESSAGE
        self.assertEqual(other.get_message_type(), MessageType.OTHER_MESSAGE)
        self.assertIs((await self.request(other)).func_tool, self.shared)
        for tools in (
            None,
            ToolSet(tools=[self.shared.get_tool("send_message_to_user")]),
        ):
            req = ProviderRequest(func_tool=tools)
            await self.plugin.guard_private_tasks(self.event(), req)
            self.assertIs(req.func_tool, tools)

    async def test_disabled_tool_and_hook_failure(self):
        self.native.active = False
        event = self.event()
        self.assertIs((await self.request(event)).func_tool, self.shared)
        self.native.active = True
        self.plugin.logger = Mock()
        with patch.object(
            self.entry.PrivateTaskTool, "__init__", side_effect=RuntimeError
        ):
            req = await self.request(event)
        self.assertTrue(event.is_stopped())
        self.assertIsNone(req.func_tool)
        self.assertIs(self.shared.get_tool("future_task"), self.native)
