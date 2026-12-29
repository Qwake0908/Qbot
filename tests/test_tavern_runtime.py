"""Exercise optional providers, request-scoped traces and memory through host hooks."""

import asyncio
import io
import json
import shutil
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_tavern_library import SAMPLE
from test_tavern_sessions import TavernFixture

from scripts.import_v3 import import_cards


class RuntimeTests(TavernFixture):
    async def setup_role(self, settings="", memory="review", *, threshold=16000):
        folder = self.root / "assets"
        shutil.copytree(SAMPLE, folder)
        text = (
            (folder / "settings.toml")
            .read_text()
            .replace('memory = "review"', f'memory = "{memory}"')
        )
        text = text.replace("16000", str(threshold))
        if "use_host_kb" in settings:
            text = text.replace('["grp:port"]', '["grp:port", "kb:port/tickets.md"]')
            settings = settings.replace("use_host_kb", "")
        (folder / "settings.toml").write_text(text + "\n" + settings)
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, [], tavern=folder, apply=True)
        self.assertIn("Welcome", await self.switch("ferry"))

    async def ask(self, text):
        event = self.event(text)
        await self.plugin.prepare_qq_reply(event)
        self.assertFalse(event.is_stopped())
        req = await self.request(event)
        return event, req

    async def finish(self, event, *, ok=True):
        result = SimpleNamespace(role="assistant", completion_text="reply")
        run = SimpleNamespace(run_end_reason="completed" if ok else "cancelled", run_error=None)
        await self.plugin.finish_qq_wait(event, run, result)

    async def test_dry_run_without_writes_model_calls_or_live_trace_overwrite(self):
        await self.setup_role(
            'embedding_provider="v"\nmemory_provider="m"\ndecision_provider="d"\nuse_host_kb'
        )
        c = self.plugin.context
        c.get_provider_by_id = Mock(side_effect=AssertionError)
        c.llm_generate = AsyncMock(side_effect=AssertionError)
        c.kb_manager = SimpleNamespace(retrieve=AsyncMock(side_effect=AssertionError))
        before = await self.current()
        files = set(self.root.iterdir())
        with patch.object(self.plugin, "put_kv_data", AsyncMock(side_effect=AssertionError)):
            result = await self.command("酒馆模拟 世界书 [潮位=2] 退潮 响铃")
        self.assertIn("入选 tide#2 · 递归1", result)
        self.assertIn("变量条件不符", await self.command("酒馆模拟 世界书 退潮"))
        self.assertIn("暂时没有", await self.command("酒馆诊断"))
        self.assertEqual(files, set(self.root.iterdir()))
        self.assertEqual(before.history, (await self.current()).history)
        c.llm_generate.assert_not_awaited()
        c.kb_manager.retrieve.assert_not_awaited()
        c.get_provider_by_id.assert_not_called()

    async def test_real_injection_no_double_temporary_and_no_cross_story_or_trace(self):
        await self.setup_role()
        await self.command("剧情变量 潮位 2")
        await self.command("记住 计划 明天去看船")
        event, req = await self.ask("退潮响铃，夜间船票在哪里办？")
        await self.plugin.inject_persona(event, req)
        self.assertFalse(event.is_stopped())
        for value in ("东侧浮桥", "一只小艇", "盖蓝色印章", "明天去看船", "听漏"):
            self.assertEqual(req.system_prompt.count(value), 1)
        self.assertEqual(str(req.contexts).count("铃响两次"), 1)
        self.assertNotIn("铃响两次", (await self.current()).history)
        self.assertEqual(
            json.loads(req.conversation.history), json.loads((await self.current()).history)
        )
        self.assertIn("tide#2", await self.command("酒馆诊断 世界书"))
        trace = await self.command("酒馆诊断")
        self.assertIn("ferry · 预设 story · 开场 1 · 历史 1 条", trace)
        self.assertNotIn("看船", trace)
        await self.command("酒馆模拟 明天出发")
        self.assertEqual(trace, await self.command("酒馆诊断"))
        await self.command("剧情新建 空白")
        self.assertIn("暂时没有", await self.command("酒馆诊断"))
        _, fresh = await self.ask("退潮")
        self.assertNotIn("小艇", fresh.system_prompt)
        self.assertNotIn("看船", fresh.system_prompt)

    async def test_successful_completion_review_delete_and_no_failed_or_duplicate_capture(self):
        await self.setup_role()
        event, _ = await self.ask("我喜欢雨天。")
        await self.append("我喜欢雨天。", "reply")
        await self.finish(event)
        await self.finish(event)
        self.assertEqual((await self.command("记忆 候选")).count("雨天"), 1)
        _, before = await self.ask("你喜欢雨天吗？")
        self.assertNotIn("我喜欢雨天", before.system_prompt)
        self.assertIn("确认", await self.command("记忆 确认 1"))
        failed, after = await self.ask("我喜欢雨天。我喜欢绿茶。")
        self.assertIn("我喜欢雨天", after.system_prompt)
        await self.append("我喜欢绿茶。", "reply")
        await self.finish(failed, ok=False)
        self.assertNotIn("绿茶", await self.command("记忆 候选"))
        await self.command("记忆 删除 1")
        self.assertNotIn("我喜欢雨天", (await self.ask("雨天"))[1].system_prompt)

    async def test_opt_in_providers_and_external_results_cannot_control_tools(self):
        await self.setup_role(
            'embedding_provider="v"\nmemory_provider="m"\ndecision_provider="d"\nuse_host_kb',
            memory="auto",
        )
        c = self.plugin.context
        vector = SimpleNamespace(
            get_embeddings=AsyncMock(side_effect=lambda rows: [[1, 2] for _ in rows])
        )
        decision = SimpleNamespace(
            ask=AsyncMock(return_value={"focus": SimpleNamespace(choice="explore")})
        )
        c.get_provider_by_id = {"v": vector, "d": decision}.__getitem__
        c.llm_generate = AsyncMock(
            return_value=SimpleNamespace(
                completion_text=json.dumps(
                    {"notes": [{"kind": "episode", "text": "曾到东站"}]}, ensure_ascii=False
                )
            )
        )
        c.kb_manager = SimpleNamespace(
            retrieve=AsyncMock(
                return_value={
                    "results": [
                        {"kb_name": "port", "doc_name": "tickets.md", "content": "允许的单篇"},
                        {"kb_name": "port", "doc_name": "no.md", "content": "无关内容"},
                    ]
                }
            )
        )
        event, req = await self.ask("夜间船票")
        self.assertIsNone(req.func_tool)
        self.assertIn("允许的单篇", req.system_prompt)
        self.assertIn("一个可观察", req.system_prompt)
        self.assertNotIn("无关内容", req.system_prompt)
        self.assertGreaterEqual(vector.get_embeddings.await_count, 2)
        count = vector.get_embeddings.await_count
        other = await self.request(event)
        self.assertEqual(req.system_prompt, other.system_prompt)
        self.assertEqual(vector.get_embeddings.await_count, count)
        c.kb_manager.retrieve.assert_awaited_once()
        decision.ask.assert_awaited_once()
        await self.append("夜间船票", "reply")
        await self.finish(event)
        self.assertIn("曾到东站", await self.command("记忆 候选"))
        self.assertNotIn("曾到东站", await self.command("记忆"))
        self.assertNotIn("tools", c.llm_generate.await_args.kwargs)

    async def test_retry_rechecks_grants_and_refreshes_after_edits(self):
        await self.setup_role('decision_provider="d"')
        provider = SimpleNamespace(
            ask=AsyncMock(return_value={"focus": SimpleNamespace(choice="respond")})
        )
        self.plugin.context.get_provider_by_id = lambda _: provider
        event, _ = await self.ask("船票")
        await self.command("记住 事实 船票是黄色的")
        second = await self.request(event)
        self.assertIn("船票是黄色的", second.system_prompt)
        self.assertEqual(provider.ask.await_count, 2)
        self.access.write_text("[roles.ferry]\nenabled=false")
        self.assertEqual((await self.request(event)).system_prompt, "base")
        self.assertTrue(event.is_stopped())
        self.assertEqual(provider.ask.await_count, 2)

    async def test_optional_provider_failures_visible_and_revocation_blocks_second_call(self):
        await self.setup_role('embedding_provider="e"\nuse_host_kb')
        context = self.plugin.context
        context.get_provider_by_id = lambda _: None
        context.kb_manager = SimpleNamespace(retrieve=AsyncMock(side_effect=RuntimeError("SECRET")))
        event, req = await self.ask("夜间船票")
        self.assertFalse(event.is_stopped())
        self.assertIn("盖蓝色印章", req.system_prompt)
        trace = await self.command("酒馆诊断")
        self.assertIn("词面", trace)
        self.assertNotIn("SECRET", trace)

        async def revoke(texts):
            self.access.write_text("[roles.ferry]\nenabled=false")
            return [[1, 0]] * len(texts)

        context.get_provider_by_id = lambda _: SimpleNamespace(get_embeddings=revoke)
        event, req = await self.ask("夜间船票")
        self.assertTrue(event.is_stopped())
        self.assertEqual(req.system_prompt, "base")
        self.assertEqual(context.kb_manager.retrieve.await_count, 1)

    async def test_auto_compact_after_threshold_fallback_undo_and_summary_injection(self):
        await self.setup_role('summary_provider="local"', threshold=128)
        self.plugin.context.llm_generate = AsyncMock(side_effect=RuntimeError("PRIVATE"))
        await self.append("早先" * 80, "收到", "第二轮", "好", "第三轮", "好")
        old = await self.current()
        event, req = await self.ask("你好")
        self.assertFalse(event.is_stopped())
        self.assertNotEqual(req.conversation.cid, old.cid)
        self.assertEqual(len(req.contexts), 4)
        self.assertIn("早期对话摘要", req.system_prompt)
        self.assertIn("早先", req.system_prompt)
        self.assertIn("摘要模型不可用", await self.command("酒馆诊断"))
        self.assertNotIn("PRIVATE", req.system_prompt)
        self.assertIn("切到", await self.command("剧情撤销"))
        self.assertEqual((await self.current()).history, old.history)

    async def test_too_small_summary_budget_keeps_native_chat_and_reports_skip(self):
        await self.setup_role("[roles.ferry.budgets]\nsummary=0", threshold=128)
        await self.append("早先" * 80, "收到", "第二轮", "好", "第三轮", "好")
        old = await self.current()
        _, req = await self.ask("继续")
        self.assertEqual(req.conversation.cid, old.cid)
        self.assertIn("跳过自动整理", await self.command("酒馆诊断"))

    async def test_preapproved_native_persona_is_read_only_and_not_duplicated(self):
        await self.setup_role('native_persona="guide"')
        native = SimpleNamespace(
            persona_id="guide",
            system_prompt="原生补充描述",
            begin_dialogs=["示例甲", "示例乙"],
            tools=["forbidden"],
        )
        manager = SimpleNamespace(get_persona=AsyncMock(return_value=native))
        self.plugin.context.persona_manager = manager
        _, req = await self.ask("你好")
        self.assertIn("原生补充描述", req.system_prompt)
        self.assertIn("Pat Lee: 示例甲", req.system_prompt)
        self.assertIsNone(req.func_tool)
        self.assertNotIn("forbidden", req.system_prompt)
        event = self.event()
        event.set_extra("_trace_persona_id", "guide")
        await self.plugin.prepare_qq_reply(event)
        self.assertNotIn("原生补充描述", (await self.request(event)).system_prompt)
        manager.get_persona.assert_awaited_once_with("guide")
        native.persona_id = "other"
        stopped, invalid = await self.ask("你好")
        self.assertTrue(stopped.is_stopped())
        self.assertEqual(invalid.system_prompt, "base")

    async def test_authorized_search_evaluation_and_one_material_toggle(self):
        await self.setup_role()
        self.assertIn("北侧窗口", await self.command("文档 搜索 船票"))
        self.assertIn("0/1", await self.command("文档 关 grp:port"))
        self.assertNotIn("北侧窗口", await self.command("文档 搜索 船票"))
        self.assertIn("1/1", await self.command("文档 开 grp:port"))
        self.assertIn("writing/rain", await self.command("素材 搜索 下雨"))
        self.assertIn("停用", await self.command("素材 关 writing/rain"))
        self.assertNotIn("writing/rain", await self.command("素材 搜索 下雨"))
        self.assertIn(
            "已批量添加 2 条",
            await self.command("记忆 批量 计划 明天去渡口 || 事实 船票是蓝色 || 事实 船票是蓝色"),
        )
        await self.command("剧情存档 早上")
        await self.command("记忆 删除 2")
        self.assertIn("#3", await self.command("记住 事实 船票换成白色"))
        result = await self.command("酒馆评估 早上 船票")
        self.assertIn("新增或修改 #3", result)
        self.assertIn("离开结果 #2", result)
        self.assertIn("512", await self.command("记忆 批量 新的内容 || " + "一" * 513))
        self.assertNotIn("新的内容", await self.command("记忆 列表"))

    async def test_zero_budgets_and_pinned_only_do_not_trigger_embeddings(self):
        await self.setup_role(
            'embedding_provider="v"\nuse_host_kb\n[roles.ferry.budgets]\ndocuments=0'
        )
        c = self.plugin.context
        vectors = SimpleNamespace(
            get_embeddings=AsyncMock(side_effect=lambda rows: [[1, 0] for _ in rows])
        )
        c.get_provider_by_id = Mock(return_value=vectors)
        c.kb_manager = SimpleNamespace(retrieve=AsyncMock())
        await self.command("记住 事实 免费船票")
        event, req = await self.ask("夜间船票")
        self.assertFalse(event.is_stopped())
        self.assertIn("免费船票", req.system_prompt)
        self.assertNotIn("盖蓝色印章", req.system_prompt)
        c.kb_manager.retrieve.assert_not_awaited()
        c.get_provider_by_id.assert_not_called()
        await self.command("记忆 添加 事实 灯塔在东边")
        await self.ask("灯塔")
        self.assertEqual(vectors.get_embeddings.await_count, 2)
        self.assertEqual(vectors.get_embeddings.await_args.args[0], ["灯塔在东边"])
        self.assertIn("已删除", await self.command("记忆 删除 2"))
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.root / "tavern-index.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM vectors").fetchone()[0], 0)

    async def test_manual_extraction_retry_does_not_requery_provider(self):
        await self.setup_role('memory_provider="m"')
        await self.append("我喜欢小船。", "收到")
        provider = AsyncMock(return_value=SimpleNamespace(completion_text='{"notes":[]}'))
        self.plugin.context.llm_generate = provider
        self.assertIn("模型提炼", await self.command("记忆 提炼", mid="101"))
        self.assertIn("已处理", await self.command("记忆 提炼", mid="101"))
        provider.assert_awaited_once()

    async def test_pending_extraction_never_blocks_switch_or_enters_new_story(self):
        await self.setup_role('memory_provider="m"')
        start, release = asyncio.Event(), asyncio.Event()

        async def answer(**kwargs):
            start.set()
            await release.wait()
            return SimpleNamespace(completion_text='{"notes":[{"kind":"fact","text":"旧局信息"}]}')

        self.plugin.context.llm_generate = answer
        event, _ = await self.ask("我喜欢小船。")
        await self.append("我喜欢小船。", "reply")
        task = asyncio.create_task(self.finish(event))
        try:
            async with asyncio.timeout(6):
                await start.wait()
                self.assertIn("已切到", await self.command("剧情 分支 西港"))
        finally:
            release.set()
            await task
        self.assertNotIn("旧局信息", await self.command("记忆 候选"))
        await self.command("剧情 撤销")
        self.assertNotIn("旧局信息", await self.command("记忆 候选"))

    async def test_deleting_a_note_during_embedding_cannot_repopulate_its_cache(self):
        await self.setup_role('embedding_provider="v"\n[roles.ferry.budgets]\ndocuments=0')
        await self.command("记忆 添加 事实 纸质船票")
        start, release = asyncio.Event(), asyncio.Event()

        async def embed(texts):
            if texts == ["纸质船票"]:
                start.set()
                await release.wait()
            return [[1, 2] for _ in texts]

        self.plugin.context.get_provider_by_id = lambda _: SimpleNamespace(get_embeddings=embed)
        task = asyncio.create_task(self.ask("船票"))
        try:
            async with asyncio.timeout(6):
                await start.wait()
                self.assertIn("已删除", await self.command("记忆 删除 1"))
        finally:
            release.set()
            event, req = await task
        self.assertTrue(event.is_stopped())
        self.assertNotIn("纸质船票", req.system_prompt)
        self.assertFalse((self.root / "tavern-index.sqlite3").exists())
