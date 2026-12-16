"""Exercise role storage in temporary directories with independent connections."""

import os
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
from threading import Barrier

from qbot.roles.store import ConflictError, Record, RoleStore

FIRST = "ab" * 32
SECOND = "cd" * 32


class RoleStoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "roles.db"
        self.store = RoleStore(self.path)

    def test_reopen_isolation_and_snapshot(self):
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.store.read(FIRST, "state"))
        record = self.store.save(FIRST, "state", "First scene", 0)
        self.assertEqual(record, Record("state", "First scene", 1))
        self.assertNotIn(record.text, repr(record))
        with self.assertRaises(FrozenInstanceError):
            record.text = "New scene"
        self.assertIsNone(self.store.read(SECOND, "state"))
        self.store.save(SECOND, "state", "Second scene", 0)
        self.store.save(SECOND, "chapter", "First scene", 0)
        reopened = RoleStore(self.path)
        self.assertEqual(reopened.read(FIRST, "state"), record)
        self.assertEqual(reopened.read(SECOND, "state").text, "Second scene")
        self.assertEqual(reopened.recent(FIRST, query="scene"), [])
        self.assertEqual(reopened.recent(FIRST), [])

    def test_revisions_conflicts_and_idempotent_retries(self):
        save = self.store.save
        first = save(FIRST, "序章", "开篇", 0)
        self.assertEqual(save(FIRST, "序章", "开篇", 0), first)
        second = save(FIRST, "序章", "改写", 1)
        self.assertEqual(second.revision, 2)
        latest = save(FIRST, "地图", "北方", 0)
        for revision in (1, 2):
            self.assertEqual(save(FIRST, "序章", "改写", revision), second)
        self.assertEqual(self.store.recent(FIRST), [latest, second])
        for key, revision in (("序章", 0), ("序章", 1), ("序章", 3), ("尾声", 1)):
            with self.assertRaises(ConflictError):
                save(FIRST, key, "未保存", revision)
        self.assertEqual(self.store.read(FIRST, "序章"), second)
        self.assertIsNone(self.store.read(FIRST, "尾声"))
        third = save(FIRST, "序章", "定稿", 2)
        self.assertEqual(self.store.recent(FIRST), [third, latest])

    def test_pagination_and_literal_search(self):
        records = [
            self.store.save(FIRST, f"第{i}章", f"正文 {i}", 0) for i in range(24)
        ]
        self.assertEqual(self.store.recent(FIRST), records[::-1][:5])
        self.assertEqual(self.store.recent(FIRST, limit=20), records[::-1][:20])
        self.assertEqual(self.store.recent(FIRST, offset=20), records[::-1][20:])
        self.assertEqual(self.store.recent(FIRST, offset=24), [])
        page = self.store.recent(FIRST, query="第2", limit=2, offset=1)
        self.assertEqual(page, [records[22], records[21]])
        one = self.store.save(FIRST, "A_章节", "进度 75%", 0)
        for query in ("_", "%", "度 75"):
            self.assertEqual(self.store.recent(FIRST, query=query), [one])
        self.assertEqual(self.store.recent(FIRST, query="' OR 1=1 --"), [])

    def test_concurrent_writers_cannot_overwrite_each_other(self):
        barrier = Barrier(6, timeout=10)

        def update(i):
            session = RoleStore(self.path)
            barrier.wait()
            try:
                return session.save(FIRST, "state", f"writer {i}", 0)
            except ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(update, range(6)))
        winners = [result for result in results if result is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.store.read(FIRST, "state"), winners[0])

    def test_validate_before_opening(self):
        for namespace in (None, "", FIRST.upper(), FIRST[:-1], "z" * 64):
            with self.assertRaises(ValueError):
                self.store.read(namespace, "state")
        for key in (None, "", " 前", "后 ", "a\nb", "章" * 65):
            with self.assertRaises(ValueError):
                self.store.save(FIRST, key, "Data", 0)
        for text in (None, "", "  ", "文" * 2731, "\ud800"):
            with self.assertRaises(ValueError):
                self.store.save(FIRST, "state", text, 0)
        for number in (True, -1, 0.5, 2**63):
            with self.assertRaises(ValueError):
                self.store.save(FIRST, "state", "Data", number)
            with self.assertRaises(ValueError):
                self.store.recent(FIRST, offset=number)
        for limit in (True, 0, -1, 21, "2"):
            with self.assertRaises(ValueError):
                self.store.recent(FIRST, limit=limit)
        with self.assertRaises(ValueError):
            self.store.recent(FIRST, query=None)
        self.assertFalse(self.path.exists())
        record = self.store.save(FIRST, "章" * 64, "文" * 2730 + "ab", 0)
        self.assertEqual(len(record.text.encode()), 8192)

    def test_private_mode_and_link_rejection(self):
        self.store.save(FIRST, "state", "Data", 0)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.path.chmod(0o644)
        self.store.read(FIRST, "state")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        original = self.path.rename(self.root / "original")
        data = original.read_bytes()
        self.path.symlink_to(original)
        with self.assertRaises(ValueError):
            self.store.read(FIRST, "state")
        self.path.unlink()
        os.link(original, self.path)
        with self.assertRaises(ValueError):
            self.store.save(FIRST, "state", "Rejected", 1)
        self.assertEqual(original.read_bytes(), data)
