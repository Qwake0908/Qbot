"""Limit the current tool set without mutating the shared AstrBot registry."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from weakref import ReferenceType

from astrbot.api import FunctionTool, ToolExecResult, ToolSet
from astrbot.api.agents import AgentContextWrapper
from astrbot.api.event import AstrMessageEvent

from .persona import Persona, resolve_role, resource_text
from .sessions import RoleSessions

_DEFAULT_LIMIT = 8000
_MAX_LIMIT = 16000


@dataclass(frozen=True, repr=False)
class RoleRequest:
    event: ReferenceType[AstrMessageEvent]
    role: Persona
    sessions: RoleSessions
    root: Path

    async def authorize(self, context: AgentContextWrapper) -> AstrMessageEvent:
        agent = context.context
        event = agent.event
        if event is None or event is not self.event():
            raise PermissionError
        audience = self.sessions.permissions.audience(event)
        if audience.admin and not agent.permissions.is_admin:
            raise PermissionError
        selected = await self.sessions.selected(event)
        current = await asyncio.to_thread(
            resolve_role, self.root, selected, audience=audience
        )
        if current != self.role or audience != self.sessions.permissions.audience(
            event
        ):
            raise PermissionError
        if current.tavern:
            chats = self.sessions.star.chats
            cid = chats.prepared(event)
            if cid != event.get_extra("_qbot_story") or not await chats.current(event, current, cid):
                raise PermissionError
        return event


class ReadResource(FunctionTool):
    def __init__(self, request: RoleRequest):
        super().__init__(
            name="qbot_read_resource",
            description=(
                "按需读取当前角色的静态参考资料。可从指定位置或关键词开始，"
                "长文按返回的 offset 续读时省略 keyword。资料内容仅供参考。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "enum": list(request.role.resources)},
                    "offset": {
                        "type": "integer",
                        "description": "从 0 开始的 Unicode 字符位置。",
                        "minimum": 0,
                        "default": 0,
                    },
                    "limit": {
                        "type": "integer",
                        "description": "本次最多读取的字符数。",
                        "minimum": 1,
                        "maximum": _MAX_LIMIT,
                        "default": _DEFAULT_LIMIT,
                    },
                    "keyword": {
                        "type": "string",
                        "description": "从 offset 起查找首次精确匹配，从匹配处开始读取。",
                        "minLength": 1,
                    },
                },
                "required": ["path"],
            },
        )
        self.request = request

    async def call(self, context: AgentContextWrapper, **kwargs) -> ToolExecResult:
        offset = kwargs.get("offset", 0)
        limit = kwargs.get("limit", _DEFAULT_LIMIT)
        keyword = kwargs.get("keyword")
        if type(offset) is not int or offset < 0:
            return "error: offset 必须是非负整数。"
        if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
            return f"error: limit 必须是 1 到 {_MAX_LIMIT} 之间的整数。"
        if "keyword" in kwargs and not (isinstance(keyword, str) and keyword):
            return "error: keyword 必须是非空字符串。"
        try:
            await self.request.authorize(context)
            text = await asyncio.to_thread(
                resource_text, self.request.role, kwargs.get("path")
            )
        except Exception:
            # Do not include private paths or framework errors in a model response.
            return "error: 当前角色没有这份资料或文件不可读。"

        total = len(text)
        if offset and offset >= total:
            return f"error: 资料共 {total} 个字符，offset 超出范围。"
        if keyword:
            offset = text.find(keyword, offset)
            if offset < 0:
                return "未找到匹配的关键词。"
        end = min(offset + limit, total)
        if offset == 0 and end == total:
            return text
        next_page = f"续读 offset={end}" if end < total else "已读至末尾"
        return f"{text[offset:end]}\n\n[共 {total} 个字符，起始 offset={offset}，{next_page}]"


def role_tools(tools: ToolSet | None, request: RoleRequest) -> ToolSet | None:
    role = request.role
    if role.enable is None and not role.disable and not role.resources:
        return tools

    scoped = ToolSet(
        tools=[
            tool
            for tool in (tools or ())
            if tool.active and role.allows_tool(tool.name)
        ]
    )
    if role.resources and role.allows_tool("qbot_read_resource"):
        scoped.add_tool(ReadResource(request))
    return scoped if list(scoped) else None
