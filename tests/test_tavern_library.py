"""Only referenced private assets cross the atomic install boundary."""

import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from test_tavern import blob

from qbot.roles.access import Audience
from qbot.roles.persona import resolve_role
from qbot.tavern.library import Profile
from scripts.import_v3 import import_cards
from scripts.install_roles import digest, install

SAMPLE = Path(__file__).resolve().parents[1] / "examples/tavern"


class LibraryTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.source = base / "assets"
        shutil.copytree(SAMPLE, self.source)
        self.settings = self.source / "settings.toml"
        self.data = base / "data"
        self.data.mkdir()
        self.lib = self.data / "library"
        self.card = base / "ferry.json"
        self.card.write_bytes(blob())
        self.inputs = [str(self.card), "train=" + str(self.card)]

    def test_global_and_per_role_profiles_and_incremental_import_preserve_grants(self):
        (self.source / "documents/secret.md").write_text("private")
        import_cards(self.data, self.inputs, tavern=self.source)
        self.assertFalse(self.lib.exists())
        import_cards(self.data, self.inputs, tavern=self.source, apply=True)
        first = resolve_role(self.data, "ferry").profile
        second = resolve_role(self.data, "train").profile
        self.assertEqual(first.preset, "story")
        self.assertEqual(second.preset, "chat")
        self.assertEqual(first.memory, "review")
        self.assertTrue(first.auto_compact)
        self.assertEqual(len(first.books), 1)
        self.assertTrue(dict(first.books)["tide"].recursive)
        self.assertEqual(first.documents[0][0], "port/tickets.md")
        self.assertEqual(second.documents, ())
        self.assertEqual(first.styles, second.styles)
        self.assertNotIn("盖蓝色印章", self.log.getvalue())
        self.assertFalse((self.lib / "tavern/documents/secret.md").exists())
        import_cards(self.data, ["extra=" + str(self.card)], apply=True)
        self.assertEqual(resolve_role(self.data, "ferry").profile, first)
        self.assertEqual(resolve_role(self.data, "extra").profile, second)
        other = self.data.parent / "other"
        other.mkdir()
        install(self.lib, other, True)
        self.assertEqual(digest(self.lib), digest(other / "library"))

    def test_replacement_only_with_opt_in_and_no_missing_dependencies(self):
        import_cards(self.data, self.inputs, apply=True)
        self.assertEqual(resolve_role(self.data, "ferry").profile, Profile())
        before = digest(self.lib)
        original = self.settings.read_text()
        for old, new in [
            ("grp:port", "../outside.md"),
            ("grp:port", "grp:unknown"),
            ("writing/short", "writing/senses"),
            ("roles.ferry", "roles.missing"),
            ('"tide"', '"card"'),
            ("memory =", "unknown ="),
            ("8192", "true"),
            ('"chat", "story"', '"story"'),
            ("port/tickets.md", "port/missing.md"),
        ]:
            self.settings.write_text(original.replace(old, new))
            with self.subTest(change=new), self.assertRaises((ValueError, OSError)):
                import_cards(self.data, [], tavern=self.source, apply=True)
            self.assertEqual(digest(self.lib), before)
        self.settings.write_text(original.replace("grp:port", "kb:渡口/票务.md"))
        import_cards(self.data, [], tavern=self.source, apply=True)
        self.assertEqual(resolve_role(self.data, "ferry").profile.native, ("kb:渡口/票务.md",))

    def test_symlink_on_any_asset_component_and_missing_private_permission(self):
        original = self.source / "books"
        target = self.source / "other"
        original.rename(target)
        original.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            import_cards(self.data, self.inputs, tavern=self.source, apply=True)
        original.unlink()
        target.rename(original)
        import_cards(self.data, self.inputs, tavern=self.source, apply=True)
        (self.lib / "tavern/books/tide.json").unlink()
        with self.assertRaises(ValueError):
            resolve_role(self.data, "ferry", audience=Audience("qq", user="unit:u"), strict=True)
        with self.assertRaises(FileNotFoundError):
            resolve_role(self.data, "ferry")
        self.assertEqual(resolve_role(self.data, "train").profile.preset, "chat")
