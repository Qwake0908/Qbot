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
        self.manifest = scripts / "plugin-files.txt"
        self.base_manifest = "LICENSE\nmain.py\nmetadata.yaml\n"
        self.manifest.write_text(self.base_manifest)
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
        self.manifest.write_text("notes.txt\n")
        self.git("commit", "-qam", "later")
        result = self.package("v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v1.0.0/astrbot_plugin_qbot.zip") as z:
            self.assertCountEqual(z.namelist(), ["LICENSE", "main.py", "metadata.yaml"])
            self.assertEqual(z.read("main.py"), b"released")

    def tag_with_files(self, *paths, version="1.0.0"):
        self.manifest.write_text(self.base_manifest + "\n".join(paths) + "\n")
        (self.root / "metadata.yaml").write_text(f'version: "{version}"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "package fixture")
        self.git("tag", "-a", f"v{version}", "-m", "release")

    def test_public_roles_include_only_listed_tagged_files(self):
        paths = [
            "roles/museum-1/role.toml",
            "roles/museum-1/prompts/guide_2.md",
            "roles/museum-1/resources/Intro.md",
            "roles/museum-1/resources/_Art/2025/Room-A.txt",
            "roles/guide/role.toml",
        ]
        for name in [*paths, "roles/museum-1/resources/other.txt"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("published")
        self.tag_with_files(*paths)
        (self.root / paths[1]).write_text("draft")
        result = self.package("v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v1.0.0/astrbot_plugin_qbot.zip") as z:
            self.assertCountEqual(
                [item.filename for item in z.infolist() if not item.is_dir()],
                ["LICENSE", "main.py", "metadata.yaml", *paths],
            )
            self.assertEqual(z.read(paths[1]), b"published")

    def test_reject_duplicate_entries(self):
        self.tag_with_files("main.py")
        self.assertNotEqual(self.package("v1.0.0").returncode, 0)
        self.assertFalse((self.root / "dist").exists())

    def test_reject_role_symlinks(self):
        path = "roles/museum/prompts/guide.md"
        (self.root / path).parent.mkdir(parents=True)
        (self.root / path).symlink_to("../../../notes.txt")
        self.tag_with_files(path)
        self.assertNotEqual(self.package("v1.0.0").returncode, 0)
        self.assertFalse((self.root / "dist").exists())

    def test_reject_directories_named_like_resources(self):
        path = "roles/museum/resources/guide.md"
        (self.root / path).mkdir(parents=True)
        (self.root / path / "unlisted.txt").write_text("excluded")
        self.tag_with_files(path)
        self.assertNotEqual(self.package("v1.0.0").returncode, 0)
        self.assertFalse((self.root / "dist").exists())

    def test_reject_invalid_role_paths(self):
        invalid_paths = (
            "roles/Museum/role.toml",
            "roles/museum/prompts/1guide.md",
            "roles/museum/prompts/guide.txt",
            "roles/museum/resources/../prompts/guide.md",
            "roles/museum/resources/.hidden/guide.md",
            "roles/museum/resources/-private.txt",
            "roles/museum/resources/guide.py",
            "roles/museum/resources/" + "a" * 65 + ".md",
            "roles/museum/extra.toml",
            "roles/museum/resources/guide\x00.md",
        )
        for index, name in enumerate(invalid_paths):
            with self.subTest(name=name):
                version = f"1.0.{index}"
                self.tag_with_files(name, version=version)
                result = self.package(f"v{version}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("不支持的插件文件名".encode(), result.stderr)
                self.assertFalse((self.root / "dist").exists())

    def test_reject_invalid_releases(self):
        self.git("tag", "v1.0.0")
        self.git("tag", "-a", "v2.0.0", "-m", "mismatch")
        for tag in ("HEAD", "v1.0.0", "v2.0.0", "v3.0.0"):
            with self.subTest(tag=tag):
                self.assertNotEqual(self.package(tag).returncode, 0)
        self.assertFalse((self.root / "dist").exists())
