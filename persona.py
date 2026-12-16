"""Read an operator-selected Markdown profile from the plugin data directory."""

import os
import re
import stat
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_MAX_PROFILE_BYTES = 64 * 1024
_MAX_MODULES = 16


@contextmanager
def _directory(name: str | Path, parent: int | None = None):
    # Keep the directory open so a concurrent rename cannot redirect a read.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(directory: int, name: str, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file with one link")
        data = source.read(limit + 1)
    if len(data) > limit or b"\x00" in data:
        raise ValueError("Invalid profile data")
    return data


def _valid_name(value: object) -> bool:
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


@dataclass(frozen=True)
class Persona:
    prompt: str = field(repr=False)
    qq_reply_policy: bool | None  # None indicates invalid settings.


def _qq_reply_policy(folder: int, role_id: str) -> bool | None:
    default = role_id == "assistant"
    try:
        raw = _read(folder, "settings.toml", 4096)
        settings = tomllib.loads(raw.decode("utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError, RecursionError):
        return None

    enabled = settings.get("qq_reply_policy", default)
    if settings.keys() - {"qq_reply_policy"} or not isinstance(enabled, bool):
        return None
    return enabled


def load_persona(root: Path) -> Persona | None:
    """Return one complete role, or None when no profile has been selected."""
    with _directory(root) as data_dir:
        try:
            raw = _read(data_dir, "active.toml", 4096)
        except FileNotFoundError:
            return None
        manifest = tomllib.loads(raw.decode("utf-8-sig"))
        profile = manifest.get("id")
        modules = manifest.get("modules")
        if (
            set(manifest) != {"id", "modules"}
            or not _valid_name(profile)
            or not isinstance(modules, list)
            or not 1 <= len(modules) <= _MAX_MODULES
            or not all(map(_valid_name, modules))
            or len(set(modules)) != len(modules)
        ):
            raise ValueError("Invalid profile manifest")

        parts = []
        remaining = _MAX_PROFILE_BYTES
        with _directory(profile, data_dir) as folder:
            for name in modules:
                content = _read(folder, f"{name}.md", remaining)
                remaining -= len(content)
                text = content.decode("utf-8-sig").strip()
                if not text:
                    raise ValueError("Empty profile module")
                parts.append(text)
            policy = _qq_reply_policy(folder, profile)
        return Persona("\n\n".join(parts), policy)
