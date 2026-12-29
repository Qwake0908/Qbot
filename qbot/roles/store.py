"""Synchronous, namespace-scoped storage for role state and named records."""

import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class ConflictError(Exception):
    """The caller must re-read the current revision before saving."""


@dataclass(frozen=True)
class Record:
    key: str
    text: str = field(repr=False)
    revision: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    key TEXT NOT NULL,
    text TEXT NOT NULL,
    revision INTEGER NOT NULL,
    UNIQUE(namespace, key)
)
"""
_LOOKUP = "SELECT key, text, revision FROM records WHERE namespace = ? AND key = ?"


def _check_namespace(namespace: str) -> None:
    if not isinstance(namespace, str) or not re.fullmatch(r"[0-9a-f]{64}", namespace):
        raise ValueError("Invalid namespace")


def _check_key(key: str) -> None:
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 64
        or key.strip() != key
        or not key.isprintable()
    ):
        raise ValueError("Invalid record key")


def _nonnegative(number: int) -> bool:
    return type(number) is int and 0 <= number < 2**63


def _file_info(path: Path) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.geteuid()
    ):
        raise ValueError("Expected a private regular database file")
    return info


@contextmanager
def database(path: Path, *, readonly=False):
    """Open a pinned private file. Read-only callers never bootstrap a missing DB."""
    path = path.absolute()
    if path.parent.resolve() != path.parent:
        raise ValueError("Invalid database directory")
    if readonly:
        try:
            before = _file_info(path)
        except FileNotFoundError:
            yield None
            return
        if stat.S_IMODE(before.st_mode) != 0o600:
            raise ValueError("Unsafe database mode")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if not os.path.samestat(before, _file_info(path)):
                raise ValueError("Database file changed during open")
            yield db
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Never open and close an existing DB outside SQLite: doing so can drop
    # POSIX locks held by another connection in the same process.
    try:
        fd = os.open(
            path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
        )
    except FileExistsError:
        pass
    else:
        os.close(fd)
    before = _file_info(path)
    if stat.S_IMODE(before.st_mode) != 0o600:
        os.chmod(path, 0o600, follow_symlinks=False)
    uri = path.as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
        if not os.path.samestat(before, _file_info(path)):
            raise ValueError("Database file changed during open")
        yield db


class RoleStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self):
        with database(self.path) as db:
            db.execute(_SCHEMA)
            db.execute("CREATE INDEX IF NOT EXISTS recent ON records(namespace, seq)")
            yield db

    def read(self, namespace: str, key: str) -> Record | None:
        _check_namespace(namespace)
        _check_key(key)
        with self._connect() as db:
            row = db.execute(_LOOKUP, (namespace, key)).fetchone()
            return Record(*row) if row else None

    def recent(
        self, namespace: str, *, query: str = "", limit: int = 5, offset: int = 0
    ) -> list[Record]:
        _check_namespace(namespace)
        if not isinstance(query, str):
            raise ValueError("Invalid query")
        if type(limit) is not int or not 1 <= limit <= 20 or not _nonnegative(offset):
            raise ValueError("Invalid page")
        with self._connect() as db:
            rows = db.execute(
                """SELECT key, text, revision FROM records
                   WHERE namespace = ? AND key <> 'state'
                     AND (instr(key, ?) OR instr(text, ?))
                   ORDER BY seq DESC LIMIT ? OFFSET ?""",
                (namespace, query, query, limit, offset),
            )
            return [Record(*row) for row in rows]

    def save(self, namespace: str, key: str, text: str, revision: int) -> Record:
        _check_namespace(namespace)
        _check_key(key)
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 8192:
            raise ValueError("Invalid record text")
        if not _nonnegative(revision):
            raise ValueError("Invalid revision")
        with self._connect() as db:
            # Acquire the writer lock before checking the revision, even on first use.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(_LOOKUP, (namespace, key)).fetchone()
            if row and row[1] == text and revision in (row[2], row[2] - 1):
                return Record(*row)
            if revision != (row[2] if row else 0):
                raise ConflictError("Record revision changed")
            # Replacement assigns a new sequence, independent of wall-clock changes.
            db.execute(
                """INSERT OR REPLACE INTO records(namespace, key, text, revision)
                   VALUES (?, ?, ?, ?)""",
                (namespace, key, text, revision + 1),
            )
            return Record(key, text, revision + 1)
