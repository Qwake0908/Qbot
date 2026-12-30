"""Bounded maintenance jobs. Persist progress, never an event, credential or raw prompt."""

import asyncio
import json
import secrets
from dataclasses import asdict, dataclass

from ..roles.store import database
from .book_vectors import book_items
from .compression import compact
from .journal import digest
from .memory import StoryError
from .options import effective
from .reflection import collect
from .retrieval import documents, memories
from .stories import free_name, number
from .vectors import Index

_SCHEMA = """CREATE TABLE IF NOT EXISTS tavern_jobs(
    story TEXT PRIMARY KEY, payload TEXT NOT NULL)"""


@dataclass
class Job:
    id: str
    kind: str
    receipt: str
    count: int = 0
    done: int = 0
    total: int = 0
    state: str = "运行中"
    detail: str = ""

    def describe(self):
        progress = f" {self.done}/{self.total}" if self.total else ""
        return f"{self.kind} {self.id} · {self.state}{progress} {self.detail}".strip()


def _save(path, story, job):
    with database(path) as db:
        db.execute(_SCHEMA)
        db.execute(
            "INSERT OR REPLACE INTO tavern_jobs VALUES(?,?)", (story, json.dumps(asdict(job)))
        )


def _read(path, story):
    with database(path, readonly=True) as db:
        if (
            db is None
            or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tavern_jobs'"
            ).fetchone()
        ):
            return None
        row = db.execute("SELECT payload FROM tavern_jobs WHERE story=?", (story,)).fetchone()
        return Job(**json.loads(row[0])) if row else None


class Jobs:
    def __init__(self):
        self.active = {}
        self.closing = False

    async def close(self):
        self.closing = True
        tasks = []
        for task, stop in tuple(self.active.values()):
            stop.set()
            tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def command(self, s, args):
        action = args[0] if args else "列表"
        story = s.scope.story
        previous = await asyncio.to_thread(_read, s.store.path, story)
        running = self.active.get(story)
        if action in ("列表", "进度"):
            if previous and not running and previous.state == "运行中":
                previous.state = "中断，可继续"
            return [previous.describe() if previous else "本局没有维护任务。"]
        if action == "取消":
            if not running:
                raise StoryError("本局没有运行中的任务。")
            running[1].set()
            return ["已请求取消，将在安全检查点停止。"]
        if running:
            return ["本局已有维护任务，未重复启动。"]
        if self.closing or len(self.active) >= 4:
            raise StoryError("维护任务繁忙，请稍后重试。")
        resume = action == "继续"
        if resume:
            if not previous or previous.state == "已完成":
                raise StoryError("没有可继续的任务。")
            action = previous.kind
            count = previous.count
        else:
            count = number(args[1], 100) if action == "提炼" and len(args) == 2 else 30
        if action not in ("重建", "提炼", "整理"):
            raise StoryError("请用 /酒馆任务 重建、提炼 [轮数]、整理、进度、取消或继续。")
        if previous and previous.receipt and s.receipt == previous.receipt:
            raise StoryError("这条任务指令已处理。")
        profile = effective(s.role.profile, s.data.options)
        if action == "重建" and not (profile.embedding_provider or profile.book_provider):
            raise StoryError("需先配置向量提供商。")
        if action == "提炼" and profile.memory == "off":
            raise StoryError("本局记忆已关闭。")
        job = Job(secrets.token_hex(4), action, s.receipt, count)
        await s.authorize()
        await asyncio.to_thread(_save, s.store.path, story, job)
        stop = asyncio.Event()
        task = asyncio.create_task(self._run(s, profile, job, stop, resume))
        self.active[story] = (task, stop)
        return [job.describe(), "用 /酒馆任务 查看进度。"]

    async def _run(self, s, profile, job, stop, resume):
        story = s.scope.story

        async def verify():
            if not s.plugin.permissions.can_manage_tavern(s.event, admin=True):
                raise PermissionError
            await s.authorize()
            current = await asyncio.to_thread(s.store.read, s.scope)
            if current.revision != s.data.revision:
                raise PermissionError

        async def checkpoint(done=0, total=0):
            if stop.is_set():
                raise asyncio.CancelledError
            await verify()
            job.done, job.total = done, total
            await asyncio.to_thread(_save, s.store.path, story, job)

        try:
            await checkpoint()
            if job.kind == "重建":
                groups = []
                provider = profile.embedding_provider
                if provider:
                    docs = await asyncio.to_thread(documents, profile)
                    notes = [n for n in memories(profile, s.data) if not n.pinned]
                    groups.append(("文档块", provider, digest("documents", s.role.role_id), docs))
                    groups.append(("记忆", provider, story, notes))
                if profile.book_provider:
                    entries = await asyncio.to_thread(
                        book_items, s.role.tavern, profile, s.data, s.history
                    )
                    groups.append(
                        (
                            "世界书",
                            profile.book_provider,
                            digest("worldbook", s.role.role_id),
                            list(entries.values()),
                        )
                    )
                for name, provider, group, items in groups:
                    job.detail = name
                    index = Index(
                        s.plugin.data_dir,
                        s.plugin.context,
                        provider,
                        authorize=verify,
                        write_lock=s.plugin.roles.lock(s.event),
                    )
                    await index.rebuild(group, items, checkpoint, job=story, resume=resume)
                job.detail = " · ".join(f"{name} {len(items)}" for name, _, _, items in groups)
            elif job.kind == "提炼":
                count, method = await collect(
                    profile,
                    s.data,
                    s.history,
                    s.plugin.context,
                    count=job.count,
                    manual=True,
                    authorize=s.authorize,
                )
                async with s.plugin.roles.lock(s.event):
                    await checkpoint()
                    if method:
                        await s.commit()
                job.detail = f"{method or '无新增对话'} · 新增 {count} 条"
            else:
                point = await asyncio.to_thread(s.store.capture, s.scope, s.history)
                method = await compact(point, profile, s.plugin.context)
                async with s.plugin.roles.lock(s.event):
                    await checkpoint()
                    await s.change(point=point, title=free_name(s.names, "整理"))
                    job.detail, job.state = method, "已完成"
                    await asyncio.to_thread(_save, s.store.path, s.bound_scope.story, job)
            job.state = "已完成"
        except asyncio.CancelledError:
            job.state = "暂停，可继续" if self.closing else "已取消"
        except PermissionError:
            job.state = "授权或资料已变，任务中止"
        except StoryError as exc:
            job.state, job.detail = "未完成", str(exc)
        except Exception as exc:
            job.state = "失败，可继续"
            s.plugin.logger.warning("Qbot 酒馆维护任务失败（%s）。", type(exc).__name__)
        finally:
            try:
                await asyncio.to_thread(_save, s.store.path, story, job)
            except Exception as exc:
                s.plugin.logger.error("Qbot 无法记录任务结果（%s）。", type(exc).__name__)
            self.active.pop(story, None)
