"""Preview or export an explicitly selected set of cards. Never stage or push."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO))

from qbot.roles.persona import (  # noqa: E402
    _RESOURCE,
    _directory,
    _names,
    _read,
    _valid_name,
    read_card,
    read_resource,
)

MANIFEST = REPO / "scripts/plugin-files.txt"
SECRET = re.compile(
    rb"(?i)-----BEGIN .{0,24}PRIVATE KEY|github_pat_[0-9a-z_]{16,}|gh[pousr]_[0-9a-z]{25,}|sk-[0-9a-z_-]{22,}|(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*\S{6,}|bearer\s+[a-z0-9_.-]{12,}"
)


def public_manifest(card, resources):
    # Regenerate the metadata. Deployment routes, comments and private asset
    # names must not leak through a byte-for-byte copy of the source TOML.
    fields = {key: card[key] for key in ("id", "name", "modules") if key in card}
    if resources:
        fields["resources"] = resources

    def lines(table):
        return [
            f"{key} = {json.dumps(value, ensure_ascii=False)}"
            for key, value in table.items()
        ]

    out = lines(fields)
    for section in ("features", "tools"):
        if card.get(section):
            out.extend(("", f"[{section}]", *lines(card[section])))
    data = ("\n".join(out) + "\n").encode()
    if len(data) > 16384:
        raise ValueError("Public manifest too large")
    return data


def collect(source: Path) -> dict[str, bytes]:
    result = {}
    with _directory(source) as base:
        plan = tomllib.loads(_read(base, "publish.toml", 65536).decode("utf-8-sig"))
        github = plan.get("github")
        if (
            set(plan) != {"github"}
            or not isinstance(github, dict)
            or github.keys() - {"roles", "resources"}
        ):
            raise ValueError
        roles = _names(github.get("roles"), _valid_name)
        assets = github.get("resources", {})
        if not isinstance(assets, dict) or assets.keys() - set(roles):
            raise ValueError
        for role in roles:
            paths = _names(assets.get(role, []), _RESOURCE.fullmatch)
            with (
                _directory("roles", base) as parent,
                _directory(role, parent) as folder,
            ):
                card, prompts = read_card(folder, role)
                if "format" in card:
                    raise ValueError("External V3 cards cannot be bundled")
                prefix = f"roles/{role}/"
                result[prefix + "role.toml"] = public_manifest(card, paths)
                for name, data in prompts.items():
                    result[prefix + name] = data
                for path in paths:
                    result[prefix + "resources/" + path] = read_resource(folder, path)
    if any(SECRET.search(data) for data in result.values()):
        raise ValueError
    return result


def check_destination(previous):
    # Include ignored files. A publish must never erase an untracked draft.
    status = subprocess.check_output(
        [
            "git",
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--ignored",
            "--",
            "roles",
            "scripts/plugin-files.txt",
        ],
        cwd=REPO,
        timeout=15,
    )
    if status or MANIFEST.is_symlink() or MANIFEST.stat().st_nlink != 1:
        raise RuntimeError
    root = REPO / "roles"
    if root.is_symlink():
        raise RuntimeError
    existing = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise RuntimeError
        if not path.is_dir():
            if not path.is_file() or path.stat().st_nlink != 1:
                raise RuntimeError
            existing.add(path.relative_to(REPO).as_posix())
    if existing != previous:
        raise RuntimeError


def export(source: Path, apply: bool):
    if (
        source.is_symlink()
        or source.resolve().is_relative_to(REPO)
        or REPO.is_relative_to(source.resolve())
    ):
        raise ValueError
    files = collect(source)
    original = MANIFEST.read_text()
    base = [line for line in original.splitlines() if not line.startswith("roles/")]
    previous = {line for line in original.splitlines() if line.startswith("roles/")}
    check_destination(previous)
    manifest = "\n".join([*base, *sorted(files)]) + "\n"
    for path in sorted(previous | files.keys()):
        if path not in files:
            print("-", path)
        elif path not in previous:
            print("+", path)
        elif (REPO / path).read_bytes() != files[path]:
            print("~", path)
    print("公开清单文件数", len(files))
    if not apply:
        print("仅预览。确认后使用 --apply 写入工作区。")
        return

    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        stage = Path(tmp)
        for name, data in files.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (stage / "manifest").write_text(manifest)
        check_destination(previous)
        if MANIFEST.read_text() != original:
            raise RuntimeError
        dest = REPO / "roles"
        if dest.exists():
            dest.rename(stage / "previous")
        try:
            if files:
                (stage / "roles").rename(dest)
            os.replace(stage / "manifest", MANIFEST)
        except BaseException:
            if dest.exists():
                dest.rename(stage / "roles")
            if (stage / "previous").exists():
                (stage / "previous").rename(dest)
            raise
    print("已更新工作区。请检查内容和差异，未暂存或推送。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        export(args.source, args.apply)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        sys.exit("导出失败。请检查发布名单、角色文件、素材路径和潜在凭据。")
    except RuntimeError:
        sys.exit("目标目录或打包清单存在未提交、未管理的文件或链接，未覆盖。")
