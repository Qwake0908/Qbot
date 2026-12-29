"""Exercise registered commands against AstrBot's own conversation and KV stores."""

import asyncio
import io
import json
from contextlib import redirect_stdout
from unittest.mock import patch

from test_tavern_library import SAMPLE
from test_tavern_sessions import TavernFixture

from scripts.import_v3 import import_cards


class StoryTests(TavernFixture):
    async def test_aliases_dispatch_and_session_presets(self):
        from astrbot.core.star.filter.command import CommandFilter
        from astrbot.core.star.star_handler import star_handlers_registry

        filters = [
            f
            for handler in star_handlers_registry.get_handlers_by_module_name(self.main.__name__)
            for f in handler.event_filters
            if isinstance(f, CommandFilter) and f.command_name == "酒馆"
        ]
        self.assertTrue(filters)
        for text in (
            "酒馆",
            "酒馆模拟 雨天",
            "剧情新建 右岸",
            "记忆 搜索 票",
            "记住 计划 旅行",
            "剧情 变量 潮位 2",
            "预设 关闭",
            "世界书 关",
            "玩法 预览 长篇冒险",
        ):
            self.assertTrue(filters[0].filter(self.event(text), {}), text)
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, [], tavern=SAMPLE, apply=True)
        self.assertIn("先用", await self.command("剧情"))
        await self.switch("ferry")
        self.assertIn("story", await self.command("预设"))
        self.assertIn("chat", await self.command("预设 1"))
        self.assertIn("0/2", await self.command("世界书 关"))
        self.assertIn("1/2", await self.command("世界书 开 tide"))
        self.assertIn("没有", await self.command("文档 开 ../outside.md"))
        self.assertIn("自动整理", await self.command("玩法 预览 长篇冒险"))
        self.assertIn("长篇冒险", await self.command("玩法 应用 长篇冒险 示例"))
        self.assertIn("vivid", await self.command("风格 vivid"))
        self.assertIn("harbor", await self.command("场景 harbor"))
        await self.switch("train")
        self.assertIn("1/1", await self.command("世界书"))
        self.assertIn("0/0", await self.command("文档"))
        await self.switch("ferry")
        self.assertIn("预设 chat", await self.command("酒馆 详情"))
        self.assertIn("1/2", await self.command("世界书"))

    async def test_named_story_branch_rewind_save_load_and_undo(self):
        await self.switch("ferry")
        start = (await self.current()).cid
        self.assertIn("主线", await self.command("剧情 命名 主线"))
        await self.append("hello", "first response")
        self.assertIn("已记住", await self.command("记住 关系 我们是搭档"))
        await self.command("剧情 变量 潮位 1")
        self.assertIn("已存档", await self.command("剧情 存档 晨"))
        await self.append("next", "second response")
        await self.command("记住 计划 明天搭车")
        await self.command("剧情 变量 潮位 3")
        self.assertIn("支线", await self.command("剧情分支 支线 1"))
        self.assertNotEqual(start, (await self.current()).cid)
        self.assertNotIn("next", (await self.current()).history)
        self.assertIn("搭档", await self.command("记忆"))
        self.assertNotIn("搭车", await self.command("记忆"))
        self.assertIn("潮位 = 1", await self.command("剧情 变量"))
        self.assertIn("另有 2", await self.command("剧情 对比 主线"))
        self.assertIn("主线", await self.command("剧情 撤销"))
        self.assertEqual(start, (await self.current()).cid)
        self.assertIn("搭车", await self.command("记忆"))
        self.assertIn("已切到", await self.command("剧情 读档 晨"))
        self.assertNotIn("搭车", await self.command("记忆"))
        self.assertIn("first response", await self.command("剧情 回放"))
        self.assertIn("请用", await self.command("剧情 删除存档 晨"))
        self.assertIn("主线", await self.command("剧情 撤销"))
        self.assertIn("回退", await self.command("剧情 回退 2"))
        self.assertNotIn("hello", (await self.current()).history)
        self.assertNotIn("搭档", await self.command("记忆"))
        self.assertIn("独立", await self.command("剧情 新建 独立 2") + await self.command("剧情"))
        self.assertNotIn("搭档", await self.command("记忆"))
        await self.command("剧情 切换 主线")
        self.assertEqual(start, (await self.current()).cid)
        self.assertIn("明天搭车", await self.command("剧情 台账"))
        self.assertIn("已删除", await self.command("剧情 删除存档 晨 确认"))

    async def test_compaction_keeps_complete_turns_and_old_cid(self):
        await self.switch("ferry")
        await self.append("early", "yes", "middle", "answer", "late", "yes again")
        await self.command("记住 事实 码头在东边")
        old = await self.current()
        self.assertIn("本地摘录", await self.command("酒馆整理"))
        new = await self.current()
        self.assertNotEqual(old.cid, new.cid)
        self.assertEqual(json.loads(new.history), json.loads(old.history)[-4:])
        self.assertIn("码头", await self.command("记忆"))
        await self.command("剧情 撤销")
        self.assertEqual((await self.current()).history, old.history)

    async def test_receipts_and_pagination_and_review(self):
        await self.switch("ferry")
        replies = await asyncio.gather(
            *(self.command("剧情新建 测试", mid="one") for _ in range(3))
        )
        self.assertEqual(sum("未重复执行" in r for r in replies), 2)
        await self.command("记住 事实 " + "船" * 380, mid="two")
        self.assertLessEqual(len(await self.command("记忆")), 200)
        self.assertIn("第2/", await self.command("记忆 第2页"))
        self.assertIn("已更正", await self.command("记忆 更正 1 计划 明天去北站"))
        self.assertIn("明天去北站", await self.command("记忆 搜索 北站"))
        self.assertIn("已归档", await self.command("记忆 归档 1"))
        self.assertNotIn("明天去北站", await self.command("记忆"))
        self.assertIn("已恢复", await self.command("记忆 恢复 1"))
        self.assertIn("已删除", await self.command("记忆 删除 1"))
        self.assertNotIn("明天去北站", await self.command("记忆 历史"))
        self.assertIn("已处理", await self.command("记住 新内容", mid="two"))

    async def test_private_permission_revoke_programmatic_and_group(self):
        self.plugin.config["advanced_users"] = ["one:123"]
        self.access.write_text('[roles.ferry]\nenabled=true\nplatforms=["qq"]\nvisibility="public"')
        await self.switch("ferry", admin=False)
        self.assertIn("已记住", await self.command("记住 明天去登山", admin=False))
        self.plugin.config["advanced_users"] = []
        self.assertIn("需要高级", await self.command("记忆", admin=False))
        task = self.event("记忆")
        task.source = "cron"
        self.assertNotIn("登山", (await self.plugin.tavern_command(task)).chain[0].text)
        await self.switch("ferry", group="test")
        self.assertNotIn("登山", await self.command("记忆", group="test"))
        self.assertIn("仅管理员", await self.command("记住 去赶车", admin=False, group="test"))
        self.assertIn("已记住", await self.command("记住 去看雪", group="test"))
        self.assertNotIn("去看雪", await self.command("记忆", group="test"))
        self.assertIn("仅在当前私聊", await self.command("剧情 回放", group="test"))
        self.assertNotIn("去看雪", await self.command("记忆"))

    async def test_pagination_suffix_is_literal_in_writes(self):
        await self.switch("ferry")
        self.assertIn("已记住", await self.command("记住 事实 线索在 第2页"))
        self.assertIn("线索在 第2页", await self.command("记忆"))
        self.assertIn("已命名", await self.command("剧情 命名 第2页"))
        self.assertIn("第2页", await self.command("剧情 列表"))
        self.assertIn("参数数量", await self.command("剧情 分支 首章 1 第2页"))

    async def test_binding_write_lost_ack_rolls_back_both_stores(self):
        await self.switch("ferry")
        original = await self.current()
        put = self.plugin.put_kv_data
        writes = []

        async def lost_ack(key, state):
            await put(key, state)
            writes.append(key)
            if len(writes) == 1:
                raise OSError

        with patch.object(self.plugin, "put_kv_data", lost_ack):
            self.assertIn("无法确认", await self.command("剧情 分支 开头"))
        self.assertEqual(len(writes), 2)
        self.assertEqual(original.cid, (await self.current()).cid)
        self.assertNotIn("开头", await self.command("剧情"))
        self.assertIn("已切到", await self.command("剧情 分支 开头"))

    async def test_revoke_during_create_rolls_back_native_selection(self):
        await self.switch("ferry")
        old = await self.current()
        create = self.manager.new_conversation

        async def revoke(*args, **kw):
            cid = await create(*args, **kw)
            self.access.write_text("[roles.ferry]\nenabled=false")
            return cid

        with patch.object(self.manager, "new_conversation", revoke):
            self.assertNotIn("已切到", await self.command("剧情 分支 新局"))
        self.assertEqual((await self.current()).cid, old.cid)
        self.assertEqual((await self.current()).history, old.history)
