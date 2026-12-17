"""Apply the same QQ output policy to replies and native proactive messages."""

import asyncio
import tempfile
from pathlib import Path
from weakref import WeakKeyDictionary

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, ResultContentType
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Star, StarTools

from .card import CardRenderer
from .illustrations import compact, model_text, reference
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


def _interleave(parts, sources, *, tool=False):
    """Only fold images between text segments. Keep standalone attachments intact."""
    def is_text(part):
        if tool:
            return isinstance(part, dict) and str(part.get("type")).lower() == "plain"
        return isinstance(part, Plain)

    positions = [i for i, part in enumerate(parts) if is_text(part)]
    if len(positions) < 2:
        return parts
    result = list(parts)
    for i in range(positions[0] + 1, positions[-1]):
        part = parts[i]
        if tool:
            if not isinstance(part, dict) or part.get("type") != "image" or part.get("path"):
                continue
            src = part.get("url")
        elif isinstance(part, Image):
            src = part.file or part.url
        else:
            continue
        if not isinstance(src, str):
            continue
        if src.startswith("base64://"):
            src = "data:image/png;base64," + src[9:]
        if src.startswith(("https://", "data:image/")):
            text = f"\n\n![]({reference(src, sources)})\n\n"
            result[i] = {"type": "plain", "text": text} if tool else Plain(text)
    return result


class QQReplies:
    def __init__(self, star: Star, theme: str | None = None):
        self.context = star.context
        self.themes = CardThemes(star, theme)
        self.renderer = CardRenderer()
        self._sources = WeakKeyDictionary()

    def collect_images(self, event, response) -> None:
        self._sources.pop(event, None)
        if not response or not response.result_chain or any(
            not isinstance(part, Plain) for part in response.result_chain.chain
        ):
            return
        sources = {}
        text = response.completion_text
        updated = model_text(text, response.raw_completion, sources)
        if updated != text:
            response.completion_text = updated
            self._sources[event] = sources

    async def _render(self, text, question, target, sources):
        theme = await self.themes.effective(target)
        return await self.renderer.render(
            text, is_news(text, question), theme, sources=sources
        )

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
        sources = self._sources.pop(event, {})
        chain = _interleave(result.chain, sources) if result.is_llm_result() else result.chain
        texts = [part.text for part in chain if isinstance(part, Plain)]
        if not texts:
            return
        try:
            settings = self.context.get_config(umo=event.unified_msg_origin)
            prefix = settings.get("platform_settings", {}).get("reply_prefix", "")
            prefix = prefix if isinstance(prefix, str) else ""
        except Exception:
            logger.warning("Qbot 无法读取回复前缀，按正文计数。")
            prefix = ""
        text = compact("".join(texts), sources)
        question = event.get_message_str() or ""
        if not needs_card(text, question, prefix=prefix):
            return
        # Never let an interrupted render fall through to AstrBot's long-text path.
        others = [part for part in chain if not isinstance(part, Plain)]
        index = next(i for i, part in enumerate(chain) if isinstance(part, Plain))
        result.chain = [
            *others[:index],
            Plain(preview(text, prefix=prefix)),
            *others[index:],
        ]
        try:
            pages = await self._render(
                text, question, destination(event), sources if result.is_llm_result() else None
            )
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
        sources = {}
        for msg in _interleave(messages, sources, tool=True):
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
        text = compact("".join(texts), sources)
        if index is None or not needs_card(text, question):
            return
        fallback = {"type": "plain", "text": preview(text)}
        args["messages"] = [*others[:index], fallback, *others[index:]]
        try:
            pages = await self._render(text, question, target, sources)
            images = [
                {"type": "image", "path": await _temporary_image(event, data)}
                for data in pages
            ]
            args["messages"] = [*others[:index], *images, *others[index:]]
        except Exception as exc:
            logger.warning(
                "Qbot 主动消息长图生成失败，改发文字（%s）。", type(exc).__name__
            )
