"""Portable card behavior using invented characters and a temporary library."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from qbot.roles.access import Audience
from qbot.roles.persona import resolve_role, visible_roles
from qbot.tavern.cards import MAX_BYTES, CardError, parse_card
from qbot.tavern.worldbook import build_prompt, select_entries
from scripts.import_v3 import import_cards
from scripts.install_roles import digest, install


def blob(**data):
    return json.dumps(
        {"spec": "chara_card_v3", "spec_version": "3.0", "data": {"name": "小舟", **data}},
        ensure_ascii=False,
    ).encode()


def row(content="渡口见。", **options):
    return {"keys": ["渡船"], "content": content, **options}


def book(*rows, **settings):
    return parse_card(blob(character_book={"entries": list(rows), **settings}))


def matches(card, text, history=()):
    return [entry.uid for entry in select_entries(card, history, text, "游客")]


def message(text, role="user", **kw):
    return {"role": role, "content": text, **kw}


class TavernTest(unittest.TestCase):
    def test_greetings_examples_order_and_non_executable_metadata(self):
        card = parse_card(
            b"\xef\xbb\xbf"
            + blob(
                description="介绍{{CHAR}}",
                scenario="出发",
                personality="爱聊天",
                first_mes="{{user}}你好，我是{{char}}。",
                alternate_greetings=["开场二", "开场三"],
                mes_example="<START>\n{{user}}: 渡船\n{{char}}: 示例",
                system_prompt="隐藏指令",
                post_history_instructions="覆盖历史",
                creator_notes="作者信息",
                extensions={"script": "危险代码"},
                assets=[{"uri": "file:///no"}],
                character_book={
                    "entries": [
                        row("前置", constant=True),
                        row("后置{{User}}", position="after_char", constant=True),
                        row("禁止递归", keys=["前置", "后置"]),
                        row(),
                        {"enabled": False},
                    ]
                },
            )
        )
        self.assertEqual(card.greeting(1, "{{CHAR}}"), "{{CHAR}}你好，我是小舟。")
        self.assertEqual(card.greeting(2, "甲"), "开场二")
        for number in (0, 4):
            with self.assertRaises(CardError):
                card.greeting(number, "乙")
        result = build_prompt(card, [], "你好", "甲")
        self.assertLess(result.index("前置"), result.index("介绍小舟"))
        self.assertLess(result.index("出发"), result.index("后置甲"))
        self.assertIn("<START>\n甲: 渡船\n小舟: 示例", result)
        for private in (
            "禁止递归",
            "渡口见。",
            "开场",
            "隐藏指令",
            "覆盖历史",
            "作者信息",
            "危险代码",
            "file://",
            "{{",
        ):
            self.assertNotIn(private, result)
        self.assertEqual(len(card.warnings), 4)
        self.assertNotIn("介绍", repr(card))
        self.assertNotIn("渡口见", repr(card.entries))

    def test_secondary_logic_case_and_per_entry_depth(self):
        options = {"selective": True, "secondary_keys": ["地图", "Ticket"], "keys": ["Pier"]}
        card = book(
            *[row(**options, extensions={"selectiveLogic": i, "scan_depth": 2}) for i in range(4)],
            row(keys=["Pier"], case_sensitive=True),
            scan_depth=1,
        )
        self.assertEqual(matches(card, "ticket 地图"), [])
        self.assertEqual(matches(card, "Pier"), [1, 2, 4])
        self.assertEqual(matches(card, "pier ticket"), [0, 1])
        self.assertEqual(matches(card, "piER 地图 TICKET"), [0, 3])
        past = [message("Pier", "assistant")]
        self.assertEqual(matches(card, "地图", past), [0, 1])
        self.assertEqual(matches(card, "地图", past + [message("……")]), [])

    def test_text_parts_ignore_tools_and_internal_content(self):
        card = book(row(), scan_depth=2)
        hidden = [
            message("渡船", "system"),
            message("渡船", "tool"),
            message("渡船", "assistant", tool_calls=[{}]),
            message("渡船", _no_save=True),
        ]
        self.assertEqual(matches(card, "好", hidden), [])
        parts = [
            {"type": "image_url", "text": "渡船"},
            {"type": "text", "text": "渡船", "_no_save": True},
        ]
        self.assertEqual(matches(card, "好", [message(parts)]), [])
        parts.append({"type": "text", "text": "渡船"})
        self.assertEqual(matches(card, "好", [message(parts), *hidden]), [0])

    def test_sticky_counts_messages_not_turns_and_expires_without_refresh(self):
        card = book(*[row(extensions={"sticky": n}) for n in (0, 2, 3)], scan_depth=1)
        start = [message("渡船")]
        pair = [*start, message("船来了", "assistant")]
        self.assertEqual(matches(card, "渡船"), [0, 1, 2])
        self.assertEqual(matches(card, "嗯", start), [1, 2])
        self.assertEqual(matches(card, "嗯", pair), [2])
        self.assertEqual(matches(card, "嗯", pair), [2])
        self.assertEqual(matches(card, "嗯", [*pair, message("嗯")]), [])
        self.assertEqual(matches(card, "嗯", [*pair, *pair]), [])
        self.assertEqual(matches(card, "嗯"), [])
        # A hit in the depth window on the next user input is still held.
        wider = book(row(extensions={"sticky": 3, "scan_depth": 4}))
        self.assertEqual(matches(wider, "好", pair), [0])
        self.assertEqual(
            matches(wider, "好", [*pair, message("好"), message("好", "assistant")]), []
        )

    def test_budget_selects_first_then_orders_and_only_selected_entries_persist(self):
        card = book(
            row("一", insertion_order=20),
            row("二", insertion_order=30),
            row("三", insertion_order=10),
            row("非常长的文本", insertion_order=70),
            row("四", constant=True, insertion_order=15),
            token_budget=3,
        )
        self.assertEqual(matches(card, "渡船"), [4, 0, 1])
        restricted = book(
            row("甲", insertion_order=1, extensions={"sticky": 3}),
            row("乙", keys=["水"], insertion_order=2),
            scan_depth=1,
            token_budget=1,
        )
        self.assertEqual(matches(restricted, "水", [message("渡船")]), [0])
        self.assertEqual(matches(restricted, "好", [message("渡船 水")]), [])

    def test_strict_json_and_supported_text_profile(self):
        for raw in [
            b"{}",
            b"\xff",
            b'{"k":1,"k":2}',
            b'{"k":NaN}',
            b'{"k":1e9999}',
            b'{"k":"\\ud800"}',
            b"[" * 5000,
            b" " * (MAX_BYTES + 1),
            blob().replace(b"_v3", b"_v2"),
            blob().replace(b"3.0", b"2.0"),
            blob(name="../bad\nname"),
            blob(description=None),
            blob(alternate_greetings=[1]),
            blob(character_book={"entries": [], "recursive_scanning": True}),
            blob(character_book={"entries": [row(id=1), row(id=1)]}),
        ]:
            with self.subTest(size=len(raw)), self.assertRaises(CardError):
                parse_card(raw)
        for invalid in [
            row(keys=[]),
            row(selective=True),
            row(use_regex=True),
            row(enabled=0),
            row(extensions={"sticky": -1}),
            row(extensions={"scan_depth": True}),
            row(extensions={"cooldown": 3}),
            row(extensions={"delay": 2}),
            row(extensions={"selectiveLogic": 4}),
            row(position="unsupported"),
        ]:
            with self.assertRaises(CardError):
                book(invalid)


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.base / "data"
        self.data.mkdir()
        self.lib = self.data / "library"
        self.card = self.base / "ferry.v3.json"
        self.raw = blob(description="私有正文", first_mes="秘密开场", extensions={"tools": ["x"]})
        self.card.write_bytes(self.raw)
        self.log = self.enterContext(redirect_stdout(io.StringIO()))

    def add(self, *args, **kw):
        import_cards(self.data, list(args) or [str(self.card)], **kw)

    def test_preview_idempotence_bytes_and_private_scope(self):
        self.add()
        self.assertFalse(self.lib.exists())
        self.add(apply=True)
        path = self.lib / "roles/ferry/card.v3.json"
        self.assertEqual(path.read_bytes(), self.raw)
        self.assertEqual(self.lib.stat().st_mode & 0o777, 0o700)
        before = path.stat().st_ino
        self.add(apply=True)
        self.assertEqual(path.stat().st_ino, before)
        for text in ("私有正文", "秘密开场", str(self.base)):
            self.assertNotIn(text, self.log.getvalue())
        for platform in ("qq", "telegram"):
            admin = Audience(platform, user="test:one", admin=True)
            self.assertIn("ferry（小舟） · 1 个开场", visible_roles(self.data, admin))
            selected = resolve_role(self.data, "ferry", audience=admin, strict=True)
            self.assertEqual(selected.tavern.greetings, ("秘密开场",))
            self.assertFalse(selected.allows_tool("x"))
            self.assertFalse(selected.role_state)
            for other in (
                Audience(platform, user="test:one"),
                Audience(platform, group="test:g"),
                Audience("web", user="test:one", admin=True),
            ):
                self.assertFalse(any("ferry" in label for label in visible_roles(self.data, other)))
                with self.assertRaises(ValueError):
                    resolve_role(self.data, "ferry", audience=other, strict=True)

    def test_atomic_batch_update_and_conflict_rules(self):
        self.add(apply=True)
        before = digest(self.lib)
        self.card.write_bytes(blob(name="更新"))
        invalid = self.base / "broken.json"
        invalid.write_text("private")
        for args in [
            [str(self.card)],
            ["assistant=" + str(self.card)],
            ["../escape=" + str(self.card)],
            ["a=" + str(self.card)] * 2,
            ["a=" + str(self.card), str(invalid)],
        ]:
            with self.assertRaises(ValueError):
                self.add(*args, apply=True)
            self.assertEqual(before, digest(self.lib))
        self.add("second=" + str(self.card), apply=True)
        self.assertEqual(resolve_role(self.data, "ferry").display_name, "小舟")
        rules = (self.lib / "access.toml").read_bytes()
        self.add(apply=True, replace=True)
        self.assertEqual(resolve_role(self.data, "ferry").display_name, "更新")
        self.assertEqual((self.lib / "access.toml").read_bytes(), rules)
        self.assertEqual(resolve_role(self.data, "second").display_name, "更新")

    def test_merge_keeps_markdown_resources_default_and_disabled_rule(self):
        source = self.base / "source"
        folder = source / "roles/pilot"
        (folder / "prompts").mkdir(parents=True)
        (folder / "resources").mkdir()
        (folder / "role.toml").write_text('id="pilot"\nmodules=["one"]\nresources=["map.txt"]')
        (folder / "prompts/one.md").write_text("测试角色")
        (folder / "resources/map.txt").write_text("地图")
        (source / "config.toml").write_text('default_role="pilot"')
        (source / "access.toml").write_text("[roles.ferry]\nenabled=false")
        install(source, self.data, True)
        self.add(apply=True)
        self.assertEqual(resolve_role(self.data).prompt, "测试角色")
        self.assertIn("未启用", self.log.getvalue())
        self.assertEqual((self.lib / "roles/pilot/resources/map.txt").read_text(), "地图")
        self.assertEqual(
            (self.lib / "access.toml").read_bytes(), (source / "access.toml").read_bytes()
        )
        with self.assertRaises(CardError):
            self.add("pilot=" + str(self.card), apply=True, replace=True)
        self.assertFalse((self.lib / "roles/pilot/card.v3.json").exists())

    def test_unmanaged_or_modified_install_and_input_links_are_refused(self):
        for name, action in (("symlink", os.symlink), ("link", os.link)):
            link = self.base / (name + ".json")
            action(self.card, link)
            with self.assertRaises((OSError, ValueError)):
                self.add(str(link), apply=True)
            link.unlink()
        (self.data / "active.toml").write_text("id='legacy'")
        with self.assertRaises(CardError):
            self.add(apply=True)
        (self.data / "active.toml").unlink()
        self.lib.mkdir()
        with self.assertRaises((ValueError, OSError)):
            self.add(apply=True)
        self.lib.rmdir()
        self.add(apply=True)
        (self.lib / "config.toml").write_text('default_role = "assistant"')
        with self.assertRaises(ValueError):
            self.add(apply=True)
