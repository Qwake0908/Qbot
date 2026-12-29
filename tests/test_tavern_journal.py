"""Snapshots are per owner and a rewind cannot retain facts from the future."""

import tempfile
import unittest
from pathlib import Path

from qbot.roles.store import ConflictError, RoleStore
from qbot.tavern.journal import Journal, JournalData, Point, Scope
from qbot.tavern.memory import (
    StoryError,
    classify,
    extract_local,
    forget,
    latest,
    remember,
    revise,
    similar,
)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Journal(self.dir)
        self.parts = ["qq", "test", "bot", "test:user:x", "ferry", "first", "user"]
        self.scope = Scope.create(*self.parts)

    def test_readonly_simulation_does_not_create_files(self):
        data = self.store.read(self.scope)
        self.assertEqual(data, JournalData())
        self.assertEqual(self.store.saves(self.scope), [])
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.store.capture(self.scope, []), Point([], data))
        self.assertFalse(self.store.path.exists())

    def test_isolation_stale_and_duplicate_writes(self):
        original = self.store.read(self.scope)
        other = JournalData()
        other.set_variable(0, "潮位", "2")
        self.store.commit(self.scope, other, "test1")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ConflictError):
            self.store.commit(self.scope, original, "test2")
        with self.assertRaises(StoryError):
            self.store.commit(self.scope, other, "test1")
        self.store.commit(self.scope, other, "test2")
        self.assertEqual(self.store.read(self.scope).variables(), {"潮位": "2"})
        for pos in range(6):
            values = self.parts.copy()
            values[pos] = "zzz"
            self.assertEqual(self.store.read(Scope.create(*values)), JournalData())
        self.assertEqual(Journal(self.dir).read(self.scope).revision, 2)

    def test_complete_immutable_save_and_tool_scopes(self):
        data = JournalData()
        remember(data.notes, "plan", "明天搭船", 3, pinned=True)
        self.store.commit(self.scope, data)
        tools = RoleStore(self.store.path)
        tools.save(self.scope.tools()["session"], "state", "at port", 0)
        tools.save(self.scope.tools()["member"], "private", "test", 0)
        self.store.save_point(self.scope, [{"role": "user", "content": "text"}], "day1")
        with self.assertRaises(StoryError):
            self.store.save_point(self.scope, [], "day1")
        forget(data.notes, 1)
        self.store.commit(self.scope, data)
        self.assertFalse(self.store.read(self.scope).active_notes())
        for pos in range(5):
            values = self.parts.copy()
            values[pos] = "unrelated"
            with self.assertRaises(StoryError):
                self.store.load(Scope.create(*values), "day1")
        target = Scope.create(*self.parts[:5], "second", "user")
        saved = self.store.load(target, "day1")
        self.store.install(target, saved)
        self.assertEqual(self.store.read(target).notes[0].text, "明天搭船")
        self.assertEqual(tools.read(target.tools()["session"], "state").text, "at port")
        self.assertEqual(tools.read(target.tools()["member"], "private").text, "test")
        self.assertNotEqual(target.member, self.scope.member)
        with self.assertRaises(ConflictError):
            self.store.install(target, saved)
        self.store.discard(target)
        self.assertIsNone(tools.read(target.tools()["member"], "private"))
        self.assertEqual(self.store.saves(target)[0][0], "day1")
        self.store.delete(target, "day1")
        self.assertEqual(self.store.saves(target), [])

    def test_native_clear_cannot_reintroduce_a_summary_in_saves_or_branches(self):
        data = JournalData(offset=12, reflected=14, summary="早期对话")
        data.remember("fact", "地名", 15)
        data.set_variable(16, "天气", "云")
        self.store.commit(self.scope, data)
        self.store.save_point(self.scope, [], "empty")
        for snapshot in (self.store.load(self.scope, "empty"), self.store.capture(self.scope, [])):
            self.assertFalse(snapshot.data.has_timeline())
            self.assertEqual(snapshot.data.variables(), {"天气": "云"})
            self.assertEqual(snapshot.data.notes[0].text, "地名")

    def test_versions_and_timeline(self):
        data = JournalData()
        note = remember(data.notes, "plan", "明天去北站", 2, candidate=True)
        self.assertFalse(data.active_notes())
        with self.assertRaises(StoryError):
            revise(data.notes, note.id, 3, pinned=True)
        revise(data.notes, 1, 4, status="confirmed", pinned=True)
        data.set_variable(4, "天气", "小雨")
        self.assertIsNone(remember(data.notes, "plan", "明天去北站！", 4))
        self.assertEqual(len(similar(data.active_notes(), "明天去北站乘车")), 1)
        revise(data.notes, 1, 6, text="昨天乘车了", kind="episode")
        data.set_variable(6, "天气", "")
        self.assertEqual(data.variables(), {})
        self.assertEqual(latest(data.notes)[1].label, "经历")
        revise(data.notes, 1, 8, status="archived")
        self.assertFalse(data.active_notes())
        data.rewind(5)
        self.assertEqual(data.variables(), {"天气": "小雨"})
        self.assertEqual(data.active_notes()[0].kind, "plan")
        self.assertTrue(data.active_notes()[0].pinned)
        forget(data.notes, 1)
        self.assertEqual(data.notes, [])

    def test_local_extraction_keeps_speculation_distinct(self):
        self.assertEqual(classify("可能明天搭车"), "interpretation")
        self.assertEqual(classify("我想去登山"), "plan")
        self.assertEqual(extract_local("我喜欢雨天？"), [])
        self.assertEqual(classify("我们约好了明天搭车"), "plan")
        self.assertEqual(classify("昨天已经到了"), "episode")
        self.assertEqual(
            extract_local("如果我是船长。我们是搭档。我喜欢雨天。明天打算去车站。"),
            [("relationship", "我们是搭档"), ("fact", "我喜欢雨天"), ("plan", "明天打算去车站")],
        )

    def test_distinct_numbers_keep_sign_and_decimal_punctuation(self):
        data = JournalData()
        for text in ("气温 5 度", "气温 -5 度", "气温 0.5 度", "气温 05 度"):
            self.assertIsNotNone(data.remember("fact", text, 0))
        self.assertIsNone(data.remember("fact", "气温 −5 度！", 0))
