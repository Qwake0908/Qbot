"""Prepare and apply reviewed Qbot changes without running worker code."""

import io
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

_MAX_BYTES = 3 * 1024 * 1024
_MAX_FILE = 256 * 1024
_MAX_FILES = 512
_ROOT = {"LICENSE", "_conf_schema.json", "metadata.yaml"}
_READ_ONLY = {
    "AGENTS.md",
    "scripts/setup.sh",
    "qbot/commands/codex.py",
    "qbot/permissions.py",
    # A rollback can still supply the flat plugin tree.
    "codex_commands.py",
    "permissions.py",
}
_MODULE = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"
_PACKAGE = re.compile(rf"qbot/(?:{_MODULE}/)?(?:__init__|{_MODULE})\.py")
_SECRET = re.compile(
    r"(?im)-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----|github_pat_[\w]{16,}|"
    r"gh[pousr]_\w{24,}|sk-[\w-]{22,}|AKIA[A-Z0-9]{16}|"
    r"\bbearer\s+[\w.~-]{12,}|https?://[^\s/:@]+:[^\s/@]+@|"
    r"""(?:api[_-]?key|(?:api|access|refresh|auth)[_-]?token|password)["']?\s*[:=]\s*"""
    r"""(?:["'][^"'\r\n]{4,}["']|[\w./+-]{6,}\s*$)|"""
    r"""(?:secret|token)["']?\s*[:=]\s*(?:["'][^"'\r\n]{10,}["']|[\w./+-]{10,}\s*$)"""
)


def _allowed(name: str) -> bool:
    if not isinstance(name, str) or len(name) > 240:
        return False
    parts = name.split("/")
    module = _PACKAGE.fullmatch(name) is not None
    for part in parts:
        if (
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", part)
            or part.endswith(".")
            or (part.lower() == "__init__.py" and not module)
            or part.lower()
            in {
                "__pycache__",
                "node_modules",
                "conftest.py",
                "sitecustomize.py",
                "usercustomize.py",
                "setup.py",
                "credentials",
            }
            or re.search(
                r"(?i)(^|[_.-])(secrets?|credentials?|tokens?|passwords?|keys?|pem|id_rsa|id_ed25519|env)([_.-]|$)",
                part,
            )
        ):
            return False
    if parts[-1].lower() == "agents.md":
        return name == "AGENTS.md"
    if len(parts) == 1:
        return name in _ROOT or name.endswith((".py", ".md"))
    return (
        module
        or name in {"qbot/menus/menu.css", "qbot/qq/card.css", "qbot/qq/layout.js"}
        or (parts[0] == "tests" and name.endswith((".py", ".txt", ".md", ".json")))
        or (parts[0] == "docs" and name.endswith((".md", ".txt")))
        or (parts[0] == "scripts" and name.endswith((".py", ".sh", ".txt")))
        or (parts[0] == "roles" and name.endswith((".toml", ".md", ".txt")))
    )


def _git(repo: Path, *args: str, data=b"", work_tree=None, ok=(0,)) -> bytes:
    # No inherited GIT_* overrides, shell, credentials, system filters or hooks.
    env = {
        "PATH": os.defpath,
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if work_tree:
        env.update(GIT_DIR=str(repo / ".git"), GIT_WORK_TREE=str(work_tree))
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.fileMode=true",
            "-c",
            "core.untrackedCache=false",
            *args,
        ],
        cwd=work_tree or repo,
        env=env,
        input=data,
        capture_output=True,
        timeout=15,
    )
    if result.returncode not in ok:
        raise ValueError("Git 校验失败，请检查版本、工作区状态和补丁")
    return result.stdout


def _head(repo: Path) -> str:
    if (
        repo.resolve() != repo.absolute()
        or not (repo / ".git").is_dir()
        or (repo / ".git").is_symlink()
        or _git(repo, "symbolic-ref", "-q", "HEAD") != b"refs/heads/main\n"
        or _git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n")
        != os.fsencode(repo.absolute())
    ):
        raise ValueError("需要 Qbot 的 main 工作区")
    return _git(repo, "rev-parse", "--verify", "HEAD").decode().strip()


def _text(value: str) -> bytes:
    if not isinstance(value, str) or len(value) > _MAX_FILE:
        raise ValueError("文件内容或大小不符合要求")
    data = value.encode()
    if (
        len(data) > _MAX_FILE
        or re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", data)
        or _SECRET.search(value)
    ):
        raise ValueError("拒绝大文件、二进制内容或疑似凭据")
    return data


def _contents(repo: Path, tree: str, *, blocked=None):
    entries = []
    total = 0
    for line in _git(repo, "ls-tree", "-rlz", tree).split(b"\0"):
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        name = os.fsdecode(path)
        if kind != b"blob" or mode not in (b"100644", b"100755") or not _allowed(name):
            if blocked is None:
                raise ValueError("补丁含不允许的路径或文件类型")
            blocked.add(Path(name))
            continue
        total += int(size)
        if int(size) > _MAX_FILE or total > _MAX_BYTES or len(entries) >= _MAX_FILES:
            raise ValueError("源码超出快照限制")
        entries.append((name, mode, oid, int(size)))

    request = b"".join(oid + b"\n" for _, _, oid, _ in entries)
    stream = io.BytesIO(_git(repo, "cat-file", "--batch", data=request))
    files, modes = {}, {}
    for name, mode, oid, size in entries:
        if stream.readline().split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("Git 对象与文件清单不符")
        value = stream.read(size).decode()
        _text(value)
        if stream.read(1) != b"\n":
            raise ValueError("Git 对象不完整")
        files[name], modes[name] = value, mode
    return files, modes


def snapshot(repo: Path) -> tuple[str, dict[str, str]]:
    """Read only committed source blobs, never a file from the live worktree."""
    base = _head(repo)
    return base, _contents(repo, base, blocked=set())[0]


def _changes(before, after, blocked):
    if not isinstance(after, dict) or not after or len(after) > _MAX_FILES:
        raise ValueError("需要完整文件快照")
    total = 0
    for name, value in after.items():
        if (
            not _allowed(name)
            or Path(name) in blocked
            or blocked.intersection(Path(name).parents)
        ):
            raise ValueError("文件路径不在项目允许范围内")
        total += len(_text(value))
        if total > _MAX_BYTES:
            raise ValueError("源码超出快照限制")
    changed = sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    )
    if any(
        name in _READ_ONLY
        or name.startswith("scripts/codex_")
        or name.endswith("/__init__.py")
        for name in changed
    ):
        raise ValueError("禁止修改开发约束、权限或开发服务")
    return changed


def _stage(tmp, files, modes, names):
    for name in names:
        path = tmp / name
        if name not in files:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[name].encode())
        path.chmod(0o755 if modes.get(name) == b"100755" else 0o644)
    _git(tmp, "add", "-f", "-A")


def _baseline(repo, base, tmp):
    if _head(repo) != base:
        raise ValueError("源码版本已变化")
    blocked = set()
    old, modes = _contents(repo, base, blocked=blocked)
    _git(tmp, "init", "-q", "--template=")
    _stage(tmp, old, modes, old)
    return old, modes, blocked, _git(tmp, "write-tree").decode().strip()


def _patch(tmp, tree):
    return _git(
        tmp,
        "diff",
        "--cached",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--full-index",
        tree,
        "--",
    )


def diff(repo: Path, base: str, files: dict[str, str]) -> tuple[str, list[str]]:
    """Only the broker turns a complete worker snapshot into a patch."""
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        old, modes, blocked, tree = _baseline(repo, base, tmp)
        changed = _changes(old, files, blocked)
        _stage(tmp, files, modes, changed)
        patch = _patch(tmp, tree)
        if len(patch) > _MAX_BYTES:
            raise ValueError("补丁过大")
        return patch.decode(), changed


def _clean(repo, base, old, changed):
    if (
        _head(repo) != base
        or _git(repo, "config", "--name-only", "--get-regexp", r"^filter\.", ok=(0, 1))
        or _git(
            repo,
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=all",
        )
    ):
        raise ValueError("需要原提交上干净的 main 工作区")
    added = [name.encode() for name in changed if name not in old]
    if added and _git(
        repo, "check-ignore", "-z", "--stdin", data=b"\0".join(added) + b"\0", ok=(0, 1)
    ):
        raise ValueError("新增文件与忽略规则冲突")
    for name in changed:
        path = repo
        for part in name.split("/"):
            path /= part
            if path.is_symlink() or (path.is_dir() and os.path.lexists(path / ".git")):
                raise ValueError("目标路径包含链接或其他仓库")
        if name in old:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != len(old[name].encode())
                or path.read_bytes() != old[name].encode()
            ):
                raise ValueError("目标文件已变化或不安全")
        elif path.exists():
            raise ValueError("新增文件与本地文件或忽略规则冲突")


def apply(repo: Path, base: str, patch: str) -> None:
    """Apply a stored broker patch to the worktree, keeping the real index intact."""
    if not isinstance(patch, str) or not patch or len(patch.encode()) > _MAX_BYTES:
        raise ValueError("补丁无效")
    data = patch.encode()
    if b"\0" in data or re.search(rb"(?m)^GIT binary patch", data):
        raise ValueError("拒绝二进制补丁")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        old, modes, blocked, tree = _baseline(repo, base, tmp)
        # Decode only into a disposable index. Require byte-for-byte canonical
        # output so arbitrary headers, extra commands and hidden hunks fail.
        args = ("apply", "--whitespace=nowarn")
        _git(tmp, *args, "--cached", data=data)
        files, actual = _contents(tmp, _git(tmp, "write-tree").decode().strip())
        changed = _changes(old, files, blocked)
        if (
            not changed
            or any(mode != modes.get(name, b"100644") for name, mode in actual.items())
            or _patch(tmp, tree) != data
        ):
            raise ValueError("补丁与已验证的文件变化不符")
        # --index checks entire preimages (including changes outside the diff
        # context). Only this temporary index and object store receive writes.
        _git(tmp, "read-tree", "--reset", tree)
        for flags in [("--check",), ()]:
            _clean(repo, base, old, changed)
            if flags:
                _git(tmp, "update-index", "--refresh", work_tree=repo.absolute())
            _git(tmp, *args, "--index", *flags, data=data, work_tree=repo.absolute())
