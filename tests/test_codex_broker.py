"""Exercise the broker with local sockets, a disposable database and no CLI."""

import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from qbot.commands.codex import _exchange

from scripts import codex_broker as broker
from scripts import codex_patch
from scripts import codex_worker as worker

OWNER = "a" * 64
OTHER = "b" * 64
BASE = "c" * 40
FILES = {"main.py": "before\n"}
CHANGED = {"main.py": "after\n"}
START = {"action": "start", "owner": OWNER, "request_id": "1" * 64, "prompt": "改一行"}


class BrokerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        self.socket = self.root / "broker.sock"
        self.worker = self.root / "worker.sock"
        self.incoming = asyncio.Queue()
        self.snapshot = self.enterContext(
            patch.object(codex_patch, "snapshot", return_value=(BASE, FILES))
        )
        self.diff = self.enterContext(
            patch.object(codex_patch, "diff", return_value=("patch", ["main.py"]))
        )
        self.apply = self.enterContext(patch.object(codex_patch, "apply"))
        self.service = self.new_service()
        await self.enterAsyncContext(
            await asyncio.start_unix_server(self.accept, self.worker)
        )
        await self.enterAsyncContext(
            await asyncio.start_unix_server(
                self.service.client, self.socket, limit=32768
            )
        )
        self.addAsyncCleanup(self.stop_job)

    def new_service(self):
        service = broker.Broker(
            self.repo,
            self.root / "jobs.sqlite3",
            self.worker,
            "demo",
            "gateway-only",
            0,
        )
        self.addCleanup(service.conn.close)
        return service

    async def stop_job(self):
        if self.service.current and not self.service.current.done():
            self.service.current.cancel()
            await asyncio.gather(self.service.current, return_exceptions=True)

    def accept(self, reader, writer):
        self.addCleanup(writer.close)
        self.incoming.put_nowait((reader, writer))

    async def send(self, action, owner=OWNER, **fields):
        return await _exchange(
            self.socket, {"action": action, "owner": owner, **fields}
        )

    async def start(self, **fields):
        request = {**START, **fields}
        reply = await self.send(**request)
        self.assertIn("已接收", reply)
        async with asyncio.timeout(3):
            self.reader, self.writer = await self.incoming.get()
            task = json.loads(await self.reader.readuntil(b"\n"))
        self.assertEqual(task.pop("token"), self.service.token)
        self.assertTrue(self.service.token)
        self.assertEqual(
            task, {"files": FILES, "prompt": request["prompt"], "model": "demo"}
        )
        row = self.service.lookup(request)
        self.assertIn(row["id"], reply)
        return row["id"]

    async def finish(self, summary="修改完成", files=CHANGED):
        self.writer.write(worker.packet({"summary": summary, "files": files}))
        await self.writer.drain()
        await asyncio.wait_for(self.service.current, 3)
        self.assertIsNone(self.service.token)

    async def test_running_progress_deduplication_and_explicit_apply(self):
        self.assertIn("未找到", await self.send("status"))
        jid = await self.start()
        self.writer.write(worker.packet({"steps": 2}))
        async with asyncio.timeout(3):
            while self.service.steps != 2:
                await asyncio.sleep(0)
        self.assertIn("2 步", await self.send("status"))
        self.assertIn(jid, await self.send(**START))
        self.assertIn("开发中", await self.send("apply", job_id=jid))
        await self.finish("完成\t检查")
        self.diff.assert_called_once_with(self.repo, BASE, CHANGED)
        self.assertIn(jid, await self.send(**START))
        self.snapshot.assert_called_once_with(self.repo)
        self.apply.assert_not_called()
        status = await self.send("status")
        self.assertIn(f"/codex 应用 {jid}", status)
        self.assertNotIn("检查", status)
        result = await self.send("result", job_id=jid)
        self.assertIn("main.py", result)
        self.assertIn("完成 检查", result)
        for _ in range(2):
            self.assertIn("已写入工作区", await self.send("apply", job_id=jid))
        self.apply.assert_called_once_with(self.repo, BASE, "patch")
        self.assertIn("完成 检查", await self.send("result"))
        self.assertEqual(self.service.lookup(START)["patch"], "")

    async def test_isolation_busy_service_and_same_request_id_for_other_owner(self):
        jid = await self.start()
        other = {**START, "owner": OTHER}
        self.assertIn("服务忙", await self.send(**other))
        for action in ("status", "result", "apply", "cancel"):
            self.assertIn("未找到", await self.send(action, OTHER, job_id=jid))
        self.assertIn("未找到", await self.send("result", OTHER))
        await self.finish("第一位的摘要")
        self.assertIn("未找到", await self.send("apply", OTHER, job_id=jid))
        second = await self.start(owner=OTHER)
        self.assertNotEqual(jid, second)
        self.assertIn("服务忙", await self.send("apply", job_id=jid))
        self.diff.return_value = ("", [])
        await self.finish("第二位的摘要", FILES)
        self.assertIn("第一位的摘要", await self.send("result"))
        reply = await self.send("result", OTHER)
        self.assertNotIn("第一位", reply)
        self.assertIn("第二位的摘要", reply)
        self.assertIn("未改动源码", await self.send("apply", OTHER, job_id=second))
        self.apply.assert_not_called()

    async def test_cancel_disconnects_worker_and_discards_pending_patch(self):
        first = await self.start()
        previous = self.service.token
        self.assertIn("已取消", await self.send("cancel", job_id=first))
        self.assertIsNone(self.service.token)
        self.assertEqual(await asyncio.wait_for(self.reader.read(), 3), b"")
        self.diff.assert_not_called()
        self.assertIn("已取消", await self.send(**START))
        second = await self.start(request_id="2" * 64)
        self.assertNotEqual(previous, self.service.token)
        await self.finish()
        self.assertIn(second, await self.send("status"))
        self.assertIn("已取消", await self.send("cancel", job_id=second))
        self.assertIn("已取消", await self.send("apply", job_id=second))
        self.assertEqual(self.service.lookup({"owner": OWNER})["patch"], "")
        self.apply.assert_not_called()

    async def test_rejected_apply_can_retry_but_unknown_outcome_cannot(self):
        jid = await self.start()
        await self.finish()
        self.apply.side_effect = [ValueError(), OSError()]
        self.assertIn("未应用", await self.send("apply", job_id=jid))
        self.assertIn("待应用", await self.send("status"))
        self.assertEqual(self.service.lookup(START)["patch"], "patch")
        for _ in range(2):
            self.assertIn("应用中断", await self.send("apply", job_id=jid))
        self.assertEqual(self.apply.call_count, 2)

    async def test_invalid_requests_never_start_or_modify_a_job(self):
        for request in (
            [],
            {},
            {**START, "owner": "short"},
            {**START, "request_id": "z" * 64},
            {**START, "prompt": " "},
            {**START, "prompt": "\0"},
            {**START, "prompt": "字" * 4001},
            {**START, "prompt": []},
            {**START, "path": "/other"},
            {"owner": OWNER, "action": "cancel"},
            {"owner": OWNER, "action": "apply", "job_id": "bad"},
            {"owner": OWNER, "action": "apply", "job_id": "0" * 12, "patch": "x"},
            {"owner": OWNER, "action": "deploy"},
        ):
            with self.subTest(request_type=type(request)):
                self.assertIn("无效", await _exchange(self.socket, request))
        self.snapshot.assert_not_called()
        self.apply.assert_not_called()
        self.assertIsNone(self.service.lookup(START))

    async def test_snapshot_failure_does_not_reserve_request(self):
        self.snapshot.side_effect = ValueError("private detail")
        reply = await self.send(**START)
        self.assertIn("快照", reply)
        self.assertNotIn("private detail", reply)
        self.assertIsNone(self.service.lookup(START))
        self.assertIsNone(self.service.current)
        self.snapshot.side_effect = None
        await self.start()
        await self.finish()

    async def test_broken_worker_and_invalid_responses_fail_closed(self):
        for index, message in enumerate(
            (
                b"",
                b"not json\n",
                worker.packet({"steps": True}),
                worker.packet({"steps": 10001}),
                worker.packet({"summary": "private detail"}),
                worker.packet({"files": FILES, "summary": 3}),
            )
        ):
            with self.subTest(index=index), redirect_stderr(io.StringIO()) as errors:
                jid = await self.start(request_id=f"{index:064x}")
                self.writer.write(message)
                self.writer.close()
                await asyncio.wait_for(self.service.current, 3)
                self.assertIsNone(self.service.token)
                result = await self.send("result", job_id=jid)
                self.assertIn("未完成", result)
                self.assertNotIn("private detail", result + errors.getvalue())
        self.diff.assert_not_called()
        self.apply.assert_not_called()

    async def test_rejected_diff_and_redaction_of_sensitive_summary(self):
        self.diff.side_effect = ValueError("private detail")
        await self.start()
        with redirect_stderr(io.StringIO()) as errors:
            await self.finish("private detail")
        result = await self.send("result")
        self.assertIn("未完成", result)
        self.assertNotIn("private detail", result + errors.getvalue())
        self.diff.side_effect = None
        for index, private in enumerate((self.service.key, "Bearer " + "x" * 20), 2):
            await self.start(request_id=f"{index:064x}")
            await self.finish(private)
            self.assertNotIn(private, await self.send("result"))
            self.assertIn("已隐藏", self.service.lookup({"owner": OWNER})["summary"])

    async def test_job_credentials_are_not_returned_in_messages_or_patches(self):
        await self.start()
        temporary = self.service.token
        await self.finish("result " + temporary)
        self.assertNotIn(temporary, await self.send("result"))
        self.assertIn("已隐藏", await self.send("result"))
        await self.start(request_id="9" * 64)
        self.diff.return_value = ("added " + self.service.token, ["main.py"])
        with redirect_stderr(io.StringIO()):
            await self.finish()
        self.assertIn("未完成", await self.send("status"))

    async def test_retention_and_recovery_after_interruption(self):
        now = int(time.time())
        expired = now - broker.RETENTION - 1
        for index, (state, created) in enumerate(
            (
                ("ready", expired),
                ("running", now),
                ("applying", now),
                ("ready", now),
                ("running", expired),
                ("applying", expired),
            )
        ):
            self.service.conn.execute(
                "INSERT INTO jobs(id,owner,request_id,created,status,base) VALUES(?,?,?,?,?,?)",
                (f"{index:012x}", OWNER, f"{index:064x}", created, state, BASE),
            )
        self.service.prune()
        self.assertEqual(
            self.service.conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 5
        )
        self.service.conn.close()
        restarted = self.new_service()
        rows = restarted.conn.execute("SELECT id, status FROM jobs ORDER BY id")
        self.assertEqual(
            dict(rows),
            {
                "000000000001": "failed",
                "000000000002": "unknown",
                "000000000003": "ready",
            },
        )
        reply = await restarted.dispatch(
            {"action": "apply", "owner": OWNER, "job_id": "000000000002"}
        )
        self.assertIn("应用中断", reply)
        self.apply.assert_not_called()


class WorkerFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"

    def test_round_trip_skips_hidden_files_and_caches(self):
        files = {"main.py": "内容\n", "docs/guide.md": "预览"}
        worker.materialize(self.root, files)
        for name in (".git/config", "docs/.hidden", "tests/__pycache__/test.pyc"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\xff")
        self.assertEqual(worker.collect(self.root), files)
        with self.assertRaises(FileExistsError):
            worker.materialize(self.root, CHANGED)
        self.assertEqual(worker.collect(self.root), files)

    def test_materialize_rejects_unsafe_components(self):
        outside = self.root.parent / "outside"
        for i, name in enumerate(
            (
                "",
                str(outside),
                "../outside",
                ".git/config",
                "tests/../bad",
                "tests//bad",
                "scripts/./run",
                "tests/.config",
            )
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                worker.materialize(self.root.with_name(str(i)), {name: "data"})
        self.assertFalse(outside.exists())

    def test_collect_rejects_links_and_special_files(self):
        worker.materialize(self.root, FILES)
        outside = self.root.parent / "other"
        outside.write_text("outside")
        entry = self.root / "entry"
        for make in (
            lambda: entry.symlink_to(outside),
            lambda: entry.symlink_to(self.root.parent),
            lambda: entry.hardlink_to(outside),
            lambda: os.mkfifo(entry),
        ):
            make()
            try:
                with self.assertRaises(ValueError):
                    worker.collect(self.root)
            finally:
                entry.unlink()
        link = self.root.parent / "root-link"
        link.symlink_to(self.root)
        with self.assertRaises(ValueError):
            worker.collect(link)

    def test_collect_rejects_invalid_encoding_size_count_and_depth(self):
        worker.materialize(self.root, FILES)
        source = self.root / "main.py"
        source.write_bytes(b"\xff")
        with self.assertRaises(UnicodeError):
            worker.collect(self.root)
        source.write_bytes(b"x" * (256 * 1024 + 1))
        with self.assertRaises(ValueError):
            worker.collect(self.root)
        size = 256 * 1024
        worker.materialize(
            self.root.parent / "large", {str(i): "x" * size for i in range(13)}
        )
        with self.assertRaises(ValueError):
            worker.collect(self.root.parent / "large")
        many = self.root.parent / "many"
        worker.materialize(many, {str(i): "" for i in range(513)})
        with self.assertRaises(ValueError):
            worker.collect(many)
        deep = self.root.parent / "deep"
        worker.materialize(deep, {"dir/" * 13 + "file": ""})
        with self.assertRaises(ValueError):
            worker.collect(deep)

    def test_packet_limit_counts_utf8_bytes_and_terminator(self):
        data = {"summary": "中文\n"}
        raw = worker.packet(data)
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertEqual(json.loads(raw), data)
        with patch.object(worker, "MAX_PACKET", len(raw)):
            self.assertEqual(worker.packet(data), raw)
            with self.assertRaises(ValueError):
                worker.packet({"summary": "中文\nx"})
