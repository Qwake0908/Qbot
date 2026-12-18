"""Run the native history tool over a request-local view of the current group."""

from types import SimpleNamespace

from astrbot.api import FunctionTool, ToolExecResult, ToolSet
from astrbot.api.agents import AgentContextWrapper
from astrbot.api.platform import MessageType

from .commands import CommandIndex, is_command, registered_commands

HISTORY = "get_group_message_history"


def visible_records(records, marked, names, is_reply):
    for record in records:
        if record.id in marked:
            continue
        content = record.content
        parts = content["message"]
        text = "".join(p["text"] for p in parts if p["type"] == "plain").strip()
        if content["type"] == "user" and is_command(text, names):
            continue
        if content["type"] == "bot" and is_reply(text):
            continue
        kept = []
        for part in parts:
            if part["type"] == "reply":
                quote = part.get("text", "")
                if is_command(quote, names) or is_reply(quote):
                    continue
            kept.append(part)
        if len(kept) == len(parts):
            yield record
        elif kept:
            # Do not modify an ORM record or its nested JSON in place.
            yield record.model_copy(update={"content": {**content, "message": kept}})


class HistoryTool(FunctionTool):
    def __init__(self, native: FunctionTool, index: CommandIndex):
        super().__init__(
            name=native.name,
            description=native.description,
            parameters=native.parameters,
            active=native.active,
            execution_timeout=native.execution_timeout,
        )
        self.native = native
        self.index = index

    async def call(self, context: AgentContextWrapper, **kwargs) -> ToolExecResult:
        event = context.context.event
        services = context.context.context

        async def get(*, platform_id, user_id, page_size):
            if platform_id != event.get_platform_id() or user_id != event.unified_msg_origin:
                raise ValueError("group scope mismatch")
            config = services.get_config(umo=user_id)
            names = registered_commands(event, config)
            records = await services.message_history_manager.get(
                platform_id=platform_id, user_id=user_id, page_size=page_size
            )
            marked = await self.index.retained(event, records)
            return list(
                visible_records(
                    records, marked, names, lambda text: self.index.is_reply(event, text)
                )
            )

        # Expose only the services this tool uses. Keep AstrBot's own session check,
        # sender matching, pagination, keyword filtering and CSV serialization.
        view = SimpleNamespace(
            get_config=services.get_config,
            message_history_manager=SimpleNamespace(get=get),
        )
        scoped = SimpleNamespace(context=SimpleNamespace(context=view, event=event))
        try:
            return await self.native.call(scoped, **kwargs)
        except Exception as exc:
            self.index.plugin.logger.warning("群历史过滤失败（%s）", type(exc).__name__)
            return "error: 本次无法安全读取群历史，请根据已有信息回答。"


def wrap_history(event, req, index: CommandIndex) -> None:
    if event.get_message_type() != MessageType.GROUP_MESSAGE or not req.func_tool:
        return
    native = req.func_tool.get_tool(HISTORY)
    if native and native.active and not isinstance(native, HistoryTool):
        scoped = ToolSet(tools=list(req.func_tool))
        scoped.remove_tool(HISTORY)
        req.func_tool = scoped
        scoped.add_tool(HistoryTool(native, index))
