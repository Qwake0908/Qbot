"""Stage public attachments before handing one message to AstrBot."""

import asyncio
import re
from urllib.parse import unquote, urlsplit

from astrbot.api import FunctionTool, ToolSet, logger
from astrbot.api.message_components import File, Image, Plain, Record, Video

from ..qq.illustrations import MAX_BYTES, open_picture
from .magpie import use_originals
from .pictures import temporary_file

_MEDIA = {"image": Image, "record": Record, "video": Video, "file": File}
_FILE_LIMIT = 20 * 1024 * 1024
_BATCH = 8


def _suffix(kind, resource):
    if not resource.data:
        raise ValueError("Empty attachment")
    if kind == "image":
        with open_picture(resource.data) as image:
            image.draft("RGB", (320, 320))
            image.load()
            return "." + image.format.lower()
    name = unquote(urlsplit(resource.url).path).rsplit("/", 1)[-1]
    ext = re.search(r"\.[a-zA-Z0-9]{1,10}$", name)
    media = resource.content_type.partition(";")[0].lower()
    if kind == "file":
        if media == "text/html" and not name.lower().endswith((".html", ".htm")):
            raise ValueError("Unexpected HTML response")
        clean = re.sub(r"[^\w.-]", "_", name).strip(".")[-60:]
        return "-" + clean if clean else ".bin"
    if media not in ("", "application/octet-stream") and not media.startswith(
        "audio/" if kind == "record" else "video/"
    ):
        raise ValueError("Unexpected media type")
    return ext[0] if ext else (".mp4" if kind == "video" else ".mp3")


async def _stage(event, web, targets):
    slots = asyncio.Semaphore(4)

    async def read(kind, url):
        try:
            # Include both queues in the budget. Leave time for formatting and
            # the native platform call even when other conversations are busy.
            async with asyncio.timeout(60), slots:
                asset = await web.fetch(url, MAX_BYTES if kind == "image" else _FILE_LIMIT)
                suffix = await asyncio.to_thread(_suffix, kind, asset)
                return await temporary_file(event, asset.data, suffix)
        except Exception as exc:
            logger.warning("Qbot 公网附件不可用（%s，%s）。", kind, type(exc).__name__)
            return None

    keys = list(dict.fromkeys(targets))
    paths = await asyncio.gather(*(read(*key) for key in keys[:_BATCH]))
    return dict(zip(keys, paths))


class DeliveryTool(FunctionTool):
    def __init__(self, native, web, format_message):
        super().__init__(
            name=native.name, description=native.description,
            parameters=native.parameters, active=native.active,
            execution_timeout=native.execution_timeout,
        )
        self.native = native
        self.web = web
        self.format_message = format_message

    async def call(self, context, **kwargs):
        event = context.context.event
        messages = kwargs.get("messages")
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            return await self.native.call(context, **kwargs)
        session = kwargs.get("session")
        if (
            session and session not in (event.unified_msg_origin, event.get_session_id())
            and not context.context.permissions.is_admin
        ):
            return "error: 只有管理员可以向其他会话发送消息。"
        check = getattr(self.native, "check_permission", None)
        if check and (denied := await check(context)) is not None:
            return denied

        use_originals(event, kwargs)
        messages = kwargs["messages"]
        targets = {}
        for i, msg in enumerate(messages):
            kind = str(msg.get("type", "")).lower()
            if kind in _MEDIA and not msg.get("path") and msg.get("url"):
                if not isinstance(msg["url"], str):
                    return "error: 附件地址无效。"
                targets[i] = (kind, msg["url"])
        if len(targets) > _BATCH:
            return f"error: 每次最多发送 {_BATCH} 个远程附件，未发送。"

        failures = []
        if targets:
            paths = await _stage(event, self.web, targets.values())
            ready = []
            for i, msg in enumerate(messages):
                if i in targets:
                    path = paths[targets[i]]
                    if not path:
                        failures.append(i + 1)
                        continue
                    msg = dict(msg, path=path)
                    del msg["url"]
                ready.append(msg)
            # Do not render or send a links-only caption after losing all its media.
            if not any(str(m.get("type", "")).lower() in _MEDIA for m in ready):
                return "error: 未能取得任何附件，未发送说明文字。请告知用户或改用其他来源。"
            kwargs["messages"] = ready

        await self.format_message(event, kwargs)
        result = await self.native.call(context, **kwargs)
        if failures and isinstance(result, str) and not result.startswith("error:"):
            indices = "、".join(map(str, failures))
            return f"{result}\n第 {indices} 项附件下载失败，已跳过。请勿重复发送其余内容。"
        return result


def adapt_delivery(req, web, format_message):
    if not web.proxy or not req.func_tool:
        return
    tool = req.func_tool.get_tool("send_message_to_user")
    if tool and tool.active and not isinstance(tool, DeliveryTool):
        scoped = ToolSet(tools=list(req.func_tool))
        scoped.add_tool(DeliveryTool(tool, web, format_message))
        req.func_tool = scoped


async def stage_reply(event, result, web):
    """Cover URL components returned directly by a model without a send tool."""
    targets = {}
    for i, item in enumerate(result.chain):
        kind = next((k for k, cls in _MEDIA.items() if isinstance(item, cls)), None)
        if kind:
            # File.file may perform a blocking network download.
            value = (item.file_ if kind == "file" else item.file) or item.url
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                targets[i] = (kind, value)
    if not targets:
        return

    paths = await _stage(event, web, targets.values())
    ready = []
    for i, item in enumerate(result.chain):
        if i in targets:
            kind, url = targets[i]
            path = paths.get((kind, url))
            if not path:
                continue
            if kind == "file":
                item = File(name=item.name, file=path)
            else:
                item = _MEDIA[kind].fromFileSystem(path)
        ready.append(item)
    if len(ready) < len(result.chain):
        ready.append(Plain("部分附件无法下载。" if ready else "附件无法下载。"))
    result.chain = ready
