"""Send explicit QQ administrator commands to the local Qbot development service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.api.event import AstrMessageEvent

    from ..permissions import Permissions


_TIMEOUT = 10
_HELP = (
    "请直接私聊发送纯文字，勿包含密钥或个人资料。\n"
    "/codex 开发 需求（最多 4000 字）\n"
    "/codex 状态 [任务编号]\n/codex 结果 [任务编号]\n"
    "/codex 取消 任务编号\n/codex 应用 任务编号\n/codex 帮助"
)
_ACTIONS = {"状态": "status", "结果": "result", "取消": "cancel", "应用": "apply"}
_UNKNOWN = "无法确认开发服务的处理结果，请先发送 /codex 状态 查询，勿重复提交。"


def _digest(*fields: str) -> str:
    data = json.dumps(fields, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _direct_text(event: AstrMessageEvent) -> str | None:
    from astrbot.api.message_components import At, Plain

    parts = event.get_messages()
    # Both official adapters insert a synthetic bot mention before private text.
    if not isinstance(parts, list):
        return None
    if len(parts) == 2 and isinstance(parts[0], At) and parts[0].qq == "qq_official":
        parts = parts[1:]
    if len(parts) != 1 or not isinstance(parts[0], Plain):
        return None
    raw = getattr(event.message_obj, "raw_message", None)
    reference = getattr(raw, "message_reference", None)
    payload = raw if isinstance(raw, dict) else getattr(raw, "raw_data", {})
    if (
        getattr(reference, "message_id", None)
        or not isinstance(payload, dict)
        or payload.get("message_reference")
        or payload.get("forward_messages")
        or payload.get("msg_elements")
        or payload.get("attachments")
        or payload.get("message_snapshots")
        or str(payload.get("message_type", getattr(raw, "message_type", ""))) == "103"
        or getattr(raw, "msg_elements", None)
        or getattr(raw, "attachments", None)
    ):
        return None
    text = parts[0].text.strip().removeprefix("/").strip()
    command = event.get_message_str().strip().removeprefix("/").strip()
    return text if text == command else None


def _request(text: str, owner: str, message_id: str | None) -> dict[str, str] | str:
    parts = text.split(maxsplit=2)
    if len(parts) < 2 or parts[0] != "codex":
        return _HELP
    verb = parts[1]
    arg = parts[2] if len(parts) == 3 else ""
    if verb == "开发":
        if not arg or len(arg) > 4000 or "\0" in arg:
            return "请发送 /codex 开发 需求，需求为 1 至 4000 字的纯文字。"
        if not isinstance(message_id, str) or not message_id.strip():
            return "无法核验消息编号，未提交开发任务。"
        return {
            "action": "start",
            "owner": owner,
            "request_id": _digest(owner, message_id),
            "prompt": arg,
        }
    if verb not in _ACTIONS:
        return _HELP
    request = {"action": _ACTIONS[verb], "owner": owner}
    if arg or verb in ("取消", "应用"):
        if not re.fullmatch(r"[0-9a-f]{12}", arg):
            return f"请发送 /codex {verb} 任务编号，编号为 12 位数字或小写字母 a 到 f。"
        request["job_id"] = arg
    return request


async def _exchange(path: Path, request: dict[str, str]) -> str:
    """Do not retry a request that may already have reached the service."""
    try:
        async with asyncio.timeout(_TIMEOUT):
            reader, writer = await asyncio.open_unix_connection(path, limit=16384)
            try:
                line = json.dumps(request, ensure_ascii=False).encode("utf-8")
                writer.write(line + b"\n")
                await writer.drain()
                response = await reader.readuntil(b"\n")
            finally:
                writer.close()
                await writer.wait_closed()
        reply = json.loads(response.decode("utf-8"))
        if isinstance(reply, dict) and reply.keys() == {"message"}:
            message = reply["message"]
            if (
                isinstance(message, str)
                and message.strip()
                and len(message) <= 1000
                and not re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", message)
            ):
                return message
    except (FileNotFoundError, ConnectionRefusedError, PermissionError):
        return "无法连接本机开发服务，请检查服务是否运行及连接权限。"
    except TimeoutError:
        return "连接或等待回复超时。" + _UNKNOWN
    except (OSError, EOFError, asyncio.LimitOverrunError, ValueError, RecursionError):
        return _UNKNOWN
    return _UNKNOWN


async def handle_codex(
    event: AstrMessageEvent, permissions: Permissions, data_dir: Path
) -> str:
    if not permissions.can_develop(event):
        return "仅限 AstrBot 管理员通过 QQ 官方机器人私聊使用。"
    text = _direct_text(event)
    if not text:
        return "请直接发送纯文字指令，不要引用、转发或附带其他内容。"
    owner = _digest("qq", event.get_platform_id(), event.get_sender_id())
    request = _request(text, owner, getattr(event.message_obj, "message_id", None))
    if isinstance(request, str):
        return request
    if event.get_extra("_qbot_codex_sent"):
        return "本条消息已处理，请用 /codex 状态 查询。"
    event.set_extra("_qbot_codex_sent", True)
    return await _exchange(data_dir / "codex.sock", request)
