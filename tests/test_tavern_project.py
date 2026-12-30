"""Synthetic archives only. An optional project cannot replace local authority."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from test_tavern import blob
from test_tavern_import import charx

from qbot.roles.persona import resolve_role
from qbot.tavern.cards import CardError, parse_card
from scripts.card_input import read_input
from scripts.import_v3 import import_cards, import_project
from scripts.install_roles import digest


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "data"
        self.data.mkdir()
        self.lib = self.data / "library"
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.file = self.root / "project.zip"
        self.card = ("cards/ferry.json", blob(description="private content"))
        self.settings = ("tavern/settings.toml", '[roles.ferry]\npreset="one"')
        self.preset = ("tavern/presets/one.md", "private prompt")

    def test_project_preview_scope_and_conflict_choices(self):
        self.file.write_bytes(charx([self.card, self.settings, self.preset]))
        import_project(self.data, self.file)
        self.assertFalse(self.lib.exists())
        import_project(self.data, self.file, apply=True)
        self.assertEqual(resolve_role(self.data, "ferry").profile.preset, "one")
        self.assertEqual(resolve_role(self.data, "ferry").enable, ())
        before = digest(self.lib)
        import_project(self.data, self.file, apply=True)
        self.assertEqual(before, digest(self.lib))
        self.file.write_bytes(charx([("cards/ferry.json", blob(description="other"))]))
        import_project(self.data, self.file, apply=True)
        self.assertEqual(before, digest(self.lib))
        self.assertIn("冲突", self.out.getvalue())
        self.assertNotIn("private", self.out.getvalue())
        import_project(self.data, self.file, apply=True, aliases=["ferry=copy"])
        self.assertEqual(resolve_role(self.data, "copy").tavern.description, "other")
        self.assertEqual(resolve_role(self.data, "ferry").tavern.description, "private content")
        import_project(self.data, self.file, apply=True, replace_ids=["ferry"])
        self.assertEqual(resolve_role(self.data, "ferry").tavern.description, "other")
        self.assertEqual(resolve_role(self.data, "ferry").profile.preset, "one")

    def test_failed_archive_or_missing_references_do_not_change_snapshot(self):
        path = self.root / "train.json"
        path.write_bytes(blob())
        import_cards(self.data, [str(path)], apply=True)
        before = digest(self.lib)
        for additional in [
            [self.settings],
            [("access.toml", "fake")],
            [("../escape", "bad")],
            [("tavern/hooks.py", "print(1)")],
            [("cards/assistant.json", blob())],
            [("cards/ferry.v3.json", blob())],
            [("cards/test.txt", b"")],
            [("tavern/settings.toml", "[roles.train]\nexamples=false")],
            [("tavern/settings.toml", '[defaults]\nembedding_provider="private"')],
            [("tavern/settings.toml", '[roles.ferry.book_match]\nmode="hybrid"\nprovider="other"')],
            [("tavern/settings.toml", "[defaults]\nauto_compact=true")],
            [("tavern/settings.toml", '[defaults]\ndocuments=["kb:unrelated"]')],
        ]:
            self.file.write_bytes(charx([self.card, *additional]))
            with self.assertRaises(CardError):
                import_project(self.data, self.file, apply=True)
            self.assertEqual(before, digest(self.lib))

    def test_native_and_nested_personas_ignore_host_tool_settings(self):
        for kind, payload, expected in [
            (
                "AstrBot",
                {
                    "persona_id": "渡口",
                    "system_prompt": "船夫",
                    "begin_dialogs": ["甲", "乙"],
                    "skills": ["PRIVATE"],
                    "tools": ["PRIVATE"],
                },
                "船夫",
            ),
            ("嵌套", {"character": {"name": "渡口", "description": "码头"}}, "码头"),
            ("Agnai", {"name": "渡口", "persona": {"attributes": {"text": ["北方"]}}}, "北方"),
        ]:
            path = self.root / "role.json"
            path.write_text(json.dumps(payload))
            raw, source = read_input(path, "role")
            self.assertIn(kind, source)
            self.assertNotIn(b"PRIVATE", raw)
            card = parse_card(raw)
            self.assertEqual(card.description, expected)
            if kind == "AstrBot":
                self.assertIn("{{char}}: 乙", card.examples)
        path = self.root / "role.txt"
        path.write_text("[Name: 船夫; 工作: 摆渡]")
        raw, fmt = read_input(path, "role")
        self.assertIn("SBF", fmt)
        self.assertEqual(parse_card(raw).name, "船夫")
