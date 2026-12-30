"""Exercise release packaging with synthetic Git history."""

import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


class PluginLayoutTest(unittest.TestCase):
    def test_code_is_in_both_release_manifest_and_development_snapshot(self):
        from scripts import codex_patch

        root = Path(__file__).resolve().parents[1]
        manifest = (root / "scripts/plugin-files.txt").read_text().splitlines()
        modules = {p.relative_to(root).as_posix() for p in (root / "qbot").rglob("*.py")}
        self.assertIn("qbot/__init__.py", modules)
        self.assertCountEqual(
            [name for name in manifest if name.endswith(".py")], {"main.py", *modules}
        )
        self.assertCountEqual(
            [name for name in manifest if name.endswith((".css", ".js"))],
            ["qbot/menus/menu.css", "qbot/qq/card.css", "qbot/qq/layout.js"],
        )
        for name in manifest:
            with self.subTest(path=name):
                self.assertTrue((root / name).is_file())
                self.assertTrue(codex_patch._allowed(name))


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

    def test_standalone_importer_uses_only_tagged_files_and_standard_library(self):
        source = Path(__file__).resolve().parents[1]
        manifest = "scripts/importer-files.txt"
        files = (source / manifest).read_text().splitlines()
        assistant = [
            name for name in (source / "scripts/plugin-files.txt").read_text().splitlines()
            if name.startswith("roles/assistant/")
        ]
        for name in [manifest, *files, *assistant]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / name, path)
        (self.root / "examples/tavern/presets/unlisted.md").write_text("excluded")
        self.tag_with_files(*assistant)
        (self.root / "scripts/card_input.py").write_text("not in selected version")
        (self.root / manifest).write_text("unlisted")
        result = subprocess.run(
            ["bash", "scripts/package.sh", "v1.0.0", "--importer"],
            cwd=self.root, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v1.0.0/qbot-import-v3.zip") as z:
            self.assertCountEqual(
                [path for path in z.namelist() if not path.endswith("/")],
                ["qbot-import-v3/" + name for name in files + assistant],
            )
            z.extractall(self.root / "out")
        importer = self.root / "out/qbot-import-v3"
        data = self.root / "private"
        data.mkdir()
        card = self.root / "ferry.txt"
        card.write_text("一位渡船讲解员。")
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "scripts/import_v3.py", str(data), str(card),
             "--tavern", "examples/tavern", "--apply"],
            cwd=importer, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((data / "library/roles/ferry/card.v3.json").is_file())
        self.assertTrue((data / "library/tavern/books/tide.json").is_file())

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

    def test_packaged_modules_are_exactly_the_listed_blobs(self):
        paths = [
            "_conf_schema.json",
            "qbot/__init__.py",
            "qbot/chat_info.py",
            "qbot/role_cards/__init__.py",
            "qbot/role_cards/tools_v2.py",
        ]
        extras = [
            "qbot/chat_info.py.bak/draft.py",
            "qbot/chat_info/debug.py",
            "qbot/role_cards/other.py",
            "qbot/role_cards_extra/tools_v2.py",
            "qbot_extra/chat_info.py",
        ]
        for name in paths + extras:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("tagged")
        self.tag_with_files(*paths, version="0.14.0")
        (self.root / paths[-1]).write_text("draft")
        result = self.package("v0.14.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v0.14.0/astrbot_plugin_qbot.zip") as z:
            self.assertCountEqual(
                [item.filename for item in z.infolist() if not item.is_dir()],
                [*self.base_manifest.splitlines(), *paths],
            )
            self.assertEqual(z.read(paths[-1]), b"tagged")

    def test_qq_renderer_uses_tagged_code_and_assets(self):
        files = {
            "qbot/qq/card.css": "p { color: black; }",
            "qbot/qq/layout.js": "const width = 1000;",
            "qbot/qq/markup.py": "markup = True",
            "qbot/qq/mathtext.py": "formula = 'π'",
        }
        folder = self.root / "qbot/qq"
        folder.mkdir(parents=True)
        for name, content in files.items():
            (self.root / name).write_text(content)
        (folder / "draft.js").write_text("excluded")
        self.tag_with_files(*files)
        (folder / "layout.js").write_text("draft")
        result = self.package("v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.root / "dist/v1.0.0/astrbot_plugin_qbot.zip") as z:
            self.assertNotIn("qbot/qq/draft.js", z.namelist())
            for name, content in files.items():
                self.assertEqual(z.read(name), content.encode())

    def test_font_bundle_checks_tag_and_excludes_unlisted_files(self):
        import hashlib
        import os
        from unittest.mock import patch

        fonts = self.root / "fonts"
        fonts.mkdir()
        manifest = self.root / "scripts/qq-fonts.sha256"
        names = ["fs.ttf", "fz.ttf", "kai.ttf"]
        for name in [*names, "extra.ttf"]:
            (fonts / name).write_bytes(name.encode())
        manifest.write_text("".join(
            f"{hashlib.sha256(name.encode()).hexdigest()}  {name}\n" for name in names
        ))
        self.git("add", "scripts/qq-fonts.sha256")
        self.git("commit", "-qm", "font manifest")
        self.git("tag", "-a", "v1.0.0", "-m", "release")
        manifest.write_text("uncommitted")
        with patch.dict(os.environ, QBOT_FONT_DIR=str(fonts)):
            result = self.package("v1.0.0")
            self.assertEqual(result.returncode, 0, result.stderr)
            bundle = self.root / "dist/v1.0.0/with-fonts/astrbot_plugin_qbot.zip"
            with zipfile.ZipFile(bundle) as archive:
                self.assertCountEqual(archive.namelist(), [
                    *self.base_manifest.splitlines(), *("qbot/qq/fonts/" + n for n in names)
                ])
            (fonts / "fs.ttf").write_bytes(b"changed")
            self.assertNotEqual(self.package("v1.0.0").returncode, 0)
            with zipfile.ZipFile(bundle) as archive:
                self.assertEqual(archive.read("qbot/qq/fonts/fs.ttf"), b"fs.ttf")

    def test_root_modules_only_allowed_for_legacy_rollbacks(self):
        (self.root / "permissions.py").write_text("legacy")
        for version in ("0.12.0", "0.13.0", "0.14.0", "1.0.0"):
            with self.subTest(version=version):
                self.tag_with_files("permissions.py", version=version)
                result = self.package(f"v{version}")
                archive = self.root / "dist" / f"v{version}" / "astrbot_plugin_qbot.zip"
                if version in ("0.12.0", "0.13.0"):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with zipfile.ZipFile(archive) as z:
                        self.assertEqual(z.read("permissions.py"), b"legacy")
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(archive.exists())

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

    def test_reject_module_directory_or_link(self):
        module = self.root / "qbot/chat.py"
        module.mkdir(parents=True)
        (module / "unlisted.py").write_text("excluded")
        link = self.root / "qbot/linked.py"
        link.symlink_to("../main.py")
        for index, path in enumerate((module, link)):
            with self.subTest(path=path.name):
                version = f"0.14.{index}"
                self.tag_with_files(path.relative_to(self.root).as_posix(), version=version)
                self.assertNotEqual(self.package(f"v{version}").returncode, 0)
                self.assertFalse((self.root / "dist").exists())

    def test_reject_invalid_manifest_paths(self):
        invalid_paths = (
            "README.md",
            "scripts/setup.py",
            "tests/test_main.py",
            "qbot/../main.py",
            "qbot/.hidden.py",
            "qbot/module.pyc",
            "qbot/qq/card.js",
            "qbot/qq/layout.css",
            "qbot/qq/layout.js.map",
            "qbot/card.css",
            "qbot/chat/layout.js",
            "qbot/readme.md",
            "qbot/__main__.py",
            "qbot/ChatInfo.py",
            "qbot/1tools.py",
            "qbot/role-cards/card.py",
            "qbot/role_cards/",
            "qbot/role_cards/sub/cards.py",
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
