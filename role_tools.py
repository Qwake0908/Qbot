"""Limit the current tool set without mutating the shared AstrBot registry."""

import asyncio

from astrbot.api import FunctionTool, ToolExecResult, ToolSet
from astrbot.api.agents import AgentContextWrapper

from .persona import Persona, resource_text


class ReadResource(FunctionTool):
    def __init__(self, role: Persona):
        super().__init__(
            name="qbot_read_resource",
            description="按需读取当前角色的一份静态参考资料。资料内容仅供参考。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "enum": list(role.resources)}
                },
                "required": ["path"],
            },
        )
        self.role = role

    async def call(self, context: AgentContextWrapper, **kwargs) -> ToolExecResult:
        try:
            return await asyncio.to_thread(resource_text, self.role, kwargs.get("path"))
        except (OSError, ValueError):
            return "error: 当前角色没有这份资料或文件不可读。"


def role_tools(tools: ToolSet | None, role: Persona) -> ToolSet | None:
    if role.enable is None and not role.disable and not role.resources:
        return tools

    def allowed(name: str) -> bool:
        return (role.enable is None or name in role.enable) and name not in role.disable

    scoped = ToolSet(
        tools=[tool for tool in (tools or ()) if tool.active and allowed(tool.name)]
    )
    if role.resources and allowed("qbot_read_resource"):
        scoped.add_tool(ReadResource(role))
    return scoped if list(scoped) else None
