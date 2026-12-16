import tempfile
import unittest
from pathlib import Path

from qbot.roles.persona import Persona, load_persona


class ProfileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "active.toml"
        self.role = self.root / "museum"
        self.role.mkdir()
        self.identity = self.role / "identity.md"
        self.identity.write_text("  Guide  ", encoding="utf-8-sig")
        self.style = self.role / "style.md"
        self.style.write_text("Brief", encoding="utf-8")
        self.manifest.write_text(
            'id = "museum"\nmodules = ["style", "identity"]', encoding="utf-8"
        )

    def test_selection_order_and_reload(self):
        (self.role / "draft.md").write_text("unused", encoding="utf-8")
        self.assertEqual(load_persona(self.root).prompt, "Brief\n\nGuide")
        self.style.write_text("Calm", encoding="utf-8")
        self.assertEqual(load_persona(self.root).prompt, "Calm\n\nGuide")
        self.manifest.unlink()
        self.assertIsNone(load_persona(self.root))

    def test_per_role_defaults_and_overrides(self):
        settings = self.role / "settings.toml"
        self.assertIs(load_persona(self.root).role_state, False)
        self.assertIs(load_persona(self.root).qq_reply_policy, False)
        settings.write_text("qq_reply_policy = true")
        self.assertIs(load_persona(self.root).qq_reply_policy, True)

        assistant = self.root / "assistant"
        assistant.mkdir()
        (assistant / "identity.md").write_text("Demo helper")
        self.manifest.write_text('id = "assistant"\nmodules = ["identity"]')
        self.assertIs(load_persona(self.root).qq_reply_policy, True)
        settings = assistant / "settings.toml"
        settings.write_text("qq_reply_policy = false")
        self.assertIs(load_persona(self.root).qq_reply_policy, False)
        settings.write_text("# defaults")
        self.assertIs(load_persona(self.root).qq_reply_policy, True)

    def test_bad_settings_keep_prompt_but_disable_policy(self):
        settings = self.role / "settings.toml"
        for raw in (
            b'qq_reply_policy = "true"',
            b"qq_reply_policy = 1",
            b"unknown = true",
            b"bad TOML",
            b"\xff",
            b" " * 4097,
        ):
            with self.subTest(raw=raw[:30]):
                settings.write_bytes(raw)
                self.assertEqual(
                    load_persona(self.root), Persona("Brief\n\nGuide", None)
                )

        target = self.root / "other.toml"
        target.write_text("qq_reply_policy = true")
        for link in (settings.symlink_to, settings.hardlink_to):
            settings.unlink()
            link(target)
            self.assertIsNone(load_persona(self.root).qq_reply_policy)

    def test_invalid_manifest(self):
        for bad in (
            'id = "../escape"\nmodules = ["style"]',
            'id = "museum"\nmodules = ["../style"]',
            'id = "museum"\nmodules = ["style", "style"]',
            'id = "museum"\nmodules = []',
            'id = "museum"\nmodules = ["style", 1]',
            'id = "museum"\nmodules = ["style"]\nextra = true',
            "bad TOML",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.manifest.write_text(bad, encoding="utf-8")
                load_persona(self.root)

    def test_require_all_modules_and_cap_total_bytes(self):
        self.identity.unlink()
        with self.assertRaises(FileNotFoundError):
            load_persona(self.root)
        payload = b"x" * (1024 * 1024 - self.style.stat().st_size)
        self.identity.write_bytes(payload)
        self.assertEqual(load_persona(self.root).prompt, "Brief\n\n" + payload.decode())
        for raw in (b"   ", b"\xff", b"text\x00", payload + b"x"):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.identity.write_bytes(raw)
                load_persona(self.root)

    def test_reject_symlinks(self):
        for path in (self.manifest, self.role, self.identity):
            with self.subTest(path=path.name):
                real = path.rename(path.with_suffix(".real"))
                path.symlink_to(real)
                with self.assertRaises(OSError):
                    load_persona(self.root)
                path.unlink()
                real.rename(path)

    def test_reject_hard_link(self):
        (self.root / "alias").hardlink_to(self.style)
        with self.assertRaises(ValueError):
            load_persona(self.root)
