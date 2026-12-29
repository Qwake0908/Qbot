"""Deterministic book decisions across retries, branches, and budgets."""

import unittest

from test_tavern import blob, message, row

from qbot.tavern.cards import CardError, parse_book, parse_card
from qbot.tavern.worldbook import scan_books


class RuleTests(unittest.TestCase):
    def scan(self, *rows, text="渡船", history=(), extra=None, **options):
        card = parse_card(
            blob(
                character_book={
                    "entries": list(rows),
                    "scan_depth": 1,
                    "recursive_scanning": True,
                }
            ),
            advanced=True,
        )
        result = scan_books(
            card, {"card": card.book, **(extra or {})}, history, text, "乘客", **options
        )
        self.why = {(item.book, item.uid): item.reason for item in result.decisions}
        return [entry.content for entry in result.entries]

    def test_group_weight_order_and_budget_under_multiple_books(self):
        second = parse_book(
            {
                "entries": {
                    "7": {
                        "uid": 7,
                        "key": ["渡船"],
                        "content": "乙",
                        "group": "天气",
                        "groupWeight": 30,
                        "order": 1,
                    }
                },
                "token_budget": 1,
            }
        )
        self.assertEqual(
            self.scan(
                row("甲", group="天气"), row("丙丁"), row("戊"), extra={"harbor": second}, budget=2
            ),
            ["乙", "戊"],
        )
        self.assertEqual(self.why[("card", 0)], "互斥组")
        self.assertEqual(self.why[("card", 1)], "总预算不足")
        self.assertEqual(self.why[("harbor", 7)], "本条")

    def test_native_null_timers_and_default_insertion(self):
        entry = row(
            "甲",
            sticky=None,
            delay=None,
            cooldown=None,
            role=None,
            depth=None,
            scanDepth=None,
            position=4,
        )
        self.assertEqual(self.scan(entry), ["甲"])

    def test_conditions_fail_closed_with_earlier_variable_values(self):
        first = row("甲", extensions={"conditions": ["潮位 >= 3", "时段 in 晨,昏"], "sticky": 5})
        for values in ({}, {"潮位": "10", "时段": "午"}, {"潮位": "高", "时段": "晨"}):
            self.assertEqual(self.scan(first, variables=values), [])
            self.assertIn("变量条件不符", self.why.values())
        self.assertEqual(self.scan(first, variables={"潮位": "10", "时段": "昏"}), ["甲"])
        self.assertEqual(
            self.scan(
                first,
                history=[message("渡船")],
                text="…",
                changes=((1, "潮位", "10"), (1, "时段", "晨")),
            ),
            [],
        )
        self.assertEqual(
            self.scan(
                first,
                history=[message("渡船")],
                text="…",
                changes=((0, "潮位", "10"), (0, "时段", "晨")),
            ),
            ["甲"],
        )
        for invalid in ("潮位 > 高", "foo()", "潮位=1 || x>0", "时段 in ,中午"):
            with self.assertRaises(CardError):
                self.scan(row(condition=invalid))

    def test_message_delay_sticky_cooldown_then_new_trigger(self):
        entry = row("甲", extensions={"delay": 1, "sticky": 2, "cooldown": 2})
        for i, expected in enumerate(["尚未启用", "本条", "持续", "冷却中", "冷却中", "本条"]):
            self.scan(entry, history=[message("渡船")] * i)
            self.assertEqual(self.why[("card", 0)], expected)
        self.assertEqual(self.scan(entry, offset=7), ["甲"])
        self.assertEqual(self.scan(entry), [])

    def test_no_recursion_from_unselected_or_protected_entries(self):
        rows = [
            row("甲"),
            row("乙", keys=["甲"]),
            row("丙", keys=["乙"]),
            row("丁", keys=["丙"]),
            row("渡船", keys=["丁"]),
            row("禁", keys=["甲"], exclude_recursion=True),
        ]
        self.assertEqual(self.scan(*rows), ["甲", "乙", "丙", "丁"])
        self.assertEqual(self.why[("card", 3)], "递归3")
        self.assertEqual(self.scan(row("甲", prevent_recursion=True), *rows[1:]), ["甲"])
        self.assertEqual(self.scan(row("甲甲"), *rows[1:], budget=1), [])
        self.assertEqual(self.why[("card", 1)], "主关键词未命中")

    def test_native_and_decorated_depth_and_role(self):
        parsed = parse_book(
            {
                "entries": {
                    "1": {
                        "key": ["风"],
                        "keysecondary": [],
                        "selective": True,
                        "uid": 10,
                        "position": 4,
                        "depth": 2,
                        "role": 1,
                        "scanDepth": 3,
                        "content": "帆",
                    },
                    "2": row("@@depth 3\n@@role assistant\n甲"),
                    "3": {"disable": True},
                }
            }
        )
        self.assertEqual(
            [(e.position, e.inject_depth, e.inject_role, e.content) for e in parsed.entries],
            [("depth", 2, "user", "帆"), ("depth", 3, "assistant", "甲")],
        )
        self.assertEqual(parsed.entries[0].depth, 3)
        for invalid in (
            row("@@depth -1\n甲"),
            row("@@role tool\n乙"),
            row(position=5),
            row(use_regex=True),
            row(cooldown=-1),
        ):
            with self.assertRaises(CardError):
                self.scan(invalid)

    def test_keyword_logic_secondary_and_optional_sensitivity(self):
        both = row("甲", keys=["渡船", "票"], all_keys=True)
        similar = row("乙", keys=["渡船票价"], sensitivity=60)
        self.assertEqual(self.scan(both, similar), [])
        self.assertEqual(self.scan(both, similar, text="渡船票钱"), ["甲", "乙"])
        self.assertEqual(self.scan(row("丙", selective=True, secondary_keys=["票"])), [])
        self.assertIn("次级条件不符", self.why.values())
