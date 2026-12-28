"""Run the native history tool over a request-local view of the current group."""

import csv
import io
from copy import deepcopy
from types import SimpleNamespace

from astrbot.api import FunctionTool, ToolExecResult, ToolSet
from astrbot.api.agents import AgentContextWrapper
from astrbot.api.platform import MessageType

from .commands import CommandIndex, is_command, registered_commands

HISTORY = "get_group_message_history"
PREVIEW = 160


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


def _preview(text: str, row_id: int, keyword: str) -> str:
    if len(text) <= PREVIEW:
        return text
    # Keep a literal keyword match visible even near the end of a long reply.
    match = text.casefold().find(keyword.casefold()) if keyword else 0
    start = min(max(0, match - PREVIEW // 3), len(text) - PREVIEW)
    excerpt = text[start:start + PREVIEW]
    return (
        ("…" if start else "") + excerpt
        + ("…" if start + PREVIEW < len(text) else "")
        + f" [全文 message_id={row_id}]"
    )


def _summarize(result: str, seen: set[int], keyword: str) -> str:
    # Paginate and match full text first. A duplicate must not pull an older
    # row into this page, or invalidate the native next_before_id cursor.
    table, marker, footer = result.rpartition("\nhas_more=")
    rows = csv.reader(io.StringIO(table, newline=""), strict=True)
    header = next(rows, None)
    if not marker or header != ["id", "time", "role", "sender", "text"]:
        raise ValueError("unexpected group history format")
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    repeated, delivered = [], set()
    for row in rows:
        if len(row) != 5:
            raise ValueError("invalid group history row")
        row_id = int(row[0])
        if row_id in seen or row_id in delivered:
            repeated.append(row[0])
            continue
        if row[2] == "BOT":
            row[4] = _preview(row[4], row_id, keyword)
        writer.writerow(row)
        delivered.add(row_id)
    seen.update(delivered)
    if repeated:
        footer += "\nalready_returned_ids=" + ",".join(repeated)
    return out.getvalue().rstrip("\n") + marker + footer


class HistoryTool(FunctionTool):
    def __init__(self, native: FunctionTool, index: CommandIndex, event):
        parameters = deepcopy(native.parameters)
        parameters["properties"].update({
            "message_id": {
                "type": "integer", "minimum": 1,
                "description": "单独传此 ID 可读取一条完整原文，包括本轮已返回的消息。",
            },
            "role": {
                "type": "string", "enum": ["user", "bot"],
                "description": "查群友发言可选 user，查机器人旧回复可选 bot。",
            },
        })
        super().__init__(
            name=native.name,
            description=native.description + (
                " 按全文检索，机器人长回答只返回命中附近的预览。"
                "同轮重复记录列在 already_returned_ids，可用 message_id 展开。"
            ),
            parameters=parameters,
            active=native.active,
            execution_timeout=native.execution_timeout,
        )
        self.native = native
        self.index = index
        self.origin = event.unified_msg_origin
        self.seen: set[int] = set()

    async def call(self, context: AgentContextWrapper, **kwargs) -> ToolExecResult:
        event = context.context.event
        services = context.context.context
        if event.unified_msg_origin != self.origin:
            return "error: group scope mismatch"
        row_id = kwargs.pop("message_id", None)
        role = kwargs.pop("role", None)
        if role not in (None, "user", "bot"):
            return "error: role must be user or bot"
        if row_id is not None:
            if type(row_id) is not int or row_id < 1:
                return "error: message_id must be a positive integer"
            kwargs = {"limit": 1}

        async def get(*, platform_id, user_id, page_size):
            if platform_id != event.get_platform_id() or user_id != event.unified_msg_origin:
                raise ValueError("group scope mismatch")
            config = services.get_config(umo=user_id)
            names = registered_commands(event, config)
            records = await services.message_history_manager.get(
                platform_id=platform_id, user_id=user_id, page_size=page_size
            )
            marked = await self.index.retained(event, records)
            visible = visible_records(
                records, marked, names, lambda text: self.index.is_reply(event, text)
            )
            return [
                row for row in visible
                if (row_id is None or row.id == row_id)
                and (role is None or row.content["type"] == role)
            ]

        # Expose only the services this tool uses. Keep AstrBot's own session check,
        # sender matching, pagination, keyword filtering and CSV serialization.
        view = SimpleNamespace(
            get_config=services.get_config,
            message_history_manager=SimpleNamespace(get=get),
        )
        scoped = SimpleNamespace(context=SimpleNamespace(context=view, event=event))
        try:
            result = await self.native.call(scoped, **kwargs)
            if result.startswith("error:") or row_id is not None:
                return result
            return _summarize(result, self.seen, str(kwargs.get("keyword") or ""))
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
        scoped.add_tool(HistoryTool(native, index, event))
