"""Adapt AstrBot's authorized Magpie tools for the current request only."""

import asyncio
import json
import re
from copy import deepcopy

from astrbot.api import FunctionTool, ToolSet, logger

from ..qq.illustrations import MAX_IMAGES
from ..roles.persona import ZHIHU
from .image_models import ImageModels
from .pages import page_text
from .pictures import ORIGINALS, find_pictures, temporary_file

SEARCH = "mcp__magpie_web__web_search"
FETCH = "mcp__magpie_web__web_fetch"
GENERATE = "mcp__magpie_image__generate_image"
RESULT = "mcp__magpie_image__generation_result"
CODE = "mcp__magpie_hub__run_code"
IMAGES = "mcp__magpie_hub__qbot_images__search"
HUB = {IMAGES, ZHIHU + "zhihu_search", ZHIHU + "global_search", ZHIHU + "hot_list"}
LABELS = {
    SEARCH: "网页搜索",
    IMAGES: "图片搜索",
    FETCH: "网页正文",
    GENERATE: "订阅生图",
    RESULT: "订阅生图",
    CODE: "统计计算",
    ZHIHU + "global_search": "知乎全网搜索",
    ZHIHU + "hot_list": "知乎热榜",
    ZHIHU + "zhihu_search": "知乎站内搜索",
}
_SERVERS = ("mcp__magpie_web__", "mcp__magpie_image__", "mcp__magpie_hub__")


def available(name: str, names: set[str]) -> bool:
    if name == CODE:
        # The deployed hub key can call these tools inside a script.
        return HUB <= names
    return not name.startswith(_SERVERS) or name in LABELS


class _MagpieTool(FunctionTool):
    def __init__(self, native, description):
        super().__init__(
            name=native.name, description=description, parameters=native.parameters,
            active=native.active, execution_timeout=native.execution_timeout,
        )
        self.native = native


async def image_preference(plugin, event, req) -> str | None:
    if not req.func_tool:
        return None
    try:
        catalog = ImageModels.from_tool(req.func_tool.get_tool(GENERATE))
        saved = await catalog.saved(plugin, event)
    except Exception as exc:
        logger.warning("Qbot 读取生图模型失败，跟随默认（%s）。", type(exc).__name__)
        return None
    return saved if saved in catalog.choices else None


class ImageGeneration(_MagpieTool):
    def __init__(self, native, saved: str | None = None):
        super().__init__(
            native,
            ("仅用于用户要求创作或修改图片。找已有图片用图片搜索。"
             if native.name == GENERATE else "查询同一生图任务的结果。")
            + "若返回排队中的任务 ID，用 generation_result 查询，不重复提交。"
            "用 send_message_to_user 的 image.path 发送缓存图片。",
        )

        self.saved = saved if native.name == GENERATE else None
        if self.saved:
            self.parameters = deepcopy(native.parameters)
            model = self.parameters["properties"]["model"]
            model["default"] = self.saved
            model["description"] = (
                f"本会话默认使用 {self.saved}。仅当用户本轮明确指定其他生图模型时填写其 ID，"
                "否则省略此参数。单次指定不改变会话默认值。"
            )

    async def call(self, context, **kwargs):
        if self.saved and not str(kwargs.get("model") or "").strip():
            kwargs["model"] = self.saved
        result = await self.native.call(context, **kwargs)
        if isinstance(result, str) or result.isError:
            return result
        images = [block for block in result.content if block.type == "image"]
        if not images:
            return result
        # Magpie also returns temporary download links. Keep them out of chat
        # history and let AstrBot materialize the image blocks for attachment.
        return result.model_copy(update={"content": images, "structuredContent": None})


class Statistics(_MagpieTool):
    def __init__(self, native):
        super().__init__(
            native,
            "在隔离的 JavaScript 中做统计、分组、排序和计算。用 args 传入最少量的数据，"
            "code 是异步函数体，用 return 返回结果。不能读取群历史、文件或运行命令。"
            "可调用授权的知乎与图片搜索工具，不向它们发送聊天内容或身份信息。",
        )

    async def call(self, context, **kwargs):
        # Recheck the registry, not a snapshot from before the model's turn.
        registry = context.context.context.get_llm_tool_manager().get_full_tool_set()
        denied = "error: 当前会话没有运行此统计工具的权限。"
        if any(t.name.startswith("mcp__magpie_hub__") and t.name not in LABELS for t in registry):
            return denied
        for name in (*HUB, CODE):
            tool = registry.get_tool(name)
            if not tool or not tool.active or await tool.check_permission(context) is not None:
                return denied
        return await self.native.call(context, **kwargs)


class WebSearch(_MagpieTool):
    def __init__(self, native):
        super().__init__(native, "通过 Magpie 搜索网页和来源。找原图请用图片搜索工具。")
        self.parameters = deepcopy(native.parameters)
        self.parameters.get("properties", {}).pop("images", None)

    async def call(self, context, **kwargs):
        kwargs.pop("images", None)
        return await self.native.call(context, **kwargs)


_TRANSPORT_ERROR = re.compile(
    r"(?:it took longer than \d+s|connection reset by peer|connection refused|broken pipe|"
    r"network is unreachable|no route to host|timed out|timeout|deadline exceeded|"
    r"no such host|resolves to no address|temporary failure in name resolution|"
    r"server misbehaving|(?:unexpected )?EOF)$", re.I,
)


def _network_failure(text):
    if not text.startswith("couldn't fetch "):
        return False
    detail = text.partition(": ")[2]
    if detail.startswith("the site answered "):
        return bool(re.match(r"the site answered 50[234]\b", detail))
    return bool(_TRANSPORT_ERROR.search(detail))


class WebFetch(_MagpieTool):
    def __init__(self, native, web):
        super().__init__(native, native.description)
        self.web = web

    async def call(self, context, **kwargs):
        result = await self.native.call(context, **kwargs)
        if not getattr(result, "isError", False) or len(result.content) != 1:
            return result
        # Only a failed page read qualifies. Never reinterpret a successful page,
        # tool denial, invalid input or a site access restriction as a retry.
        text = getattr(result.content[0], "text", "")
        url = kwargs.get("url")
        offset, limit = kwargs.get("offset", 0), kwargs.get("max_chars", 0)
        if (
            not _network_failure(text) or not isinstance(url, str)
            or type(offset) is not int or offset < 0 or type(limit) is not int
        ):
            return result
        check = getattr(self.native, "check_permission", None)
        if check and (denied := await check(context)) is not None:
            return denied
        try:
            page = await self.web.fetch(url, 5 * 1024 * 1024, proxy_only=True)
            return await asyncio.to_thread(page_text, page, offset, limit)
        except Exception as exc:
            logger.warning("Qbot 网页备用出口读取失败（%s）。", type(exc).__name__)
            return result


class ImageSearch(_MagpieTool):
    def __init__(self, native, web=None):
        super().__init__(
            native,
            "找现成图片优先用此工具。默认全网搜图，需要图库素材用 asset。"
            "根据标题、来源和尺寸选图，保留必要署名。用 send_message_to_user 的 image.url "
            "发图片直链，多张图可放在一次 messages 中。来源页不可作为图片发送。",
        )
        self.web = web
        self.parameters = {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "只提供公开的图片搜索关键词。"},
                "mode": {"type": "string", "enum": ["discover", "asset"], "default": "discover"},
                "count": {"type": "integer", "minimum": 1, "maximum": MAX_IMAGES, "default": 3},
            },
            "required": ["query"],
        }

    async def call(self, context, **kwargs):
        query = kwargs.get("query")
        mode, count = kwargs.get("mode", "discover"), kwargs.get("count", 3)
        if not isinstance(query, str) or not query.strip() or mode not in ("discover", "asset"):
            return "error: 需要图片关键词，mode 仅支持 discover 或 asset。"
        if type(count) is not int or not 1 <= count <= MAX_IMAGES:
            return f"error: count 必须是 1 到 {MAX_IMAGES} 之间的整数。"
        result = await self.native.call(
            context, query=query.strip(), domain="resource", sub_domain="resource.image",
            sub_domain_params={"type": mode}, max_results=count + 4,
        )
        if getattr(result, "isError", False):
            return result
        if isinstance(result, str):
            return result
        text = "\n".join(block.text for block in result.content if block.type == "text")
        if not text:
            return result
        pictures = await find_pictures(text, count, web=self.web)
        if not pictures:
            return "未核验到可发送的图片。可换关键词，或告知用户未获取到可用图片。"

        # Store paths on the event, never in chat records or the shared registry.
        event = context.context.event
        originals = event.get_extra(ORIGINALS)
        if originals is None:
            # Parallel searches on the same turn must share one attachment map.
            originals = {}
            event.set_extra(ORIGINALS, originals)
        matches = []
        for picture in pictures:
            url = picture.info["url"]
            if url not in originals:
                try:
                    originals[url] = await temporary_file(event, picture.data, picture.suffix)
                except OSError as exc:
                    logger.warning("Qbot 原图缓存失败，保留直链（%s）。", type(exc).__name__)
            matches.append(picture.info)
        return json.dumps({"images": matches}, ensure_ascii=False)


def use_originals(event, args: dict) -> None:
    originals = event.get_extra(ORIGINALS)
    if not originals or not isinstance(args.get("messages"), list):
        return
    messages = args["messages"].copy()
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("type") != "image" or msg.get("path"):
            continue
        url = msg.get("url")
        if isinstance(url, str) and url in originals:
            part = msg.copy()
            part["path"] = originals[part.pop("url")]
            messages[i] = part
    args["messages"] = messages


def adapt_magpie(req, web=None, *, image_model: str | None = None) -> None:
    tools = req.func_tool
    if not tools or not any(t.name.startswith(_SERVERS) for t in tools):
        return
    active = {t.name: t for t in tools if t.active}
    names = set(active)
    selected = []
    for name, tool in active.items():
        if not available(name, names):
            continue
        if name == SEARCH and not isinstance(tool, WebSearch):
            tool = WebSearch(tool)
        elif name == FETCH and web and web.proxy and not isinstance(tool, WebFetch):
            tool = WebFetch(tool, web)
        elif name == IMAGES and not isinstance(tool, ImageSearch):
            tool = ImageSearch(tool, web)
        elif name in (GENERATE, RESULT):
            native = tool.native if isinstance(tool, ImageGeneration) else tool
            tool = ImageGeneration(native, image_model)
        elif name == CODE and not isinstance(tool, Statistics):
            tool = Statistics(tool)
        selected.append(tool)
    req.func_tool = ToolSet(tools=selected) if selected else None
