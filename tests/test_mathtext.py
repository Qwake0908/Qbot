"""Check the same TeX rules for QQ card selection and Markdown rendering."""

import importlib.util
import unittest
from unittest.mock import patch

from qbot.qq import mathtext
from qbot.qq.policy import needs_card


class MathFallbackTest(unittest.TestCase):
    def test_missing_parser_preserves_short_text_and_length_limit(self):
        with patch.object(mathtext, "_parser", side_effect=ImportError):
            self.assertFalse(needs_card("短公式 $x^2$"))
            self.assertFalse(needs_card("一共 $12.50"))
            self.assertTrue(needs_card("$x$" * 100))

    def test_plain_answer_does_not_load_markdown_or_inspect_question(self):
        with patch.object(mathtext, "_parser", side_effect=AssertionError):
            self.assertFalse(needs_card("等于二。", "求 $1+1$"))


@unittest.skipUnless(importlib.util.find_spec("markdown_it"), "Requires markdown-it-py")
class MathTextTest(unittest.TestCase):
    def setUp(self):
        from markdown_it import MarkdownIt

        self.md = MarkdownIt("commonmark", {"html": False}).use(mathtext.math_plugin)

    def formulas(self, text):
        return [
            (item.type, item.content)
            for token in self.md.parse(text)
            for item in token.children or [token]
            if item.type.startswith("math_")
        ]

    def test_short_answers_trigger_for_all_delimiters(self):
        tex = r"\frac{a_1*b_2}{x} < y \quad \text{cost \$5}"
        for left, right, kind in (
            ("$", "$", "math_inline"),
            (r"\(", r"\)", "math_inline"),
            ("$$", "$$", "math_block"),
            (r"\[", r"\]", "math_block"),
        ):
            with self.subTest(left=left):
                text = f"已知{left}{tex}{right}，求解。"
                self.assertTrue(needs_card(text))
                self.assertEqual(self.formulas(text), [(kind, tex)])

    def test_display_blocks_interrupt_paragraphs_and_preserve_line_breaks(self):
        tex = "\\begin{aligned}\nx &= 1 \\\\\n- y &= 2\n\\end{aligned}"
        for left, right in (("$$", "$$"), (r"\[", r"\]")):
            for prefix in ("", "> "):
                with self.subTest(left=left, prefix=prefix):
                    lines = [left, *tex.splitlines(), right]
                    block = "\n".join(prefix + line for line in lines)
                    text = f"推导\n{block}\n结论"
                    self.assertTrue(needs_card(text))
                    (token,) = [
                        t for t in self.md.parse(text) if t.type == "math_block"
                    ]
                    self.assertEqual(token.content, tex)
                    self.assertEqual(token.markup, left)
                    self.assertEqual(token.map, [1, 7])

    def test_mixed_math_and_markdown(self):
        text = r"**先看 $a_b$** 再看 \(c\)，`$code$`，结果为 $$d$$。"
        self.assertEqual(
            self.formulas(text),
            [("math_inline", "a_b"), ("math_inline", "c"), ("math_block", "d")],
        )
        self.assertEqual(self.formulas(r"$5 至 $10，另有 $x$"), [("math_inline", "x")])
        self.assertEqual(self.formulas(r"$a\\$"), [("math_inline", "a\\\\")])
        self.assertEqual(
            self.formulas(r"\[a\\[2pt]b\]"), [("math_block", r"a\\[2pt]b")]
        )

    def test_code_escapes_currency_and_incomplete_delimiters_remain_text(self):
        for text in (
            r"`$x$` 和 ``\(\alpha\)``",
            "```tex\n$$x$$\n```",
            "~~~tex\n\\[x\\]\n~~~",
            "    $x$",
            r"\$x\$",
            r"\\(x\\)",
            r"\\[x\\]",
            "花了 $8.50 和 $12",
            "US$12-$15",
            "$9到$25",
            r"单价 \$5，合计 \$10",
            "$x",
            "$$x$",
            "$x$$",
            "$$$x$$$",
            "$$  $$",
            r"\(\)",
            r"\[x",
        ):
            with self.subTest(text=text):
                self.assertFalse(needs_card(text))
                self.assertEqual(self.formulas(text), [])
