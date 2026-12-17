"""Apply the same QQ output policy to replies and native proactive messages."""

import asyncio
import tempfile
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, ResultContentType
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Star, StarTools

from .card import CardRenderer
from .policy import is_news, needs_card, preview
from .themes import PLATFORMS, CardThemes, destination


def _write_png(png: bytes) -> str:
    # The native tool accepts local images under AstrBot's temporary data directory.
    data = StarTools.get_data_dir("astrbot_plugin_qbot").parents[1]
    temp = data / "temp"
    temp.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=temp, prefix="qbot-", suffix=".png", delete=False
    ) as f:
        try:
            f.write(png)
            f.flush()
        except BaseException:
            Path(f.name).unlink(missing_ok=True)
            raise
        return f.name


async def _temporary_image(event: AstrMessageEvent, png: bytes) -> str:
    write = asyncio.create_task(asyncio.to_thread(_write_png, png))
    try:
        path = await asyncio.shield(write)
    except asyncio.CancelledError:
        Path(await write).unlink(missing_ok=True)
        raise
    event.track_temporary_local_file(path)
    return path


class QQReplies:
    def __init__(self, star: Star, theme: str | None = None):
        self.context = star.context
        self.themes = CardThemes(star, theme)
        self.renderer = CardRenderer()

    async def _render(self, text, question, target):
        theme = await self.themes.effective(target)
        return await self.renderer.render(text, is_news(text, question), theme)

    async def decorate(self, event: AstrMessageEvent) -> None:
        result = event.get_result()
        if (
            not result
            or not result.chain
            or result.result_content_type
            in (ResultContentType.STREAMING_RESULT, ResultContentType.STREAMING_FINISH)
        ):
            return
        result.use_t2i(False)
        event.set_extra("enable_reasoning", False)
        texts = [part.text for part in result.chain if isinstance(part, Plain)]
        if not texts:
            return
        try:
            settings = self.context.get_config(umo=event.unified_msg_origin)
            prefix = settings.get("platform_settings", {}).get("reply_prefix", "")
            prefix = prefix if isinstance(prefix, str) else ""
        except Exception:
            logger.warning("Qbot 无法读取回复前缀，按正文计数。")
            prefix = ""
        text = "".join(texts)
        question = event.get_message_str() or ""
        if not needs_card(text, question, prefix=prefix):
            return
        # Never let an interrupted render fall through to AstrBot's long-text path.
        others = [part for part in result.chain if not isinstance(part, Plain)]
        index = next(
            i for i, part in enumerate(result.chain) if isinstance(part, Plain)
        )
        result.chain = [
            *others[:index],
            Plain(preview(text, prefix=prefix)),
            *others[index:],
        ]
        try:
            pages = await self._render(text, question, destination(event))
            raw = getattr(event.message_obj, "raw_message", None)
            if getattr(raw, "channel_id", None) or getattr(raw, "guild_id", None):
                # The QQ channel API requires a local file, unlike groups and C2C.
                images = [
                    Image.fromFileSystem(await _temporary_image(event, data))
                    for data in pages
                ]
            else:
                images = [Image.fromBytes(data) for data in pages]
            result.chain = [*others[:index], *images, *others[index:]]
        except Exception as exc:
            logger.warning("Qbot 长图生成失败，改发文字（%s）。", type(exc).__name__)

    async def format_tool(self, event: AstrMessageEvent, args: dict) -> None:
        # send_message_to_user sends directly, bypassing the decoration hook.
        messages = args.get("messages")
        target = destination(event, args.get("session"))
        if not isinstance(messages, list) or not target:
            return
        if target.platform_id == event.get_platform_id():
            if event.get_platform_name() not in PLATFORMS:
                return
        else:
            platform = self.context.get_platform_inst(target.platform_id)
            if platform is None or platform.meta().name not in PLATFORMS:
                return
        texts, others = [], []
        index = None
        for msg in messages:
            if not isinstance(msg, dict):
                return
            kind = str(msg.get("type", "")).lower()
            if kind in ("plain", "file"):
                text = (
                    str(msg.get("text", "")).strip()
                    if kind == "plain"
                    else str(msg.get("text") or "").strip()
                )
                if text:
                    if index is None:
                        index = len(others)
                    texts.append(text)
                if kind == "plain":
                    continue
                msg = {key: value for key, value in msg.items() if key != "text"}
            others.append(msg)
        question = event.get_message_str() or ""
        text = "".join(texts)
        if index is None or not needs_card(text, question):
            return
        fallback = {"type": "plain", "text": preview(text)}
        args["messages"] = [*others[:index], fallback, *others[index:]]
        try:
            pages = await self._render(text, question, target)
            images = [
                {"type": "image", "path": await _temporary_image(event, data)}
                for data in pages
            ]
            args["messages"] = [*others[:index], *images, *others[index:]]
        except Exception as exc:
            logger.warning(
                "Qbot 主动消息长图生成失败，改发文字（%s）。", type(exc).__name__
            )
