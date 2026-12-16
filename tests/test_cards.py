"""Check private overrides and bundled fallback with independent roots."""

import tempfile
import unittest
from pathlib import Path

from persona import resolve_role, resource_text


class CardTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(tmp)
        self.library = self.data / "library"
        self.bundled = self.data / "plugin"
        self.add_role(self.bundled, "assistant", "Standard")
        self.add_role(self.bundled, "guide", "Public")

    def add_role(self, base, name, text, options=""):
        folder = base / "roles" / name
        (folder / "prompts").mkdir(parents=True)
        (folder / "role.toml").write_text(f'id="{name}"\nmodules=["intro"]\n' + options)
        (folder / "prompts/intro.md").write_text(text)
        return folder

    def load(self, selected=None):
        return resolve_role(self.data, selected, bundled=self.bundled)

    def test_role_then_global_then_system(self):
        self.assertTrue(self.load().qq_reply_policy)
        self.assertFalse(self.load("guide").qq_reply_policy)
        self.add_role(
            self.library,
            "guide",
            "Private",
            '[tools]\nenable=["local"]\n[model]\nmodel="other"',
        )
        config = self.library / "config.toml"
        config.write_text(
            'default_role="guide"\n[model]\nprovider="test"\nmodel="demo"\n[tools]\nenable=[]\ndisable=["blocked"]\n[features]\nqq_reply_policy=true\n'
        )
        role = self.load()
        self.assertEqual(role.prompt, "Private")
        self.assertTrue(role.qq_reply_policy)
        self.assertEqual((role.provider, role.model), ("test", "other"))
        self.assertEqual((role.enable, role.disable), (("local",), ("blocked",)))
        self.assertEqual(self.load("assistant").enable, ())
        self.assertEqual(self.load("assistant").prompt, "Standard")
        config.write_text('[features]\nqq_reply_policy="yes"')
        with self.assertRaises(ValueError):
            self.load("assistant")

    def test_missing_or_broken_local_module_never_mixes_with_public(self):
        local = self.add_role(self.library, "assistant", "Local")
        self.assertEqual(self.load().prompt, "Local")
        (local / "prompts/intro.md").unlink()
        with self.assertRaises(FileNotFoundError):
            self.load()
        for name in ("missing", "../guide", "", "guide/intro"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.load(name)
        local.rename(local.with_name("old"))
        local.symlink_to(self.bundled / "roles/assistant")
        with self.assertRaises(OSError):
            self.load()

    def test_declared_static_files_only(self):
        local = self.add_role(
            self.library, "guide", "Guide", 'resources=["info/art.md"]'
        )
        info = local / "resources/info"
        info.mkdir(parents=True)
        file = info / "art.md"
        file.write_text("Label")
        draft = info / "draft.md"
        draft.write_text("Draft")
        role = self.load("guide")
        self.assertEqual(resource_text(role, "info/art.md"), "Label")
        self.assertNotIn("Label", role.prompt)
        for name in ("info/draft.md", "../role.toml", "info/../info/art.md"):
            with self.assertRaises(ValueError):
                resource_text(role, name)
        file.unlink()
        file.symlink_to(draft)
        with self.assertRaises(OSError):
            resource_text(role, "info/art.md")
        info.rename(info.with_name("other"))
        info.symlink_to(info.with_name("other"))
        with self.assertRaises(OSError):
            resource_text(role, "info/art.md")
