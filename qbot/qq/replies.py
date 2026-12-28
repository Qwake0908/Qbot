"""Apply the same QQ output policy to replies and native proactive messages."""

from weakref import WeakKeyDictionary

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, ResultContentType
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Star

from ..chat.pictures import ORIGINALS, temporary_file
from .card import CardRenderer
from .illustrations import compact, model_text, reference
from .policy import is_news, needs_card, preview
from .themes import PLATFORMS, CardThemes, destination


def _gallery(text, originals):
    """An image-only answer may use Markdown even when attachments were requested."""
    if not originals or "![" not in text:
        return []
    from markdown_it import MarkdownIt

    paths = []
    for block in MarkdownIt("commonmark").parse(text):
        if block.type in ("paragraph_open", "paragraph_close"):
            continue
        if block.type != "inline":
            return []
        for item in block.children or ():
            if item.type in ("softbreak", "hardbreak") or (
                item.type == "text" and not item.content.strip()
            ):
                continue
            if item.type != "image" or item.attrGet("src") not in originals:
                return []
            paths.append(originals[item.attrGet("src")])
    return [Image.fromFileSystem(path) for path in dict.fromkeys(paths)]


def _interleave(parts, sources):
    """In an assistant article, embed only images between two paragraphs."""
    positions = [i for i, part in enumerate(parts) if isinstance(part, Plain)]
    if len(positions) < 2:
        return parts
    result = list(parts)
    for i in range(positions[0] + 1, positions[-1]):
        part = parts[i]
        if not isinstance(part, Image):
            continue
        src = part.file or part.url
        if not isinstance(src, str):
            continue
        if src.startswith("base64://"):
            src = "data:image/png;base64," + src[9:]
        if src.startswith(("https://", "data:image/")):
            text = f"\n\n![]({reference(src, sources)})\n\n"
            result[i] = Plain(text)
    return result


class QQReplies:
    def __init__(self, star: Star, theme: str | None = None, *, web=None):
        self.context = star.context
        self.themes = CardThemes(star, theme)
        self.renderer = CardRenderer(web)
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
        if result.is_llm_result() and len(texts) == len(chain):
            gallery = _gallery("".join(texts), event.get_extra(ORIGINALS))
            if gallery:
                result.chain = gallery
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
                    Image.fromFileSystem(await temporary_file(event, data))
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
        # Explicit media in a send action stay attachments, even between captions.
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
        text = compact(("\n" if others else "").join(texts), sources)
        if index is None or not needs_card(text, question):
            return
        fallback = {"type": "plain", "text": preview(text)}
        args["messages"] = [*others[:index], fallback, *others[index:]]
        try:
            pages = await self._render(text, question, target, sources)
            images = [
                {"type": "image", "path": await temporary_file(event, data)}
                for data in pages
            ]
            args["messages"] = [*others[:index], *images, *others[index:]]
        except Exception as exc:
            logger.warning(
                "Qbot 主动消息长图生成失败，改发文字（%s）。", type(exc).__name__
            )
