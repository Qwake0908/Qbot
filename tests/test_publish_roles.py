"""Offline CLI checks for publishing selected roles to a separate Git repository."""

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLISH = '[github]\nroles=["assistant"]\n'
RESOURCE = '[github.resources]\nassistant=["books/one.md"]\n'


def snapshot(folder):
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(folder).parts
    }


class PublishRolesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {
            "HOME": tmp.name,
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.repo = Path(tmp.name) / "Qbot"
        self.source = Path(tmp.name) / "source"
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        for script in (ROOT / "scripts").glob("*.py"):
            shutil.copy(script, scripts)
        shutil.copytree(
            ROOT / "qbot", self.repo / "qbot", ignore=shutil.ignore_patterns("__pycache__")
        )
        self.manifest = scripts / "plugin-files.txt"
        self.base = [
            line
            for line in (ROOT / "scripts/plugin-files.txt").read_text().splitlines()
            if not line.startswith("roles/")
        ]
        self.manifest.write_text("\n".join(self.base) + "\n")
        self.git("init", "-q")
        self.git("config", "user.name", "Qbot Test")
        self.git("config", "user.email", "test@example.invalid")
        self.commit()

        for role in ("assistant", "museum"):
            folder = self.source / "roles" / role
            (folder / "prompts").mkdir(parents=True)
            (folder / "role.toml").write_text(
                f'id="{role}"\nname="Helper"\nmodules=["identity"]\n'
            )
            (folder / "prompts/identity.md").write_text(f"Hello from {role}")
        self.role = self.source / "roles/assistant"
        self.plan = self.source / "publish.toml"
        self.plan.write_text(PUBLISH + RESOURCE)
        self.book = self.role / "resources/books/one.md"
        self.book.parent.mkdir(parents=True)
        self.book.write_text("Public book")
        for name in (
            "config.toml",
            "data/note.md",
            "prompts/draft.md",
            "resources/other.md",
            ".env",
        ):
            path = self.role / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("not-for-export")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def publish(self, *, apply=True, valid=True):
        before, source = snapshot(self.repo), snapshot(self.source)
        head = self.git("rev-parse", "HEAD")
        cmd = [sys.executable, "-B", "scripts/publish_roles.py", str(self.source)]
        if apply:
            cmd.append("--apply")
        result = subprocess.run(cmd, cwd=self.repo, env=self.env, capture_output=True)
        self.assertEqual(result.returncode == 0, valid, result.stderr)
        self.assertNotIn(b"not-for-export", result.stdout + result.stderr)
        self.assertEqual(snapshot(self.source), source)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached"), b"")
        if not apply or not valid:
            self.assertEqual(snapshot(self.repo), before)

    def check_export(self, role, resources=()):
        files = snapshot(self.repo / "roles")
        selected = [f"{role}/role.toml", f"{role}/prompts/identity.md", *resources]
        self.assertCountEqual(files, selected)
        for name in selected:
            original = (self.source / "roles" / name).read_bytes()
            if name.endswith(".toml"):
                self.assertEqual(tomllib.loads(files[name].decode())["id"], role)
            else:
                self.assertEqual(files[name], original)
        self.assertCountEqual(
            self.manifest.read_text().splitlines(),
            self.base + [f"roles/{p}" for p in selected],
        )

    def test_preview_publish_and_replace_selection(self):
        self.publish(apply=False)
        self.publish()
        self.check_export("assistant", ["assistant/resources/books/one.md"])
        self.commit()
        self.plan.write_text('[github]\nroles=["museum"]\n')
        self.publish()
        self.check_export("museum")
        self.assertFalse((self.repo / "roles/assistant").exists())

    def test_reject_invalid_selection_without_partial_changes(self):
        other = self.source / "roles/museum/resources"
        other.mkdir()
        (other / "notes.md").write_text("not-for-export")
        for plan in (
            '[github]\nroles=["assistant", "missing"]\n',
            '[github]\nroles=["../assistant"]\n',
            PUBLISH + '[github.resources]\nmuseum=["notes.md"]\n',
            PUBLISH + '[github.resources]\nassistant=["../data/note.md"]\n',
            PUBLISH + '[github.resources]\nassistant=["../config.toml"]\n',
        ):
            with self.subTest(plan=plan):
                self.plan.write_text(plan)
                self.publish(valid=False)

    def test_external_v3_is_private_even_when_listed(self):
        folder = self.source / "roles/museum"
        (folder / "role.toml").write_text('id="museum"\nformat="chara_card_v3"\n')
        (folder / "card.v3.json").write_text(
            '{"spec":"chara_card_v3","spec_version":"3.0","data":{"name":"not-for-export"}}'
        )
        self.plan.write_text('[github]\nroles=["museum"]\n')
        self.publish(valid=False)

    def test_reject_mismatched_role_id(self):
        (self.role / "role.toml").write_text(
            'id="museum"\nname="Helper"\nmodules=["identity"]'
        )
        self.publish(valid=False)

    def test_reject_links_to_unlisted_files(self):
        for path in (self.role / "prompts/identity.md", self.book):
            original = path.read_bytes()
            for link in (path.symlink_to, path.hardlink_to):
                with self.subTest(path=path.name, link=link.__name__):
                    path.unlink()
                    link(self.role / "data/note.md")
                    self.publish(valid=False)
                    path.unlink()
                    path.write_bytes(original)

    def test_public_list_does_not_export_local_only_settings(self):
        path = self.role / "role.toml"
        path.write_text(
            path.read_text()
            + 'resources=["other.md"]\n# not-for-export\n[model]\nprovider="local"\n[features]\nqq_reply_policy=false\n'
        )
        self.plan.write_text(PUBLISH)
        self.publish()
        raw = (self.repo / "roles/assistant/role.toml").read_text()
        self.assertNotIn("other.md", raw)
        self.assertNotIn("not-for-export", raw)
        self.assertNotIn("provider", raw)
        self.assertFalse(tomllib.loads(raw)["features"]["qq_reply_policy"])
        self.commit()
        draft = self.repo / "roles/assistant/draft.md"
        draft.write_text("preserve")
        self.plan.write_text("[github]\nroles=[]")
        self.publish(valid=False)
        self.assertEqual(draft.read_text(), "preserve")

    def test_catch_credential_and_non_public_metadata(self):
        prompt = self.role / "prompts/identity.md"
        prompt.write_text("password = not-for-export")
        self.publish(valid=False)
        prompt.write_text("Example")
        toml = self.role / "role.toml"
        toml.write_text(toml.read_text() + 'unrecognized="not-for-export"')
        self.publish(valid=False)

    def test_runtime_snapshot_is_separate_and_keeps_local_edits(self):
        dest = self.source.parent / "plugin-data"
        dest.mkdir()
        library = dest / "library"
        (self.source / "config.toml").write_text('default_role="museum"')
        cli = [
            sys.executable,
            "-B",
            "scripts/install_roles.py",
            str(self.source),
            str(dest),
        ]

        def install(*args):
            return subprocess.run(
                [*cli, *args], cwd=self.repo, env=self.env, capture_output=True
            ).returncode

        self.assertEqual(install(), 0)
        self.assertFalse(library.exists())
        self.assertEqual(install("--apply"), 0)
        self.assertFalse((library / "publish.toml").exists())
        self.assertFalse((library / "roles/assistant/data").exists())
        self.assertFalse((library / "roles/assistant/resources").exists())
        self.assertTrue((library / "roles/museum/role.toml").exists())
        prompt = library / "roles/assistant/prompts/identity.md"
        source = self.role / "prompts/identity.md"
        source.write_text("changed")
        self.assertEqual(install("--apply"), 0)
        self.assertEqual(prompt.read_text(), "changed")
        source.write_text("")
        self.assertNotEqual(install("--apply"), 0)
        self.assertEqual(prompt.read_text(), "changed")
        source.write_text("second change")
        prompt.write_text("manual edit")
        self.assertNotEqual(install("--apply"), 0)
        self.assertEqual(prompt.read_text(), "manual edit")

    def test_access_manifest_stays_local_and_invalid_changes_are_rejected(self):
        dest = self.source.parent / "plugin-data"
        dest.mkdir()
        access = self.source / "access.toml"
        policy = '[roles.museum]\nenabled=true\nvisibility="private"\nplatforms=["telegram"]\nusers=["demo:not-for-export"]'
        access.write_text(policy)
        self.publish()
        self.assertFalse((self.repo / "access.toml").exists())
        self.assertNotIn("access.toml", self.manifest.read_text())
        self.assertFalse(
            any(b"not-for-export" in v for v in snapshot(self.repo).values())
        )
        cli = [
            sys.executable,
            "-B",
            "scripts/install_roles.py",
            str(self.source),
            str(dest),
            "--apply",
        ]
        subprocess.run(
            cli, cwd=self.repo, env=self.env, capture_output=True, check=True
        )
        installed = dest / "library/access.toml"
        self.assertEqual(installed.read_text(), policy)
        for bad in (
            policy.replace("private", "public"),
            policy.replace("private", "unknown"),
            policy.replace("true", '"true"'),
            policy.replace("demo:", ""),
            policy.replace("platforms", "platform"),
            policy.replace('["telegram"]', "[]"),
            policy.replace("users", "groups"),
        ):
            access.write_text(bad)
            result = subprocess.run(
                cli, cwd=self.repo, env=self.env, capture_output=True
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(installed.read_text(), policy)
        access.unlink()
        access.symlink_to(self.plan)
        result = subprocess.run(cli, cwd=self.repo, env=self.env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(installed.read_text(), policy)
