"""Optimistic story changes and explicit checkpoints, scoped to one native conversation."""

import hashlib
import json
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from ..roles.store import _SCHEMA, ConflictError, database
from .conditions import valid_variable
from .memory import Note, StoryError, latest, remember

_STORIES = """CREATE TABLE IF NOT EXISTS tavern_stories(
    story TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL)"""
_SAVES = """CREATE TABLE IF NOT EXISTS tavern_saves(
    owner TEXT NOT NULL, name TEXT NOT NULL, created INTEGER NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(owner,name))"""
_RECEIPTS = """CREATE TABLE IF NOT EXISTS tavern_receipts(
    owner TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(owner,receipt))"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(*parts: str) -> str:
    if not all(isinstance(v, str) and v and v.isprintable() and v == v.strip() for v in parts):
        raise ValueError("Missing story identity")
    return hashlib.sha256(_json(parts).encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class Scope:
    owner: str
    story: str
    member: str

    @classmethod
    def create(cls, platform, instance, bot, origin, role, cid, member=""):
        owner = digest("tavern-v1", platform, instance, bot, origin, role)
        story = digest(owner, cid)
        return cls(owner, story, digest(story, "member", member) if member else "")

    def tools(self):
        result = {"session": digest(self.story, "session")}
        if self.member:
            result["member"] = self.member
        return result


@dataclass(repr=False)
class JournalData:
    revision: int = 0
    options: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    next_id: int = 1
    summary: str = ""
    offset: int = 0
    reflected: int = 0
    # A checkpoint carries the old text needed for worldbook windows and sticky expiry.
    scan_tail: list = field(default_factory=list)

    def remember(self, kind, body, at, **options):
        item = remember(self.notes, kind, body, at, next_id=self.next_id, **options)
        if item:
            self.next_id = max(self.next_id, item.id + 1)
        return item

    def variables(self) -> dict:
        values = {}
        for _, key, value in self.changes:
            if value:
                values[key] = value
            else:
                values.pop(key, None)
        return values

    def set_variable(self, at, name: str, value: str):
        if not valid_variable(name, value or "x") or (not value and name not in self.variables()):
            raise StoryError("请指定有效变量名与值，删除时需使用已有名称。")
        if len(self.variables().keys() | {name}) > 64:
            raise StoryError("本局最多 64 个变量。")
        self.changes.append((at, name, value))

    def reset_context(self):
        """Native /clear keeps the CID. Forget derived context but keep explicit story data."""
        self.summary, self.scan_tail = "", []
        self.offset = self.reflected = 0
        self.changes = [(0, k, v) for k, v in self.variables().items()]
        self.notes = [replace(n, at=0) for n in self.notes]

    def has_timeline(self):
        return bool(
            self.summary
            or self.offset
            or self.reflected
            or any(n.at for n in self.notes)
            or any(change[0] for change in self.changes)
        )

    def rewind(self, at: int):
        if at < self.offset:
            raise StoryError("超出整理后的历史范围，请先切回整理前的剧情。")
        self.notes = [n for n in self.notes if n.at <= at]
        self.changes = [row for row in self.changes if row[0] <= at]
        self.reflected = min(at, self.reflected)

    def active_notes(self) -> list[Note]:
        return [note for note in latest(self.notes).values() if note.active]

    @classmethod
    def unpack(cls, data: dict):
        return cls(**(data | {"notes": [Note(**n) for n in data["notes"]]}))


@dataclass(repr=False)
class Point:
    history: list[dict]
    data: JournalData
    tools: dict = field(default_factory=dict)

    @classmethod
    def capture(cls, db, scope, history):
        data = _current(db, scope)
        if not history and data.has_timeline():
            data.reset_context()
        return cls(history, data, _tools(db, scope))

    def pack(self):
        payload = _json(asdict(self))
        if len(payload.encode()) > 16 * 1024 * 1024:
            raise StoryError("存档超过 16 MiB，未保存。")
        return payload

    @classmethod
    def unpack(cls, payload):
        item = json.loads(payload)
        return cls(item["history"], JournalData.unpack(item["data"]), item["tools"])


def _exists(db, name):
    return (
        db is not None
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def _current(db, scope) -> JournalData:
    if _exists(db, "tavern_stories"):
        row = db.execute(
            "SELECT revision, payload FROM tavern_stories WHERE story=?", (scope.story,)
        ).fetchone()
        if row:
            state = JournalData.unpack(json.loads(row[1]))
            state.revision = row[0]
            return state
    return JournalData()


def _tools(db, scope) -> dict:
    if not _exists(db, "records"):
        return {}
    return {
        name: db.execute(
            "SELECT key,text,revision FROM records WHERE namespace=? ORDER BY seq", (namespace,)
        ).fetchall()
        for name, namespace in scope.tools().items()
    }


def _write(db, scope: Scope, data: JournalData, revision: int):
    payload = _json(asdict(data))
    if len(payload.encode()) > 4 * 1024 * 1024:
        raise StoryError("本局资料超过 4 MiB，请清理旧记忆。")
    db.execute(
        "INSERT OR REPLACE INTO tavern_stories VALUES(?,?,?)", (scope.story, revision + 1, payload)
    )


class Journal:
    def __init__(self, root: Path):
        self.path = root / "role-state.sqlite3"

    @contextmanager
    def _transaction(self, scope: Scope, receipt=""):
        with database(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for schema in (_STORIES, _SAVES, _RECEIPTS, _SCHEMA):
                db.execute(schema)
            if receipt:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO tavern_receipts VALUES(?,?)", (scope.owner, receipt)
                ).rowcount
                if not inserted:
                    raise StoryError("这条指令已处理，未重复执行。")
                db.execute(
                    """DELETE FROM tavern_receipts WHERE owner=? AND rowid NOT IN
                       (SELECT rowid FROM tavern_receipts WHERE owner=? ORDER BY rowid DESC LIMIT 256)""",
                    (scope.owner, scope.owner),
                )
            yield db

    def read(self, scope: Scope, receipt="") -> JournalData:
        with database(self.path, readonly=True) as db:
            if (
                receipt
                and _exists(db, "tavern_receipts")
                and db.execute(
                    "SELECT 1 FROM tavern_receipts WHERE owner=? AND receipt=?",
                    (scope.owner, receipt),
                ).fetchone()
            ):
                raise StoryError("这条指令已处理，未重复执行。")
            return _current(db, scope)

    def commit(self, scope: Scope, data: JournalData, receipt=""):
        with self._transaction(scope, receipt) as db:
            if _current(db, scope).revision != data.revision:
                raise ConflictError
            _write(db, scope, data, data.revision)
        data.revision += 1

    def capture(self, scope: Scope, history: list) -> Point:
        with database(self.path, readonly=True) as db:
            if db is not None:
                db.execute("BEGIN")
            return Point.capture(db, scope, history)

    def install(self, scope: Scope, point: Point):
        """Install only into a newly created native CID, before it becomes routable."""
        with self._transaction(scope) as db:
            if _current(db, scope).revision or any(_tools(db, scope).values()):
                raise ConflictError
            _write(db, scope, point.data, 0)
            for name, key in scope.tools().items():
                db.executemany(
                    "INSERT INTO records(namespace,key,text,revision) VALUES(?,?,?,?)",
                    ((key, *row) for row in point.tools.get(name, [])),
                )

    def discard(self, scope: Scope):
        """Rollback a new CID that failed to become active."""
        with self._transaction(scope) as db:
            db.execute("DELETE FROM tavern_stories WHERE story=?", (scope.story,))
            db.executemany(
                "DELETE FROM records WHERE namespace=?", [(ns,) for ns in scope.tools().values()]
            )

    def save_point(self, scope: Scope, history: list, name: str, receipt=""):
        with self._transaction(scope, receipt) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM tavern_saves WHERE owner=?", (scope.owner,)
            ).fetchone()[0]
            if count >= 32:
                raise StoryError("已达 32 个存档上限，请先删除旧存档。")
            payload = Point.capture(db, scope, history).pack()
            if not db.execute(
                "INSERT OR IGNORE INTO tavern_saves VALUES(?,?,?,?)",
                (scope.owner, name, int(time.time()), payload),
            ).rowcount:
                raise StoryError("同名存档已存在，请换一个名称。")

    def saves(self, scope: Scope):
        with database(self.path, readonly=True) as db:
            if not _exists(db, "tavern_saves"):
                return []
            return db.execute(
                "SELECT name,created FROM tavern_saves WHERE owner=? ORDER BY rowid DESC",
                (scope.owner,),
            ).fetchall()

    def load(self, scope: Scope, name: str) -> Point:
        with database(self.path, readonly=True) as db:
            if _exists(db, "tavern_saves"):
                row = db.execute(
                    "SELECT payload FROM tavern_saves WHERE owner=? AND name=?", (scope.owner, name)
                ).fetchone()
                if row:
                    return Point.unpack(row[0])
        raise StoryError("此角色在当前会话没有这个存档。")

    def delete(self, scope: Scope, name: str, receipt=""):
        with self._transaction(scope, receipt) as db:
            if not db.execute(
                "DELETE FROM tavern_saves WHERE owner=? AND name=?", (scope.owner, name)
            ).rowcount:
                raise StoryError("没有这个存档。")
