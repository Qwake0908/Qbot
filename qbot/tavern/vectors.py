"""A content-addressed SQLite cache for explicitly configured AstrBot embeddings."""

import asyncio
import hashlib
import math
import struct
from contextlib import contextmanager, nullcontext
from pathlib import Path

from ..roles.store import database
from .journal import digest
from .retrieval import Item

_SCHEMA = """CREATE TABLE IF NOT EXISTS vectors(
    namespace TEXT NOT NULL, item TEXT NOT NULL, embedding BLOB NOT NULL,
    PRIMARY KEY(namespace, item))"""
_BATCH = 24


def _key(text: str):
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def _adapter_call():
    """Normalize vendor-specific errors without including request data in diagnostics."""
    try:
        yield
    except (PermissionError, TimeoutError):
        raise
    except Exception as exc:
        raise ValueError("Embedding adapter failed") from exc


def _unit(raw):
    if not 1 <= len(raw) <= 8192:
        raise ValueError("Invalid embedding dimension")
    values = tuple(float(x) for x in raw)
    norm = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(norm) or not norm:
        raise ValueError("Invalid vector")
    return tuple(x / norm for x in values)


def invalidate(root: Path, domain: str):
    """Forget derived vectors across provider changes, including suspended builds."""
    path = root / "tavern-index.sqlite3"
    if not path.exists():
        return
    with database(path) as db:
        db.execute(_SCHEMA)
        db.execute("DELETE FROM vectors WHERE namespace GLOB ?", (digest(domain) + ":*",))


class Index:
    def __init__(self, root: Path, context, provider: str, *, authorize=None, write_lock=None):
        self.write_lock = write_lock or nullcontext()
        self.authorize = authorize
        self.path = root / "tavern-index.sqlite3"
        with _adapter_call():
            self.provider = context.get_provider_by_id(provider)
            if not self.provider or not callable(getattr(self.provider, "get_embeddings", None)):
                raise ValueError("No embedding provider")
            # Some adapters populate model but leave get_model() empty.
            model = getattr(self.provider, "get_model", lambda: "")() or getattr(
                self.provider, "model", ""
            )
        self.identity = digest(provider, str(model or "default"))

    async def _save(self, action, *args):
        # An edit may delete a memory while the provider is preparing its embedding.
        # Only publish a result for the still-authorized version, serialized with edits.
        async with self.write_lock:
            if self.authorize:
                await self.authorize()
            await asyncio.to_thread(action, *args)

    def _read(self, namespace, keys, dim):
        vectors = {}
        with database(self.path, readonly=True) as db:
            if (
                db is None
                or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vectors'"
                ).fetchone()
            ):
                return vectors
            cursor = db.execute(
                "SELECT item,embedding FROM vectors WHERE namespace=?", (namespace,)
            )
            for key, packed in cursor:
                if key in keys and len(packed) == dim * 4:
                    vectors[key] = packed
        return vectors

    def _write(self, namespace, vectors, reset):
        with database(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            if reset:
                db.execute("DELETE FROM vectors WHERE namespace=?", (namespace,))
            db.executemany(
                "INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                ((namespace, key, value) for key, value in vectors.items()),
            )

    async def embed(self, texts):
        with _adapter_call():
            async with asyncio.timeout(10):
                raw = await self.provider.get_embeddings(texts)
            if len(raw) != len(texts):
                raise ValueError("Incomplete vector batch")
            result = [_unit(x) for x in raw]
        if len({len(x) for x in result}) != 1:
            raise ValueError("Embedding dimension drift")
        return result

    async def query(self, text, cache=None):
        """A cache belongs to a single authorized turn, never to a conversation."""
        key = (self.identity, text)
        if cache is not None and key in cache:
            return cache[key]
        (vector,) = await self.embed([text])
        if cache is not None:
            cache[key] = vector
        return vector

    async def _batch(self, values, dim):
        if self.authorize:
            await self.authorize()
        vectors = await self.embed(list(values.values()))
        if dim and len(vectors[0]) != dim:
            raise ValueError("Embedding dimension drift")
        return {
            key: struct.pack(f"<{len(vector)}f", *vector)
            for key, vector in zip(values, vectors, strict=True)
        }

    async def search(self, domain: str, items: list[Item], query_vector):
        namespace = digest(domain) + ":" + self.identity
        values = {_key(x.text): x.text for x in items}
        dim = len(query_vector)
        if len(values) * dim > 16_000_000:
            raise ValueError("Index too large")
        vectors = await asyncio.to_thread(self._read, namespace, values, dim)
        missing = {key: value for key, value in values.items() if key not in vectors}
        incomplete = len(missing) > _BATCH
        if missing and not incomplete:
            batch = await self._batch(missing, dim)
            await self._save(self._write, namespace, batch, False)
            vectors.update(batch)

        def cosine():
            scores = {}
            for i, item in enumerate(items):
                packed = vectors.get(_key(item.text))
                if packed:
                    scores[i] = math.sumprod(struct.unpack(f"<{dim}f", packed), query_vector)
            return scores

        return await asyncio.to_thread(cosine), incomplete

    def _staged(self, namespace, keys):
        with database(self.path, readonly=True) as db:
            if (
                db is None
                or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vectors'"
                ).fetchone()
            ):
                return {}
            return {
                k: v
                for k, v in db.execute(
                    "SELECT item,embedding FROM vectors WHERE namespace=?", (namespace,)
                )
                if k in keys
            }

    def _publish(self, namespace, staging, vectors):
        with database(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            db.execute("DELETE FROM vectors WHERE namespace IN (?,?)", (namespace, staging))
            db.executemany(
                "INSERT INTO vectors VALUES(?,?,?)",
                ((namespace, key, value) for key, value in vectors.items()),
            )

    async def rebuild(self, domain: str, items: list[Item], checkpoint, *, job="", resume=False):
        """Private staging can be resumed after a restart. Only the final swap is live."""
        namespace = digest(domain) + ":" + self.identity
        staging = namespace + ":" + digest("staging", job or "manual")
        values = {_key(x.text): x.text for x in items}
        vectors = {}
        if resume:
            vectors = await asyncio.to_thread(self._staged, staging, values)
        dims = {len(x) // 4 for x in vectors.values()}
        if len(dims) > 1:
            raise ValueError("Staged dimensions disagree")
        dim = next(iter(dims), 0)
        if not resume:
            await self._save(self._write, staging, {}, True)
        pending = [(k, v) for k, v in values.items() if k not in vectors]
        for offset in range(0, len(pending), _BATCH):
            await checkpoint(len(vectors), len(values))
            batch = await self._batch(dict(pending[offset : offset + _BATCH]), dim)
            dim = len(next(iter(batch.values()))) // 4
            if dim * len(values) > 16_000_000:
                raise ValueError("Index too large")
            await self._save(self._write, staging, batch, False)
            vectors.update(batch)
        await checkpoint(len(values), len(values))
        await self._save(self._publish, namespace, staging, vectors)
