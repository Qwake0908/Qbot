"""Install only runtime card files in the plugin data directory on Linux."""

import argparse
import ctypes
import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qbot.roles.persona import (  # noqa: E402
    _directory,
    _read,
    _valid_name,
    read_access,
    read_card,
    read_config,
    read_resource,
    resolve_role,
)

STAMP = ".qbot-library"


def snapshot(source, output):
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
                    (target / "prompts").mkdir(parents=True)
                    card, prompts = read_card(folder, role_id)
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


def install(source: Path, data: Path, apply: bool):
    if (
        source.resolve().is_relative_to(data.resolve())
        or data.resolve().is_relative_to(source.resolve())
        or data.is_symlink()
    ):
        raise ValueError
    dest = data / "library"
    with tempfile.TemporaryDirectory(dir=data) as tmp:
        stage = Path(tmp) / "library"
        stage.mkdir(mode=0o700)
        snapshot(source, stage)
        fingerprint = digest(stage)
        (stage / STAMP).write_text(fingerprint)
        if dest.is_symlink():
            raise ValueError
        if dest.exists():
            current = digest(dest)
            if (dest / STAMP).read_text() != current:
                raise ValueError
            if current == fingerprint:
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
