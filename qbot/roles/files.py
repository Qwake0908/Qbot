"""Read only named files in an open, pinned role directory."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def _directory(name: str | Path, parent: int | None = None):
    # Keep the directory open so a concurrent rename cannot redirect a read.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(directory: int, name: str, limit: int, *, binary: bool = False) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file with one link")
        data = source.read(limit + 1)
    if len(data) > limit or (not binary and b"\x00" in data):
        raise ValueError("Invalid profile data")
    return data
