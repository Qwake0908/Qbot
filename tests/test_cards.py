"""Check private overrides and bundled fallback with independent roots."""

import tempfile
import unittest
from pathlib import Path

from qbot.roles.persona import resolve_role, resource_text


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

    def test_role_state_inherits_per_field_and_requires_boolean(self):
        self.assertFalse(self.load().role_state)
        local = self.add_role(
            self.library, "guide", "Guide", "[features]\nrole_state=false"
        )
        config = self.library / "config.toml"
        config.write_text("[features]\nrole_state=true\nqq_reply_policy=true")
        self.assertTrue(self.load().role_state)
        self.assertFalse(self.load("guide").role_state)
        self.assertTrue(self.load("guide").qq_reply_policy)
        config.write_text("[features]\nrole_state=1")
        with self.assertRaises(ValueError):
            self.load()
        config.unlink()
        card = local / "role.toml"
        card.write_text('id="guide"\nmodules=["intro"]\n[features]\nrole_state=true')
        self.assertTrue(self.load("guide").role_state)
        card.write_text('id="guide"\nmodules=["intro"]\n[features]\nrole_state="true"')
        with self.assertRaises(ValueError):
            self.load("guide")

    def test_tool_disable_takes_priority_over_enable(self):
        self.assertTrue(self.load().allows_tool("lookup"))
        self.add_role(
            self.library,
            "guide",
            "Guide",
            '[tools]\nenable=["lookup","blocked"]\ndisable=["blocked"]',
        )
        role = self.load("guide")
        self.assertTrue(role.allows_tool("lookup"))
        self.assertFalse(role.allows_tool("blocked"))
        self.assertFalse(role.allows_tool("other"))
        (self.library / "config.toml").write_text("[tools]\nenable=[]")
        self.assertFalse(self.load().allows_tool("lookup"))

    def test_card_and_individual_resources_have_independent_byte_limits(self):
        folder = self.add_role(self.library, "guide", "介绍")
        (folder / "role.toml").write_text(
            'id="guide"\nmodules=["intro","notes"]\nresources=["map.txt"]'
        )
        notes = folder / "prompts/notes.md"
        notes.write_bytes(b"x" * (1024 * 1024 - len("介绍".encode())))
        (folder / "resources").mkdir()
        resource = folder / "resources/map.txt"
        resource.write_text("📚" * (1024 * 1024 // 4))
        role = self.load("guide")
        self.assertEqual(role.prompt, "介绍\n\n" + notes.read_text())
        self.assertEqual(resource_text(role, "map.txt"), resource.read_text())
        with resource.open("ab") as stream:
            stream.write(b"x")
        with self.assertRaises(ValueError):
            resource_text(role, "map.txt")
        with notes.open("ab") as stream:
            stream.write(b"x")
        with self.assertRaises(ValueError):
            self.load("guide")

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
