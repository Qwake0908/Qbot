"""Exercise the broker's Git boundary in disposable repositories only."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import codex_patch as broker


class CodexPatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "checkout"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.initial = {
            "AGENTS.md": "project rules\n",
            "README.md": "demo\n",
            "permissions.py": "rules\n",
            "qbot/permissions.py": "access rules\n",
            "qbot/__init__.py": "",
            "qbot/qq/card.css": "body {}",
            "qbot/qq/layout.js": "const width = 900;",
            "qbot/commands/__init__.py": "",
            "qbot/commands/codex.py": "admin only\n",
            "qbot/commands/info.py": "help\n",
            "main.py": "".join(f"line {i}\n" for i in range(30)),
            "scripts/run.sh": "original\n",
        }
        for name, value in {
            **self.initial,
            ".gitignore": "ignored.py\ncache/\ndocs/\n",
            ".env": "private",
            "credentials.py": "private",
            "other/project.py": "other",
            "qbot/qq/draft.js": "excluded",
            "qbot/qq/draft.css": "excluded",
        }.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
        (self.repo / "scripts/run.sh").chmod(0o755)
        (self.repo / "link.py").symlink_to(self.root / "outside")
        self.git("add", "-f", ".")
        self.git("commit", "-qm", "fixture")
        self.base, self.files = broker.snapshot(self.repo)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.repo, timeout=10
        )

    def prepare(self, **updates):
        return broker.diff(self.repo, self.base, {**self.files, **updates})[0]

    def test_only_committed_regular_project_files(self):
        (self.repo / "main.py").write_text("staged work")
        self.git("add", "main.py")
        (self.repo / "README.md").write_text("local edit")
        (self.repo / "new.py").write_text("new")
        self.assertEqual(broker.snapshot(self.repo), (self.base, self.initial))
        self.assertEqual(broker.diff(self.repo, self.base, self.files), ("", []))
        self.git("checkout", "-qb", "topic")
        with self.assertRaises(ValueError):
            broker.snapshot(self.repo)

    def test_preview_then_apply_preserves_modes_and_real_index(self):
        script = self.repo / "scripts/run.sh"
        can_execute = os.access(script, os.X_OK)
        files = dict(self.files)
        del files["README.md"]
        files["main.py"] = "中文\n+diff --git a/x b/y\nno final newline"
        files["scripts/run.sh"] = "changed\n"
        files["qbot/qq/card.css"] = "p { margin: 0; }"
        files["qbot/qq/layout.js"] = "const width = 1000;"
        files["tests/test_it.py"] = ""
        result, paths = broker.diff(self.repo, self.base, files)
        self.assertEqual(
            paths,
            [
                "README.md",
                "main.py",
                "qbot/qq/card.css",
                "qbot/qq/layout.js",
                "scripts/run.sh",
                "tests/test_it.py",
            ],
        )
        self.assertIn("diff --git a/main.py b/main.py", result)
        self.assertEqual(self.git("status", "--porcelain"), b"")
        broker.apply(self.repo, self.base, result)
        self.assertEqual(self.git("diff", "--cached"), b"")
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.base)
        self.assertFalse((self.repo / "README.md").exists())
        for name, text in files.items():
            self.assertEqual((self.repo / name).read_text(), text)
        # A noexec mount blocks execution even if Git preserved every mode bit.
        self.assertEqual(script.stat().st_mode & 0o111, 0o111)
        self.assertEqual(os.access(script, os.X_OK), can_execute)
        self.assertEqual((self.repo / "tests/test_it.py").stat().st_mode & 0o111, 0)
        self.assertFalse(os.access(self.repo / "tests/test_it.py", os.X_OK))
        self.assertFalse((self.root / "outside").exists())

    def test_plugin_package_supports_edits_but_protects_entry_points(self):
        name = "qbot/commands/info.py"
        update = self.prepare(**{name: "updated help\n"})
        for protected in ("qbot/permissions.py", "qbot/commands/codex.py"):
            with self.subTest(protected=protected), self.assertRaises(ValueError):
                broker.diff(self.repo, self.base, {
                    key: value for key, value in self.files.items() if key != protected
                })
        broker.apply(self.repo, self.base, update)
        self.assertEqual((self.repo / name).read_text(), "updated help\n")

    def test_worker_paths_and_protected_files(self):
        for name in (
            "../outside.py",
            "/tmp/out.py",
            "tests/../x.py",
            r"tests\bad.py",
            "tests//bad.py",
            "tests/./bad.py",
            "tests/.hidden.py",
            "x.py\n",
            ".git/hooks/post-commit",
            ".github/workflows/ci.yml",
            "keys.pem",
            "link.py",
            "agents.md",
            ".env",
            "secrets.py",
            "tests/AGENTS.md",
            "AGENTS.md",
            "setup.py",
            "credentials.json",
            "permissions.py",
            "scripts/codex_patch.py",
            "scripts/codex_broker.py",
            "scripts/codex_worker.py",
            "codex_commands.py",
            "scripts/setup.sh",
            "sitecustomize.py",
            "other/x.py",
            "tests/conftest.py",
            "tests/__init__.py",
            "qbot/commands/codex.py",
            "qbot/permissions.py",
            "qbot/commands/__init__.py",
            "qbot/__init__.py",
            "qbot/deep/path/info.py",
            "qbot/chat/settings.toml",
            "qbot/qq/card.js",
            "qbot/qq/layout.css",
            "qbot/qq/layout.js.map",
            "qbot/card.css",
            "qbot/chat/layout.js",
            "qbot/chat/tokens.py",
            "qbot/chat/../other.py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.prepare(**{name: "text"})
        del self.files["permissions.py"]
        with self.assertRaises(ValueError):
            broker.diff(self.repo, self.base, self.files)

    def test_reject_binary_secrets_and_excessive_input(self):
        for value in (
            "x\0",
            b"not text",
            "\udcff",
            "界" * 90000,
            "sk-" + "a" * 40,
            "pass" + 'word = "sensitive"',
            "-----BEGIN " + "PRIVATE KEY-----",
        ):
            with self.assertRaises(ValueError):
                self.prepare(**{"new.py": value})
        with self.assertRaises(ValueError):
            self.prepare(**{f"m{i}.py": "x" * 262144 for i in range(13)})
        with self.assertRaises(ValueError):
            self.prepare(**{f"m{i}.py": "" for i in range(513)})
        (self.repo / "main.py").write_text("sk-" + "a" * 40)
        self.git("commit", "-qam", "synthetic fixture")
        with self.assertRaises(ValueError):
            broker.snapshot(self.repo)

    def test_reject_edited_headers_out_of_scope_and_modes(self):
        update = self.prepare(**{"extra.py": "hello\n"})
        for invalid in (
            "",
            "extra header\n" + update,
            update.replace("100644", "100755"),
            update.replace("extra.py", "../outside.py"),
            update.replace("extra.py", ".git/hooks/post-checkout"),
            update.replace("extra.py", "codex_commands.py"),
            update.replace("extra.py", "scripts/codex_broker.py"),
            update.replace("extra.py", "link.py"),
        ):
            with self.subTest(header=invalid[:70]), self.assertRaises(ValueError):
                broker.apply(self.repo, self.base, invalid)
        self.assertFalse((self.root / "outside.py").exists())
        self.assertTrue((self.repo / "link.py").is_symlink())
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_reject_staged_untracked_changed_branch_and_stale_head(self):
        update = self.prepare(**{"main.py": "updated"})
        local = self.repo / "new.py"
        local.write_text("local")
        for staged in (False, True):
            if staged:
                self.git("add", "new.py")
            with self.assertRaises(ValueError):
                broker.apply(self.repo, self.base, update)
        self.assertEqual(local.read_text(), "local")
        self.git("commit", "-qm", "new revision")
        with self.assertRaises(ValueError):
            broker.apply(self.repo, self.base, update)
        with self.assertRaises(ValueError):
            broker.diff(self.repo, self.base, self.files)
        self.assertEqual((self.repo / "main.py").read_text(), self.files["main.py"])

    def test_reject_ignored_targets_links_and_filters(self):
        for name in ("ignored.py", "docs/notes.md"):
            update = self.prepare(**{name: "added"})
            destination = self.repo / name
            destination.parent.mkdir(exist_ok=True)
            destination.write_text("local")
            with self.assertRaises(ValueError):
                broker.apply(self.repo, self.base, update)
            self.assertEqual(destination.read_text(), "local")
        (self.repo / "docs/notes.md").unlink()
        (self.repo / "docs").rmdir()
        (self.repo / "docs").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            broker.apply(self.repo, self.base, update)
        self.assertFalse((self.root / "notes.md").exists())
        update = self.prepare(**{"main.py": "updated"})
        os.link(self.repo / "main.py", self.root / "hardlink")
        with self.assertRaises(ValueError):
            broker.apply(self.repo, self.base, update)
        (self.root / "hardlink").unlink()
        self.git("config", "filter.example.clean", "false")
        with self.assertRaises(ValueError):
            broker.apply(self.repo, self.base, update)

    def test_local_change_outside_hunk_after_check_is_preserved(self):
        update = self.prepare(
            **{"main.py": self.files["main.py"].replace("line 0", "new")}
        )
        path = self.repo / "main.py"
        original = broker._git
        local = self.files["main.py"] + "concurrent local change\n"

        def edit_after_check(*args, **kwargs):
            output = original(*args, **kwargs)
            if "--check" in args and kwargs.get("work_tree"):
                path.write_text(local)
            return output

        with patch.object(broker, "_git", side_effect=edit_after_check):
            with self.assertRaises(ValueError):
                broker.apply(self.repo, self.base, update)
        self.assertEqual(path.read_text(), local)
        self.assertEqual(self.git("diff", "--cached"), b"")
