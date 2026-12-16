import tempfile
import unittest
from pathlib import Path

from persona import load_persona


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
        self.assertEqual(load_persona(self.root), "Brief\n\nGuide")
        self.style.write_text("Calm", encoding="utf-8")
        self.assertEqual(load_persona(self.root), "Calm\n\nGuide")
        self.manifest.unlink()
        self.assertIsNone(load_persona(self.root))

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
        for raw in (b"   ", b"\xff", b"text\x00", b"x" * 65536):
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
