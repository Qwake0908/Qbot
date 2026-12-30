"""Worldbook evidence must stay within the same grants, history, and insertion budget."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from test_tavern import blob, message, row
from test_tavern_sessions import TavernFixture

from qbot.tavern.book_vectors import book_items, score_books
from qbot.tavern.cards import CardError, parse_book, parse_card
from qbot.tavern.diagnostics import Trace
from qbot.tavern.journal import JournalData
from qbot.tavern.library import BookMatch, Budgets, Profile, _profile
from qbot.tavern.worldbook import scan_books
from scripts.import_v3 import import_cards


def card(*rows, **options):
    return parse_card(blob(character_book={"entries": list(rows), **options}), advanced=True)


def profile(mode="hybrid", **options):
    return Profile(book_match=BookMatch(mode=mode, **options))


class MatchingTests(unittest.TestCase):
    def scan(self, c, scores, text="渡船", *, mode="hybrid", history=(), extra=None, limit=2, **kw):
        result = scan_books(
            c,
            {"card": c.book, **(extra or {})},
            history,
            text,
            "旅客",
            match=BookMatch(mode=mode, limit=limit),
            scores={("card", i): v for i, v in enumerate(scores)}
            if isinstance(scores, list)
            else scores,
            **kw,
        )
        self.why = {(x.book, x.uid): x.reason for x in result.decisions}
        self.timers = result.timers
        return [x.content for x in result.entries]

    def test_config_layering_and_explicit_provider_grants(self):
        cfg = {
            "defaults": {"embedding_provider": "v", "book_match": {"mode": "semantic", "limit": 4}},
            "roles": {
                "ferry": {"book_match": {"mode": "hybrid", "provider": "w", "query_prefix": "Q: "}}
            },
        }
        one = _profile(cfg, "ferry", None)
        self.assertEqual(one.book_provider, "w")
        self.assertEqual(one.embedding_provider, "v")
        self.assertEqual(one.book_match.limit, 4)
        self.assertEqual(one.book_match.query_prefix, "Q: ")
        self.assertEqual(_profile(cfg, "other", None).book_provider, "v")
        self.assertFalse(Profile(embedding_provider="v").book_provider)
        self.assertFalse(replace(one, budgets=Budgets(books=0)).book_provider)
        for v in [
            1,
            {"mode": "unknown"},
            {"limit": True},
            {"limit": 0},
            {"threshold": float("nan")},
            {"threshold": "0.7"},
            {"keyword_bonus": 1.1},
            {"provider": " x"},
            {"unknown": False},
            {"passage_prefix": "bad\nline"},
            {"query_prefix": "X" * 161},
            {"selective_exclude": "A"},
            {"selective_exclude": [""]},
            {"selective_exclude": ["a", "a"]},
        ]:
            with self.subTest(v=v), self.assertRaises(CardError):
                _profile({"defaults": {"book_match": v}}, "ferry", None)

    def test_keyword_unchanged_and_semantic_can_abstain_or_recover(self):
        c = card(row("甲"), row("乙", keys=["码头"]))
        self.assertEqual(self.scan(c, [0.01, 0.95], mode="keyword"), ["甲"])
        self.assertEqual(self.scan(c, [0.43, 0.49], mode="semantic"), [])
        self.assertEqual(self.scan(c, [0.43, 0.49]), ["甲"])
        self.assertEqual(self.scan(c, [0.01, 0.95]), ["乙"])
        self.assertEqual(self.scan(c, [0.01, 0.95], mode="semantic"), ["乙"])
        self.assertEqual(self.scan(c, [0.1, 0.4], "换个话题", history=[message("码头")]), [])
        self.assertEqual(self.scan(c, None), ["甲"])
        self.assertEqual(self.scan(c, {}), [])

    def test_secondary_evidence_must_be_independent_and_respect_exclusions(self):
        c = card(row("双词", keys=["船票"], selective=True, secondary_keys=["票", "船票", "退票"]))
        self.assertEqual(self.scan(c, [0.99], "我买了船票"), [])
        self.assertIn("重叠", self.why["card", 0])
        self.assertEqual(self.scan(c, [0.99], "船票能退票吗？"), ["双词"])
        h = [message("先说退票")]
        self.assertEqual(self.scan(c, [0.43], "我买了船票", history=h), [])
        self.assertEqual(self.scan(c, [0.54], "我买了船票", history=h), ["双词"])
        self.assertEqual(self.why["card", 0], "语义 0.540")
        self.assertEqual(self.scan(c, [0.99], "我买了船票", mode="keyword"), ["双词"])
        self.assertEqual(self.scan(c, [0.99], "问一下航班", mode="semantic"), ["双词"])
        self.assertEqual(self.scan(c, [0.99], "问一下航班"), [])
        self.assertEqual(self.scan(c, [0.1], "船票能退票吗？"), [])
        for mode in ("semantic", "hybrid"):
            for logic in (1, 2):
                c = card(
                    row("甲", selective=True, secondary_keys=["停运", "风暴"], selectiveLogic=logic)
                )
                self.assertEqual(self.scan(c, [1], "渡船因风暴停运", mode=mode), [])
        c = card(row("乙", keys=["渡船", "东站"], all_keys=True))
        self.assertEqual(self.scan(c, [0.99]), [])

    def test_budget_group_and_placement_before_counting_limit(self):
        c = card(
            row("常", constant=True),
            row("很长的条目", keys=["门"]),
            row("A", keys=["门"], group="客轮"),
            row("B", keys=["灯"], group="客轮"),
            row("C", keys=["西站"]),
            row("D", keys=["北站"]),
        )
        self.assertEqual(
            self.scan(c, [0, 0.98, 0.77, 0.89, 0.82, 0.64], budget=3), ["常", "B", "C"]
        )
        self.assertEqual(self.why["card", 1], "总预算不足")
        self.assertEqual(self.why["card", 5], "召回条数限制")
        self.assertEqual(self.scan(c, [0, 0.1, 0.77, 0.89, 0.15, 0.14]), ["常", "B"])
        self.assertEqual(self.why["card", 2], "互斥组")
        other = parse_book({"entries": [row("外", id=1)]})
        self.assertEqual(
            self.scan(c, {("card", 1): 0.6, ("other", 1): 0.9}, extra={"other": other}, limit=1),
            ["常", "外"],
        )

    def test_selective_exclusions_do_not_block_normal_constant_or_negative_rules(self):
        c = card(
            row("常", constant=True),
            row("普通"),
            row("双词", selective=True, secondary_keys=["船票"]),
            row("排除", selective=True, secondary_keys=["风暴"], selectiveLogic=2),
        )
        for mode, ranked in (
            ("keyword", False),
            ("hybrid", False),
            ("hybrid", True),
            ("semantic", True),
        ):
            with self.subTest(mode=mode, ranked=ranked):
                batch = scan_books(
                    c,
                    {"card": c.book},
                    [],
                    "DEMO 渡船 船票",
                    "游客",
                    match=BookMatch(mode=mode, selective_exclude=("demo",), limit=4),
                    scores={("card", i): 0.95 for i in range(4)} if ranked else None,
                )
                self.assertEqual([entry.content for entry in batch.entries], ["常", "普通", "排除"])
                self.assertIn("本轮命中排除词", [d.reason for d in batch.decisions])

    def test_conditions_delay_zero_depth_and_recursion(self):
        c = card(
            row("钥匙"),
            row("门", keys=["钥匙"], selective=True, secondary_keys=["渡船"]),
            row("受限", condition="潮位 >= 3"),
            row("禁", scan_depth=0),
            row("延", delay=2),
            recursive_scanning=True,
        )
        self.assertEqual(self.scan(c, [0.9] * 5), ["钥匙", "门"])
        self.assertIn("递归1", self.why["card", 1])
        self.assertEqual(self.why["card", 2], "变量条件不符")
        self.assertEqual(self.why["card", 3], "扫描窗口为零")
        self.assertEqual(self.why["card", 4], "尚未启用")
        self.assertEqual(
            self.scan(
                c, [0.8, 0.1, 0.9, 0.9, 0.95], mode="semantic", offset=2, variables={"潮位": "4"}
            ),
            ["受限", "延"],
        )

    def test_only_admitted_hits_can_start_timers_and_edits_invalidate_them(self):
        c = card(row("灯", sticky=3, cooldown=2))
        self.assertEqual(self.scan(c, [0.02]), [])
        self.assertFalse(self.timers)
        self.assertEqual(self.scan(c, [0.02], "别处", history=[message("渡船")]), [])
        self.assertEqual(self.scan(c, [0.9], "灯塔", budget=0), [])
        self.assertFalse(self.timers)
        self.assertEqual(self.scan(c, [0.9], "灯塔", offset=7), ["灯"])
        timers = self.timers.copy()
        h = [message("灯塔"), message("嗯", "assistant")]
        self.assertEqual(self.scan(c, [0.01], "别处", history=h, offset=7, timers=timers), ["灯"])
        self.assertEqual(self.why["card", 0], "持续")
        self.assertEqual(timers, self.timers)
        self.assertEqual(
            self.scan(c, [0.9], history=h + [message("别处")], offset=7, timers=timers), []
        )
        self.assertEqual(self.why["card", 0], "冷却中")
        self.assertEqual(
            self.scan(c, [0.01], "别处", history=[message("已编辑")], offset=7, timers=timers), []
        )
        self.assertEqual(self.scan(c, [0.9], history=h * 3, offset=7, timers=timers), ["灯"])


class VectorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lock = asyncio.Lock()
        self.embed = AsyncMock(side_effect=lambda texts: [[1.0, 2.0] for t in texts])
        self.provider = SimpleNamespace(
            get_embeddings=self.embed, get_model=lambda: "", model="first"
        )
        self.lookup = Mock(return_value=self.provider)
        self.plugin = SimpleNamespace(
            data_dir=self.root, context=SimpleNamespace(get_provider_by_id=self.lookup)
        )
        self.auth = AsyncMock()
        self.c = card(row("正文{{user}}"))
        self.p = profile(provider="custom", query_prefix="Q: ", passage_prefix="D: ")

    async def query(self, *, c=None, p=None, role_id="ferry", text="码头", simulation=False):
        self.trace = Trace(simulation=simulation)
        return await score_books(
            self.plugin,
            SimpleNamespace(tavern=c or self.c, role_id=role_id),
            p or self.p,
            JournalData(),
            [message("秘密历史")],
            text,
            self.trace,
            self.auth,
            self.lock,
        )

    async def test_no_unrequested_transmission_or_index_writes(self):
        self.assertIsNone(await self.query(p=Profile(embedding_provider="existing")))
        self.assertIsNone(await self.query(simulation=True))
        self.assertIn("模拟", str(self.trace.warnings))
        self.assertIsNone(await self.query(p=replace(self.p, budgets=Budgets(books=0))))
        self.assertEqual(await self.query(text=" "), {})
        self.assertEqual(await self.query(p=replace(self.p, embedded=False)), {})
        self.assertEqual(
            await self.query(
                c=card(
                    row(constant=True), row(scan_depth=0), row(condition="潮位 = 1"), row(delay=3)
                )
            ),
            {},
        )
        self.assertIsNone(await self.query(p=profile()))
        self.assertIn("未配置", str(self.trace.warnings))
        self.lookup.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_content_addressed_cache_and_model_change_same_dimension(self):
        a = await self.query()
        self.assertAlmostEqual(a[("card", 0)], 1)
        self.assertEqual(self.lookup.call_args.args, ("custom",))
        self.assertEqual(
            [c.args[0] for c in self.embed.await_args_list], [["Q: 码头"], ["D: 正文{{user}}"]]
        )
        await self.query()
        self.assertEqual(self.embed.await_count, 3)
        self.provider.model = "second"
        await self.query()
        self.assertEqual(self.embed.await_count, 5)
        await self.query(role_id="train")
        self.assertEqual(self.embed.await_count, 7)
        other = card(row("新版"))
        await self.query(c=other)
        self.assertEqual(self.embed.await_count, 9)
        await self.query(
            c=other, p=replace(self.p, book_match=replace(self.p.book_match, provider="local"))
        )
        self.assertEqual(self.embed.await_count, 11)
        self.assertNotIn("秘密历史", str(self.embed.await_args_list))
        self.assertNotIn("正文", str(self.trace))

    async def test_only_currently_unlocked_entries_are_candidates_after_history_edits(self):
        c = card(row("甲", condition="潮位 = 2"), row("乙", condition="潮位 = 3"))
        data = JournalData(offset=7, changes=[(7, "潮位", "2"), (8, "潮位", "3"), (9, "潮位", "")])
        self.assertEqual(list(book_items(c, self.p, data, [])), [("card", 0)])
        self.assertEqual(list(book_items(c, self.p, data, [message("a")])), [("card", 1)])
        self.assertEqual(book_items(c, self.p, data, [message("a")] * 2), {})

    async def test_vetoed_only_entry_skips_query_and_index(self):
        c = card(row("双词", selective=True, secondary_keys=["船票"]))
        p = profile(provider="test", selective_exclude=("仅作示例",))
        self.assertEqual(await self.query(c=c, p=p, text="渡船 船票 仅作示例"), {})
        self.lookup.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    async def test_errors_are_visible_and_cannot_reveal_private_data(self):
        for x in (RuntimeError("PRIVATE"), TimeoutError(), [], [[float("nan")]], [[0]]):
            self.embed.side_effect = [x]
            self.assertIsNone(await self.query())
            self.assertIn("使用关键词", str(self.trace.warnings))
            self.assertNotIn("PRIVATE", str(self.trace.warnings))
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_large_book_fallback_and_authorization_between_calls(self):
        c = card(*(row(f"项目{i}") for i in range(25)))
        self.assertIsNone(await self.query(c=c))
        self.assertIn("重建", str(self.trace.warnings))
        self.assertEqual(self.embed.await_count, 1)
        self.auth.side_effect = [None, PermissionError()]
        with self.assertRaises(PermissionError):
            await self.query()
        self.assertEqual(self.embed.await_count, 2)
        self.assertEqual(list(self.root.iterdir()), [])


class BookFlowTests(TavernFixture):
    async def install(self, options="", *, entries=(), separate=False, docs=False):
        assets = self.root / "assets"
        assets.mkdir()
        fields = ["[roles.ferry]"]
        if docs:
            (assets / "documents").mkdir()
            (assets / "documents/port.txt").write_text("Passenger information")
            fields.extend(['documents=["port.txt"]', 'embedding_provider="retrieval"'])
        if entries:
            (assets / "books").mkdir()
            (assets / "books/port.json").write_text(json.dumps({"entries": list(entries)}))
            fields.extend(['books=["port"]', "embedded=false"])
        fields.extend(["[roles.ferry.book_match]", 'mode="hybrid"'])
        if separate or not docs:
            fields.append('provider="catalog"')
        fields.append(options)
        (assets / "settings.toml").write_text("\n".join(fields))
        with redirect_stdout(io.StringIO()):
            import_cards(self.root, [], tavern=assets, apply=True)
        await self.switch("ferry")
        self.catalog = AsyncMock(side_effect=lambda values: [[1.0, 0.0] for _ in values])
        self.docs = AsyncMock(side_effect=lambda values: [[1.0, 0.0] for _ in values])
        self.plugin.context.get_provider_by_id = {
            "catalog": SimpleNamespace(get_embeddings=self.catalog),
            "retrieval": SimpleNamespace(get_embeddings=self.docs),
        }.__getitem__

    async def inject(self, text):
        event = self.event(text)
        await self.plugin.prepare_qq_reply(event)
        return event, await self.request(event)

    async def test_opt_in_service_is_separate_and_retries_and_simulation_are_free(self):
        await self.install('query_prefix="q: "\npassage_prefix="d: "', separate=True, docs=True)
        sim = await self.command("酒馆模拟 map")
        self.assertIn("模拟跳过世界书向量", sim)
        self.assertIn("模拟跳过世界书向量", await self.command("酒馆模拟 世界书 map"))
        self.catalog.assert_not_awaited()
        self.docs.assert_not_awaited()
        self.assertFalse((self.root / "tavern-index.sqlite3").exists())
        event, req = await self.inject("north")
        self.assertIn("Northern route", req.system_prompt)
        self.assertEqual(
            [x.args[0] for x in self.catalog.await_args_list], [["q: north"], ["d: Northern route"]]
        )
        self.assertNotIn("Northern route", str(self.docs.await_args_list))
        self.assertIn("世界书混合", await self.command("酒馆诊断"))
        detail = await self.command("酒馆诊断 世界书")
        self.assertIn("语义", detail)
        self.assertNotIn("Northern route", detail)
        self.assertEqual((await self.request(event)).system_prompt, req.system_prompt)
        self.assertEqual(self.catalog.await_count, 2)
        await self.command("世界书 关 card")
        _, req = await self.inject("north")
        self.assertNotIn("Northern route", req.system_prompt)
        self.assertEqual(self.catalog.await_count, 2)

    async def test_shared_query_once_per_turn_and_distinct_index(self):
        await self.install(docs=True)
        for i in (1, 2):
            _, req = await self.inject("north")
            self.assertIn("Northern route", req.system_prompt)
            calls = [a.args[0] for a in self.docs.await_args_list]
            self.assertEqual(calls.count(["north"]), i)
            self.assertEqual(calls.count(["Northern route"]), 1)
        self.catalog.assert_not_awaited()

    async def test_book_list_shows_setting_diagnostics_show_actual_mode(self):
        await self.install()
        for command in ("世界书", "酒馆详情"):
            response = await self.command(command)
            self.assertIn("匹配设置 混合", response)
            self.assertNotIn("catalog", response)
        self.assertIn("关键词模拟", await self.command("酒馆模拟 世界书 north"))
        self.catalog.assert_not_awaited()
        await self.inject("north")
        self.assertIn("世界书匹配 · 混合", await self.command("酒馆诊断 世界书"))
        self.catalog.side_effect = TimeoutError()
        await self.inject("map")
        self.assertIn("关键词回退", await self.command("酒馆诊断 世界书"))
        self.assertIn("匹配设置 混合", await self.command("世界书"))
        await self.command("世界书 关")
        self.assertIn("匹配设置 已关闭", await self.command("世界书"))

    async def test_revocation_blocks_body_and_retry_and_timeout_falls_back(self):
        await self.install()
        self.catalog.side_effect = TimeoutError("private")
        _, req = await self.inject("map")
        self.assertIn("Northern route", req.system_prompt)
        status = await self.command("酒馆诊断")
        self.assertIn("使用关键词", status)
        self.assertIn("TimeoutError", await self.command("酒馆诊断 世界书"))
        self.assertNotIn("private", status)

        async def revoke(values):
            self.access.write_text("[roles.ferry]\nenabled=false")
            return [[1.0] for _ in values]

        self.catalog.side_effect = revoke
        event, req = await self.inject("north")
        self.assertTrue(event.is_stopped())
        self.assertEqual(req.system_prompt, "base")
        self.assertEqual(self.catalog.await_count, 2)
        self.assertFalse((self.root / "tavern-index.sqlite3").exists())

    async def test_rebuild_with_only_a_worldbook_provider(self):
        await self.install(entries=[row(f"Pier {i}") for i in range(25)])
        _, req = await self.inject("north")
        self.assertNotIn("Pier ", req.system_prompt)
        self.assertIn("酒馆重建", await self.command("酒馆诊断"))
        self.assertIn("运行中", await self.command("酒馆重建"))
        await asyncio.gather(*(v[0] for v in self.plugin.tavern.jobs.active.values()))
        self.assertIn("世界书 25", await self.command("酒馆任务"))
        self.assertEqual([len(x.args[0]) for x in self.catalog.await_args_list], [1, 24, 1])
        _, req = await self.inject("north")
        self.assertEqual(req.system_prompt.count("Pier "), 2)
        self.assertEqual(self.catalog.await_count, 4)

    async def test_time_rules_follow_only_actual_hits_and_do_not_resend_history(self):
        await self.install(entries=[row("Tower", sticky=3, cooldown=2)])
        self.catalog.side_effect = lambda vs: [
            [1.0, 0.0] if v in ("Tower", "lighthouse") else [0.0, 1.0] for v in vs
        ]
        _, req = await self.inject("lighthouse")
        self.assertIn("Tower", req.system_prompt)
        await self.append("lighthouse", "private history")
        _, req = await self.inject("rain")
        self.assertIn("Tower", req.system_prompt)
        self.assertIn("持续", await self.command("酒馆诊断 世界书"))
        await self.append("rain", "ok")
        _, req = await self.inject("lighthouse")
        self.assertNotIn("Tower", req.system_prompt)
        self.assertIn("冷却", await self.command("酒馆诊断 世界书"))
        await self.append("lighthouse", "ok")
        _, req = await self.inject("lighthouse")
        self.assertIn("Tower", req.system_prompt)
        self.assertNotIn("private history", str(self.catalog.await_args_list))

    async def test_selective_exclusion_interrupts_sticky_and_respects_simulation(self):
        await self.install(
            'selective_exclude=["取消"]',
            entries=[row("Pier", selective=True, secondary_keys=["船票"], sticky=7, scan_depth=1)],
        )
        sim = await self.command("酒馆模拟 世界书 取消渡船船票")
        self.assertIn("本轮命中排除词", sim)
        self.catalog.assert_not_awaited()
        _, req = await self.inject("渡船船票")
        self.assertIn("Pier", req.system_prompt)
        await self.append("渡船船票", "好")
        _, req = await self.inject("取消")
        self.assertNotIn("Pier", req.system_prompt)
        self.assertIn("本轮命中排除词", await self.command("酒馆诊断 世界书"))
        self.assertEqual(self.catalog.await_count, 2)
        await self.append("取消", "好")
        _, req = await self.inject("天气")
        self.assertNotIn("Pier", req.system_prompt)
