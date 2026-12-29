"""Install only runtime card files in the plugin data directory on Linux."""

import argparse
import ctypes
import fcntl
import hashlib
import os
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qbot.roles.persona import (
    _directory,
    _read,
    _valid_name,
    read_access,
    read_card,
    read_config,
    read_resource,
    resolve_role,
)
from qbot.tavern.library import copy_assets

STAMP = ".qbot-library"


def snapshot(source, output, *, include_assets=True):
    v3 = set()
    with _directory(source) as root:
        read_config(root)
        for name, limit in (("config.toml", 16384), ("access.toml", 65536)):
            try:
                raw = _read(root, name, limit)
            except FileNotFoundError:
                continue
            (output / name).write_bytes(raw)
        with _directory(output) as stage:
            read_access(stage)
        with _directory("roles", root) as roles:
            for role_id in os.listdir(roles):
                if not _valid_name(role_id):
                    raise ValueError
                with _directory(role_id, roles) as folder:
                    target = output / "roles" / role_id
                    card, prompts = read_card(folder, role_id)
                    if "format" in card:
                        v3.add(role_id)
                    target.mkdir(parents=True)
                    if "modules" in card:
                        (target / "prompts").mkdir()
                    (target / "role.toml").write_bytes(
                        _read(folder, "role.toml", 16384)
                    )
                    for name, data in prompts.items():
                        (target / name).write_bytes(data)
                    for path in card.get("resources", []):
                        dest = target / "resources" / path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(read_resource(folder, path))
                resolve_role(output.parent, role_id)
        if include_assets:
            with ExitStack() as stack:
                try:
                    folder = stack.enter_context(_directory("tavern", root))
                except FileNotFoundError:
                    pass
                else:
                    copy_assets(folder, output / "tavern", v3)
                    for role_id in v3:
                        resolve_role(output.parent, role_id)
    resolve_role(output.parent)


def digest(folder):
    checksum = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or (
            not path.is_dir() and (not path.is_file() or path.stat().st_nlink != 1)
        ):
            raise ValueError
        if path.is_dir() or path == folder / STAMP:
            continue
        checksum.update(path.relative_to(folder).as_posix().encode() + b"\0")
        checksum.update(hashlib.sha256(path.read_bytes()).digest())
    return checksum.hexdigest()


@contextmanager
def staged_library(data: Path, apply: bool):
    """Serialize complete installs and incremental card imports for this target."""
    dest = data / "library"
    with _directory(data) as directory, tempfile.TemporaryDirectory(dir=data) as tmp:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if dest.is_symlink():
            raise ValueError
        previous = digest(dest) if dest.exists() else None
        if previous is not None and (dest / STAMP).read_text() != previous:
            raise ValueError
        stage = Path(tmp) / "library"
        stage.mkdir(mode=0o700)
        yield stage
        fingerprint = digest(stage)
        (stage / STAMP).write_text(fingerprint)
        if dest.is_symlink() or (digest(dest) if dest.exists() else None) != previous:
            raise ValueError
        if previous == fingerprint:
            print("本地角色已是最新版本。")
            return
        if not apply:
            print("角色快照已验证。确认后使用 --apply 安装。")
            return
        if dest.exists():
            # Exchange the complete snapshot, leaving no gap for active readers.
            swap = ctypes.CDLL(None, use_errno=True).renameat2
            if swap(-100, os.fsencode(stage), -100, os.fsencode(dest), 2) != 0:
                raise OSError(ctypes.get_errno(), "Cannot exchange libraries")
        else:
            stage.rename(dest)
        print("本地角色已安装。")


def install(source: Path, data: Path, apply: bool):
    if (
        source.resolve().is_relative_to(data.resolve())
        or data.resolve().is_relative_to(source.resolve())
        or data.is_symlink()
    ):
        raise ValueError
    with staged_library(data, apply) as stage:
        snapshot(source, stage)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("plugin_data", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        install(args.source, args.plugin_data, args.apply)
    except (ValueError, OSError, RecursionError, AttributeError):
        sys.exit(
            "安装失败。请检查角色配置、素材路径及目标目录是否由本脚本管理或已被修改。"
        )
