"""One socket-activated job. Run only inside the private systemd worker."""

import asyncio
import contextlib
import json
import os
import signal
import socket
import stat
import sys
from pathlib import Path

MAX_PACKET = 8 * 1024 * 1024
INSTRUCTIONS = """你在 Qbot 的独立源码快照里。仅处理下面的管理员需求，保持改动范围最小。
用可用的离线检查验证改动，报告实际验证与未验证项。不要修改开发服务、权限入口或
AGENTS.md，不要提交、联网、部署或读取快照以外的数据。只输出简短中文总结。
此处不含线上配置、个人角色或仓库历史。向用户说明快照中的变化，正式应用由管理员操作。
管理员需求
"""


def materialize(root: Path, files: dict[str, str]) -> None:
    root.mkdir(mode=0o700)
    for name, text in files.items():
        parts = name.split("/")
        if any(not part or part.startswith(".") for part in parts):
            raise ValueError
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def collect(root: Path) -> dict[str, str]:
    # Never return links, generated caches, local configs or a Git database.
    files = {}
    size = 0
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError

    def visit(directory: Path):
        nonlocal size
        for path in directory.iterdir():
            if path.name.startswith(".") or path.name == "__pycache__":
                continue
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                if len(path.relative_to(root).parts) > 12:
                    raise ValueError
                visit(path)
                continue
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 256 * 1024
            ):
                raise ValueError
            size += info.st_size
            if size > 3 * 1024 * 1024 or len(files) >= 512:
                raise ValueError
            files[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")

    visit(root)
    return files


async def tunnel(reader, writer):
    """Relay local CLI requests out of PrivateNetwork via the one mounted socket."""

    async def pump(src, dst):
        while chunk := await src.read(65536):
            dst.write(chunk)
            await dst.drain()
        if dst.can_write_eof():
            dst.write_eof()

    try:
        other, remote = await asyncio.open_unix_connection("/gateway/relay.sock")
        try:
            await asyncio.gather(pump(reader, remote), pump(other, writer))
        finally:
            remote.close()
    except OSError:
        pass
    finally:
        writer.close()


def packet(data: dict) -> bytes:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) >= MAX_PACKET:
        raise ValueError
    return raw + b"\n"


async def execute(task, writer):
    cli = Path(os.environ["CLI_ROOT"])
    root = Path("/work/project")
    home = Path("/work/home")
    home.mkdir(mode=0o700)
    materialize(root, task["files"])
    result = home / "result.txt"
    async with await asyncio.start_server(tunnel, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        # The CLI knows a disposable per-job password only. No real credentials
        # or caller-controlled config and no interactive approval channel.
        (home / "config.toml").write_text(
            f"""
model_provider = "qbot"
approval_policy = "never"
sandbox_mode = "workspace-write"
model_reasoning_effort = "medium"
web_search = "disabled"
[shell_environment_policy]
inherit = "none"
set = {{ PATH = "/usr/bin:/bin:{cli}/codex-path", HOME = "/work/home", LANG = "C.UTF-8", PYTHONDONTWRITEBYTECODE = "1" }}
[model_providers.qbot]
name = "Qbot"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
env_key = "QBOT_JOB_TOKEN"
request_max_retries = 0
stream_max_retries = 0
supports_websockets = false
""",
            encoding="utf-8",
        )
        env = {
            "HOME": str(home),
            "CODEX_HOME": str(home),
            "PATH": f"/usr/bin:/bin:{cli}/codex-path",
            "LANG": "C.UTF-8",
            "QBOT_JOB_TOKEN": task["token"],
            "SHELL": "/bin/bash",
            "USER": "worker",
        }
        proc = await asyncio.create_subprocess_exec(
            str(cli / "bin/codex"),
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-rules",
            "--color",
            "never",
            "--json",
            "-m",
            task["model"],
            "-o",
            str(result),
            "-",
            cwd=root,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=2 * 1024 * 1024,
        )
        try:
            proc.stdin.write((INSTRUCTIONS + task["prompt"]).encode())
            await proc.stdin.drain()
            proc.stdin.close()
            steps = 0
            while line := await proc.stdout.readline():
                event = json.loads(line)
                if event.get("type") == "item.completed":
                    steps += 1
                    writer.write(packet({"steps": steps}))
                    await writer.drain()
            if await proc.wait() != 0:
                raise RuntimeError("Codex failed")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    if not stat.S_ISREG(result.lstat().st_mode) or result.stat().st_size > 65536:
        raise ValueError
    report = result.read_text(encoding="utf-8").strip()
    if not report:
        raise ValueError
    return {"summary": report[:700], "files": collect(root)}


async def main():
    conn = socket.socket(fileno=0)
    reader, writer = await asyncio.open_unix_connection(sock=conn, limit=MAX_PACKET)
    try:
        task = json.loads(await asyncio.wait_for(reader.readline(), 15))
        run = asyncio.create_task(execute(task, writer))
        closed = asyncio.create_task(reader.read(1))
        done, _ = await asyncio.wait(
            [run, closed], timeout=720, return_when=asyncio.FIRST_COMPLETED
        )
        if run not in done:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            return
        closed.cancel()
        writer.write(packet(run.result()))
        await writer.drain()
    except Exception as exc:
        # Model output, commands and user requests must not enter the journal.
        print("Worker failed:", type(exc).__name__, file=sys.stderr)
    finally:
        writer.close()
        await writer.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
