"""One prompt composer, independent of adapter, provider, and the native database."""

import unittest
from types import SimpleNamespace

from test_tavern import blob, message, row

from qbot.tavern.cards import parse_card
from qbot.tavern.diagnostics import Trace, lint
from qbot.tavern.journal import JournalData
from qbot.tavern.library import Budgets, Profile
from qbot.tavern.prompt import clear_inserts, compose
from qbot.tavern.retrieval import Hit, Item
from qbot.tavern.worldbook import _estimate


class PromptTests(unittest.TestCase):
    def plan(self, *entries, preset="", budget=None, hits=None, **kw):
        self.examples = "<START>\n{{user}}：甲\n{{char}}：乙\n\n<START>\n丙"
        self.card = parse_card(
            blob(
                description="船上的讲解员",
                mes_example=self.examples,
                system_prompt="额外指导",
                post_history_instructions="后置",
                character_book={"entries": list(entries)},
            ),
            advanced=True,
        )
        profile = Profile(
            presets=(("one", preset),), preset="one", budgets=budget or Budgets(), **kw
        )
        self.trace = Trace()
        return compose(
            self.card,
            profile,
            JournalData(),
            [],
            "渡船",
            "游客",
            self.trace,
            hits or {"记忆": [], "文档": []},
        )

    def test_stable_prefix_preserves_examples_and_card_instructions_opt_in(self):
        result = self.plan(row("过江"), preset="你好，{{user}}")
        self.assertTrue(result.prompt.startswith("【共用预设】\n你好，游客"))
        self.assertIn(self.card.render(self.examples, "游客"), result.prompt)
        self.assertNotIn("额外指导", result.prompt)
        self.assertFalse(result.inserts)
        enabled = self.plan(card_instructions=True, examples=False)
        self.assertIn("额外指导", enabled.prompt)
        self.assertIn("后置", enabled.inserts[0][2])
        self.assertNotIn("<START>", enabled.prompt)
        self.assertNotIn("讲解员", str(self.trace))
        self.assertNotIn("过江", str(result))

    def test_block_budgets_and_core_priority(self):
        hits = {
            "记忆": [
                Hit(Item("1", "明天见面", "计划", pinned=True), 1, "置顶"),
                Hit(Item("2", "很长" * 400, "经历"), 0.1, "词面"),
            ],
            "文档": [Hit(Item("doc", "船票" * 100), 0.1, "词面")],
        }
        result = self.plan(
            row("世界书太长" * 100),
            budget=Budgets(total=145, books=8, examples=0, memory=48, documents=8),
            hits=hits,
        )
        self.assertIn("计划，尚未证实或完成", result.prompt)
        for excluded in ("世界书太长", "很长", "船票", "<START>"):
            self.assertNotIn(excluded, result.prompt)
        self.assertIn("总预算不足", str(self.trace.lines("世界书")))
        self.assertIn("预算裁剪", str(self.trace.lines()))
        self.assertLessEqual(_estimate(result.prompt), self.trace.size)
        self.assertLessEqual(self.trace.size, 145)

    def test_depth_prefix_order_and_identity_based_cleanup_preserve_tools(self):
        plan = self.plan(
            row("@@depth 1\n@@role assistant\nA"),
            row("@@depth 8\nB"),
            row("C", position="user_prefix"),
            row("D", position="system_end"),
        )
        original = [
            message("start"),
            message("", "assistant", tool_calls=[{"id": 1}]),
            message("tool", "tool"),
            message("answer", "assistant"),
        ]
        req = SimpleNamespace(contexts=original)
        plan.apply(req)
        self.assertTrue(req.contexts[0]["content"].endswith("B"))
        self.assertTrue(req.contexts[-1]["content"].endswith("C"))
        self.assertEqual(req.contexts[-1]["role"], "user")
        self.assertEqual(req.contexts[-3]["role"], "assistant")
        self.assertTrue(req.contexts[-3]["content"].endswith("A"))
        self.assertEqual(req.contexts[2:4], original[1:3])
        self.assertTrue(plan.prompt.endswith("D"))
        copy = dict(req.contexts[-1])
        req.contexts.append(copy)
        clear_inserts(req)
        self.assertEqual(req.contexts, original + [copy])
        self.assertEqual(len(original), 4)

    def test_lint_and_trace_never_repeat_private_keywords(self):
        self.plan(row("甲", keys=["保密词"]), row("乙", keys=["保密词"]))
        rows = lint(self.card, Profile())
        self.assertIn("重复关键词", str(rows))
        self.assertNotIn("保密词", str(rows))
        self.assertNotIn("保密词", str(self.trace.lines("明细")))
