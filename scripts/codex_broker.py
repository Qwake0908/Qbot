"""Host-only broker for a single Qbot checkout. No model-chosen shell commands."""

import argparse
import asyncio
import json
import os
import re
import secrets
import socket
import sqlite3
import struct
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.codex_worker import MAX_PACKET, packet

from scripts import codex_gateway, codex_patch

STATES = {
    "running": "开发中",
    "cancelled": "已取消",
    "failed": "未完成",
    "done": "完成，未改动源码",
    "ready": "补丁待应用",
    "applying": "应用中",
    "applied": "已写入工作区，尚未提交",
    "unknown": "上次应用中断，请核对工作区",
}
RETENTION = 7 * 86400


def valid(data):
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        return False
    if not re.fullmatch("[0-9a-f]{64}", data.get("owner", "")):
        return False
    action = data.get("action")
    extra = data.keys() - {"action", "owner"}
    if action == "start":
        return (
            extra == {"prompt", "request_id"}
            and bool(re.fullmatch("[0-9a-f]{64}", data["request_id"]))
            and 0 < len(data["prompt"].strip()) <= len(data["prompt"]) <= 4000
            and "\0" not in data["prompt"]
        )
    if action in ("status", "result") and not extra:
        return True
    return (
        action in ("status", "result", "cancel", "apply")
        and extra == {"job_id"}
        and bool(re.fullmatch("[0-9a-f]{12}", data["job_id"]))
    )


class Broker:
    def __init__(self, repo, db, worker, model, key, port):
        self.repo, self.worker, self.model, self.key, self.port = (
            repo,
            worker,
            model,
            key,
            port,
        )
        self.conn = sqlite3.connect(db, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT UNIQUE, owner TEXT, request_id TEXT, created INTEGER, status TEXT, base TEXT,
        summary TEXT DEFAULT '', patch TEXT DEFAULT '', UNIQUE(owner,request_id))""")
        self.conn.execute("UPDATE jobs SET status='failed' WHERE status='running'")
        self.conn.execute("UPDATE jobs SET status='unknown' WHERE status='applying'")
        self.prune()
        self.current = None
        self.token = None
        self.steps = 0
        self.lock = asyncio.Lock()

    def prune(self):
        self.conn.execute(
            "DELETE FROM jobs WHERE created<? AND status NOT IN ('running','applying')",
            (int(time.time()) - RETENTION,),
        )

    def update(self, jid, state, summary="", patch=""):
        self.conn.execute(
            "UPDATE jobs SET status=?,summary=?,patch=? WHERE id=?",
            (state, summary, patch, jid),
        )

    def lookup(self, req):
        return self.conn.execute(
            """SELECT * FROM jobs WHERE owner=? AND
            (? IS NULL OR id=?) AND (? IS NULL OR request_id=?) ORDER BY rowid DESC LIMIT 1""",
            (
                req["owner"],
                req.get("job_id"),
                req.get("job_id"),
                req.get("request_id"),
                req.get("request_id"),
            ),
        ).fetchone()

    def describe(self, row, detail=False):
        state, jid = row["status"], row["id"]
        msg = f"{jid} · {STATES[state]} · {row['base'][:7]}"
        if state == "running":
            return (
                msg
                + f" · {int(time.time()) - row['created']} 秒，已完成 {self.steps} 步。"
            )
        if detail and row["summary"]:
            msg += "\n" + row["summary"]
        if state == "ready":
            msg += f"\n确认写入开发机请发送 /codex 应用 {jid}"
        return msg

    async def dispatch(self, req):
        if not valid(req):
            return "开发指令无效。"
        async with self.lock:
            self.prune()
            action = req["action"]
            row = self.lookup(req)
            if action == "start" and not row:
                if self.current and not self.current.done():
                    return "开发服务忙，请稍后再试。"
                try:
                    base, files = await asyncio.to_thread(
                        codex_patch.snapshot, self.repo
                    )
                except Exception:
                    return "无法取得已提交的 main 源码，请检查版本和快照限制。"
                jid = secrets.token_hex(6)
                self.conn.execute(
                    """INSERT INTO jobs(id,owner,request_id,created,status,base)
                    VALUES(?,?,?,?,'running',?)""",
                    (jid, req["owner"], req["request_id"], int(time.time()), base),
                )
                self.steps = 0
                self.current = asyncio.create_task(
                    self.run(jid, req["prompt"], base, files)
                )
                return f"任务 {jid} 已接收，基于 main {base[:7]}。用 /codex 状态 查看进度，/codex 结果 查看摘要。"
            if not row:
                return "未找到你的开发任务。"
            state, jid = row["status"], row["id"]
            if action == "cancel":
                if state == "running" and self.current:
                    self.current.cancel()
                    await asyncio.gather(self.current, return_exceptions=True)
                if state in ("ready", "running"):
                    self.update(jid, "cancelled")
            elif action == "apply" and state == "ready":
                if self.current and not self.current.done():
                    return "开发服务忙，请等待当前任务结束。"
                self.conn.execute(
                    "UPDATE jobs SET status='applying' WHERE id=?", (jid,)
                )
                try:
                    await asyncio.to_thread(
                        codex_patch.apply, self.repo, row["base"], row["patch"]
                    )
                except ValueError:
                    self.conn.execute(
                        "UPDATE jobs SET status='ready' WHERE id=?", (jid,)
                    )
                    return "未应用。请检查 main 是否仍在原提交、工作区是否干净以及目标文件是否发生变化。"
                except Exception:
                    self.update(jid, "unknown")
                else:
                    self.update(jid, "applied", row["summary"])
            return self.describe(self.lookup(req), action == "result")

    async def run(self, jid, prompt, base, files):
        self.token = secrets.token_urlsafe(32)
        temporary = self.token
        phase = "启动隔离进程"
        try:
            async with asyncio.timeout(735):
                reader, writer = await asyncio.open_unix_connection(
                    self.worker, limit=MAX_PACKET
                )
                try:
                    writer.write(
                        packet(
                            {
                                "prompt": prompt,
                                "files": files,
                                "token": self.token,
                                "model": self.model,
                            }
                        )
                    )
                    await writer.drain()
                    phase = "执行开发任务"
                    while True:
                        msg = json.loads(await reader.readuntil(b"\n"))
                        if msg.keys() != {"steps"}:
                            break
                        if (
                            type(msg["steps"]) is not int
                            or not 0 < msg["steps"] <= 10000
                        ):
                            raise ValueError
                        self.steps = msg["steps"]
                finally:
                    writer.close()
                    self.token = None
                phase = "验证改动"
                if msg.keys() != {"files", "summary"} or not isinstance(
                    msg["summary"], str
                ):
                    raise ValueError
                patch, names = await asyncio.to_thread(
                    codex_patch.diff, self.repo, base, msg["files"]
                )
                brief = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", msg["summary"])[:620]
                if self.key in patch or temporary in patch:
                    raise ValueError
                if (
                    codex_patch._SECRET.search(brief)
                    or self.key in brief
                    or temporary in brief
                ):
                    brief = "摘要可能包含敏感数据，已隐藏。"
                if names:
                    brief = (
                        f"变更 {len(names)} 个文件 "
                        + "、".join(names)[:165]
                        + "\n"
                        + brief
                    )
                self.update(jid, "ready" if patch else "done", brief, patch)
        except asyncio.CancelledError:
            self.update(jid, "cancelled")
            raise
        except Exception as exc:
            print(
                "Job failure",
                jid,
                phase,
                type(exc).__name__,
                file=sys.stderr,
                flush=True,
            )
            self.update(jid, "failed", f"{phase}失败或超时，没有应用改动。")
        finally:
            self.token = None

    async def client(self, reader, writer):
        try:
            cred = writer.get_extra_info("socket").getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, 12
            )
            if struct.unpack("3i", cred)[1] != os.getuid():
                return
            raw = await asyncio.wait_for(reader.readuntil(b"\n"), 3)
            msg = await self.dispatch(json.loads(raw))
            writer.write(packet({"message": msg[:1000]}))
            await writer.drain()
        except (
            OSError,
            EOFError,
            TimeoutError,
            ValueError,
            RecursionError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            writer.close()

    async def gateway(self, reader, writer):
        if not self.token:
            writer.close()
            return
        await codex_gateway.relay(
            reader,
            writer,
            token=self.token,
            key=self.key,
            model=self.model,
            port=self.port,
        )


async def serve(args):
    key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "gateway").read_text().strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ValueError
    b = Broker(
        args.repo, args.state / "jobs.sqlite3", args.worker, args.model, key, args.port
    )
    for path in (args.command, args.relay):
        if path.is_socket() and path.lstat().st_uid == os.getuid():
            path.unlink()
    async with (
        await asyncio.start_unix_server(b.client, args.command, limit=32768),
        await asyncio.start_unix_server(b.gateway, args.relay, limit=32768),
    ):
        os.chmod(args.command, 0o600)
        # The worker sees this directory via a read-only bind. Callers must
        # present the current random credential on every inference request.
        os.chmod(args.relay, 0o666)
        while True:
            await asyncio.sleep(3600)
            b.prune()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("repo", "worker", "command", "state", "relay"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--port", type=int, required=True)
    asyncio.run(serve(parser.parse_args()))
