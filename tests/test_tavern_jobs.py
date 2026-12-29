"""A task may be stopped between batches, never midway through publishing a live index."""

import asyncio
import io
import shutil
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_tavern_library import SAMPLE
from test_tavern_sessions import TavernFixture

from scripts.import_v3 import import_cards


class JobTests(TavernFixture):
    async def jobs_setup(self, *, many=False):
        folder = self.root / "assets"
        shutil.copytree(SAMPLE, folder)
        with (folder / "settings.toml").open("a") as f:
            f.write('\nembedding_provider="local"\n')
        if many:
            (folder / "documents/port/tickets.md").write_text(
                "\n\n".join(f"段落 {i} " + "地名" * 112 for i in range(100))
            )
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, [], tavern=folder, apply=True)
        await self.switch("ferry")

    async def join(self):
        tasks = [x[0] for x in self.plugin.tavern.jobs.active.values()]
        await asyncio.gather(*tasks)

    async def test_cancel_duplicate_resume_after_reload(self):
        await self.jobs_setup(many=True)
        start, release, batches = asyncio.Event(), asyncio.Event(), []

        async def embed(texts):
            batches.append(texts)
            if len(batches) == 1:
                start.set()
                await release.wait()
            return [[1.0, 2.0] for _ in texts]

        self.plugin.context.get_provider_by_id = lambda _: SimpleNamespace(get_embeddings=embed)
        self.assertIn("运行中", await self.command("酒馆重建", mid="one"))
        async with asyncio.timeout(5):
            await start.wait()
        self.assertIn("未重复", await self.command("酒馆任务 重建"))
        self.assertIn("取消", await self.command("酒馆任务 取消"))
        release.set()
        await self.join()
        self.assertIn("已取消", await self.command("酒馆任务"))
        previous = self.plugin.tavern.jobs
        await previous.close()
        self.plugin.tavern.jobs = type(previous)()
        self.assertIn("运行中", await self.command("酒馆任务 继续", mid="two"))
        await self.join()
        self.assertIn("已完成", await self.command("酒馆任务"))
        self.assertGreater(len(batches), 1)
        self.assertNotIn(batches[0][0], [text for batch in batches[1:] for text in batch])
        self.assertIn("已处理", await self.command("酒馆重建", mid="two"))
        await self.switch("train")
        self.assertIn("没有维护任务", await self.command("酒馆任务"))

    async def test_revoke_during_batch_stops_future_calls(self):
        await self.jobs_setup(many=True)
        start, release = asyncio.Event(), asyncio.Event()

        async def slow(texts):
            start.set()
            await release.wait()
            return [[1.0] for _ in texts]

        provider = SimpleNamespace(get_embeddings=AsyncMock(side_effect=slow))
        self.plugin.context.get_provider_by_id = lambda _: provider
        await self.command("酒馆重建")
        async with asyncio.timeout(5):
            await start.wait()
        before = self.access.read_text()
        self.access.write_text("[roles.ferry]\nenabled=false")
        release.set()
        await self.join()
        self.assertEqual(provider.get_embeddings.await_count, 1)
        self.access.write_text(before)
        self.assertNotIn("已完成", await self.command("酒馆任务"))

    async def test_batch_extract_and_compact(self):
        await self.jobs_setup()
        await self.append("我要去旅行。", "好", "我喜欢杏子。", "好", "我喜欢打球。", "好")
        self.assertIn("运行中", await self.command("酒馆任务 提炼 2"))
        await self.join()
        self.assertIn("新增 2", await self.command("酒馆任务"))
        self.assertIn("打球", await self.command("记忆 候选"))
        old = await self.current()
        await self.command("酒馆任务 整理")
        await self.join()
        self.assertNotEqual(old.cid, (await self.current()).cid)
        self.assertIn("已完成", await self.command("酒馆任务"))
        await self.command("剧情 撤销")
        self.assertIn("已完成", await self.command("酒馆任务"))
