"""Deterministic offline ranking and optional provider contracts."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from qbot.tavern.library import Material, Profile
from qbot.tavern.retrieval import Item, builtin, chunks, documents, materials, rank
from qbot.tavern.vectors import Index


class Embeddings:
    def __init__(self):
        self.calls = []
        self.extra = 0

    async def get_embeddings(self, texts):
        self.calls.append(texts)
        return [[1, int("船" in x or "渡口" in x) * 3] + [1] * self.extra for x in texts]


class RankingTests(unittest.IsolatedAsyncioTestCase):
    def test_chunk_boundaries_progress_and_non_latin_terms(self):
        text = "信号灯。" * 60 + "\n\n" + "车站。" * 580
        parts = list(chunks(text))
        self.assertTrue(parts[0].endswith("信号灯。"))
        self.assertTrue(all(0 < len(p) <= 480 for p in parts))
        self.assertIn(parts[0][-48:], parts[1])
        items = documents(Profile(documents=(("a.md", text), ("b.md", "北站的夜间船票"))))
        self.assertEqual(rank(items, "如何买夜间船票")[0].item.label, "b.md")
        self.assertEqual(rank(items, "no match"), [])
        self.assertEqual(rank([Item("x", "坐ABC线")], "abc")[0].item.key, "x")

    def test_sparse_query_counts_mixed_words_and_overlapping_pairs(self):
        from collections import Counter
        from qbot.tavern.retrieval import _frequencies, tokens

        for text in ["ＡＢＣ站台去ABC线", "好好好，站台在北边。", "Café café 12！한국어"]:
            original = Counter(tokens(text))
            for keys in (set(original), {"好", "好好", "abc", "café", "不匹配"}):
                size, matches = _frequencies(text, keys)
                self.assertEqual(size, sum(original.values()))
                self.assertEqual(matches, {w: original[w] for w in keys & original.keys()})

    def test_semantics_pin_and_time_reorder(self):
        now = 20 * 86400
        items = [
            Item("1", "旧目标", created=now - 7 * 86400),
            Item("2", "昨天刚来", created=now - 86400),
            Item("3", "一直保留", created=1, pinned=True),
            Item("4", "没有相同字"),
        ]
        self.assertEqual([h.item.key for h in rank(items, "上周", now=now)], ["3", "1"])
        self.assertEqual([h.item.key for h in rank(items, "最近", now=now)], ["3", "2"])
        result = rank(items, "未命中", {2: 0.1, 3: 0.99}, now=now)
        self.assertEqual([h.item.key for h in result], ["3", "4"])
        self.assertEqual(result[1].reason, "向量")

    def test_style_and_secondary_hit_are_exclusive_across_categories(self):
        items = tuple(
            Material("a", key, key, ("雨",), other, dim, 0, False)
            for key, other, dim in [
                ("fog", (), "weather"),
                ("snow", ("船",), "weather"),
                ("short", (), "pace"),
                ("long", ("船",), "pace"),
            ]
        )
        choices, dropped = materials(
            Profile(materials=items, style="one", styles=(("one", ("a/short",)),)), "雨中乘船"
        )
        self.assertEqual([x.item.text for x in choices], ["short", "snow"])
        self.assertEqual(dropped["a/fog"], "同维度已选择")
        self.assertEqual(dropped["a/long"], "同维度已选择")

    async def test_native_results_are_filtered_and_aggregate_never_used(self):
        context = SimpleNamespace(
            kb_manager=SimpleNamespace(
                retrieve=AsyncMock(
                    return_value={
                        "context_text": "injected aggregate",
                        "results": [
                            {"kb_name": "A", "doc_name": "a.md", "content": "allowed"},
                            {"kb_name": "A", "doc_name": "b.md", "content": "other"},
                            {"kb_name": "B", "doc_name": "a.md", "content": "foreign"},
                            {"kb_name": "A", "doc_name": "a.md", "content": "allowed"},
                        ],
                    }
                )
            )
        )
        self.assertEqual(await builtin(context, (), "query"), [])
        result = await builtin(context, ("kb:A/a.md",), "query")
        self.assertEqual([x.item.text for x in result], ["allowed"])
        self.assertEqual(context.kb_manager.retrieve.await_args.kwargs["kb_names"], ["A"])
        context.kb_manager.retrieve.return_value = {}
        with self.assertRaises(ValueError):
            await builtin(context, ("kb:A",), "query")

    async def test_index_cache_rebuild_drift_and_cancellation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        provider = Embeddings()
        index = Index(root, SimpleNamespace(get_provider_by_id=lambda _: provider), "vectors")
        items = [Item("11", "渡口"), Item("22", "推车")]
        query = (await index.embed(["船"]))[0]
        semantic, partial = await index.search("documents", items, query)
        self.assertFalse(partial)
        self.assertEqual(rank(items, "船", semantic)[0].item.key, "11")
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual((await index.search("documents", items, query))[0], semantic)
        self.assertEqual(len(provider.calls), 2)
        await index.search("story-2", items, query)
        self.assertEqual(len(provider.calls), 3)
        self.assertEqual(index.path.stat().st_mode & 0o777, 0o600)
        many = [Item(str(i), "船" + str(i)) for i in range(30)]
        self.assertTrue((await index.search("documents", many, query))[1])

        async def cancel(offset, total):
            if offset:
                raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await index.rebuild("documents", many, cancel)
        self.assertEqual((await index.search("documents", items, query))[0], semantic)
        await index.rebuild("documents", many, AsyncMock())
        self.assertFalse((await index.search("documents", many, query))[1])
        provider.extra = 1
        new_query = (await index.embed(["船"]))[0]
        self.assertTrue((await index.search("documents", many, new_query))[1])
        with self.assertRaises(ValueError):
            await index.search("new", items, query)
