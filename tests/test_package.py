"""Exercise release packaging with synthetic Git history."""

import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path


class PackageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Qbot Test")
        self.git("config", "user.email", "test@example.invalid")
        scripts = self.root / "scripts"
        scripts.mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / "scripts/package.sh", scripts)
        (scripts / "plugin-files.txt").write_text("LICENSE\nmain.py\nmetadata.yaml\n")
        (self.root / "main.py").write_text("released")
        (self.root / "LICENSE").write_text("test")
        (self.root / "metadata.yaml").write_text('version: "1.0.0"\n')
        (self.root / "notes.txt").write_text("excluded")
        self.git("add", "scripts", "LICENSE", "main.py", "metadata.yaml", "notes.txt")
        self.git("commit", "-qm", "fixture")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def package(self, tag):
        return subprocess.run(
            ["bash", "scripts/package.sh", tag], cwd=self.root, capture_output=True
        )

    def test_build_uses_tagged_files_and_manifest(self):
        self.git("tag", "-a", "v1.0.0", "-m", "release")
        (self.root / "main.py").write_text("newer")
        (self.root / "scripts/plugin-files.txt").write_text("notes.txt\n")
        self.git("commit", "-qam", "later")
        result = self.package("v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v1.0.0/astrbot_plugin_qbot.zip") as z:
            self.assertCountEqual(z.namelist(), ["LICENSE", "main.py", "metadata.yaml"])
            self.assertEqual(z.read("main.py"), b"released")

    def test_reject_invalid_releases(self):
        self.git("tag", "v1.0.0")
        self.git("tag", "-a", "v2.0.0", "-m", "mismatch")
        for tag in ("HEAD", "v1.0.0", "v2.0.0", "v3.0.0"):
            with self.subTest(tag=tag):
                self.assertNotEqual(self.package(tag).returncode, 0)
        self.assertFalse((self.root / "dist").exists())
