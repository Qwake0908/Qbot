"""Command help, session capabilities and image model selection."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from astrbot.api import FunctionTool
from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType

from ..chat import magpie
from ..chat.effort import ChatModel
from ..chat.image_models import ImageModels, image_label, preference_key
from ..menus import TEXT_LIMIT, Group, Menu, Row, text_requested
from ..permissions import Action, Permissions, Role
from ..qq.themes import PLATFORMS, destination
from ..roles.persona import Persona, resolve_role, role_label
from ..roles.state import READ, SAVE, state_tools

if TYPE_CHECKING:
    from ...main import QbotPlugin


def help_menu(event: AstrMessageEvent, permissions: Permissions) -> Menu | str:
    rank = permissions.role(event)
    if rank is None:
        return "无法核验当前账号的身份。"
    args = event.get_message_str().split()[1:]
    plain = text_requested(args)
    group = event.get_message_type() == MessageType.GROUP_MESSAGE
    scope = f"{rank.value} · {'群聊' if group else '私聊'}"
    editable = permissions.can_adjust_chat(event)
    common = [
        Row("/状态", "角色、模型与工具", "[页码]"),
        Row("/权限", "我的用户等级"),
        Row("/sid", "会话与身份标识"),
    ]
    roles = [Row("/角色列表", "查看可用角色", "[页码]"), Row("/当前角色", "查看生效角色")]
    settings, management = [], []
    if permissions.can_clear_context(event):
        common.append(Row("/clear", "清空上下文"))
    if permissions.can_switch_role(event):
        roles.append(Row("/切换角色", "切换或恢复默认", "标识 [开场编号]"))
    if permissions.can_manage_tavern(event):
        roles.append(Row("/酒馆", "剧情、预设与记忆"))
    if editable:
        settings.extend([
            Row("/model", "聊天模型", "[序号]"),
            Row("/effort", "思考等级", "[档位]"),
        ])
    settings.append(Row("/生图模型", "选择生图模型" if editable else "查看可用模型", "[序号或名称]" if editable else ""))
    if event.get_platform_name() in PLATFORMS:
        settings.append(Row("/长图样式", "长文排版", "[名称或默认]" if editable else ""))
    if rank.allows(Action.CONFIGURE_BOT):
        management.append(Row("/provider", "模型提供商"))
    if rank.allows(Action.MANAGE_ADVANCED_USERS):
        target = "@成员" if group else "UID"
        management.extend([
            Row("/高级用户列表", "查看人数" if group else "查看名单", "" if group else "[页码]"),
            Row("/添加高级用户", "授予高级权限", target),
            Row("/移除高级用户", "撤销高级权限", target),
        ])
    if permissions.can_develop(event):
        management.append(Row("/codex 帮助", "开发任务"))

    # Compact enough for adapters with a 200-character text limit.
    lines = [f"Qbot · {scope}", "/帮助 指令  /状态 配置", "/权限  /sid 会话"]
    lines.extend(f"{row.key} {row.description}" for row in common[3:])
    lines.append("  ".join([roles[0].usage, *(r.key for r in roles[1:])]))
    lines.extend(r.usage for r in settings + management)
    text = "\n".join(lines)
    if plain:
        return text
    return Menu(
        "Qbot 指令", scope,
        [Group("会话", common), Group("角色", roles), Group("设置", settings),
         Group("管理", management)],
        text, tip="[ ] 内为可选参数，发送时去掉括号。文字版用 /帮助 文字",
    )


_LABELS = {
    **magpie.LABELS,
    "mcp__zhihu__global_search": "知乎全网搜索",
    "mcp__zhihu__hot_list": "知乎热榜",
    "mcp__zhihu__zhihu_search": "知乎站内搜索",
    "mcp__zhihu__zhida": "知乎直答",
    "future_task": "定时任务",
    "get_group_message_history": "群历史检索",
    "send_message_to_user": "发送消息",
    "astr_kb_search": "知识库检索",
    "qbot_read_resource": "角色资料",
    READ: "读取存档",
    SAVE: "保存存档",
}


def _selected(tool, selection: list | None) -> bool:
    if selection is None or tool.name in selection:
        return True
    # AstrBot also stores qualified selections grouped by MCP server or plugin.
    ref = tool.resource_ref
    return any(
        isinstance(item, dict)
        and item.get("kind") == "tool"
        and item.get("source") == ref.source
        and item.get("source_id") == ref.source_id
        and "items" in item
        and (item["items"] is None or ref.name in item["items"])
        for item in selection
    )


def _supports_tools(model: ChatModel) -> bool:
    modalities = model.provider.provider_config.get("modalities")
    return not isinstance(modalities, list) or not modalities or "tool_use" in modalities


async def _registered(
    plugin: QbotPlugin, event: AstrMessageEvent, role: Persona | None, config: dict,
    *, only: str | None = None,
) -> dict[str, FunctionTool]:
    context = plugin.context
    selection = None
    # Qbot's blank Skill profiles cannot override the native tool list.
    if not plugin.config.get("skill_profiles"):
        persona = config.get("agent", {}).get("config", {}).get("persona", {})
        if persona_id := persona.get("persona_id"):
            profile = context.persona_manager.get_persona_v3_by_id(persona_id)
            if profile:
                selection = profile.get("tools")
    owners = {p.module_path: p for p in context.get_all_stars() if p.module_path}
    caller = AgentContextWrapper(context=AstrAgentContext(context=context, event=event))
    tools = {}
    for tool in context.get_llm_tool_manager().get_full_tool_set().tools:
        if only and tool.name != only:
            continue
        if not tool.active or (role and not role.allows_tool(tool.name)):
            continue
        owner = owners.get(tool.handler_module_path)
        if owner and not owner.activated:
            continue
        if (
            owner and not owner.reserved
            and event.plugins_name is not None
            and owner.name not in event.plugins_name
        ):
            continue
        if _selected(tool, selection) and await tool.check_permission(caller) is None:
            tools[tool.name] = tool
    active = set(tools)
    return {name: tools[name] for name in sorted(active) if magpie.available(name, active)}


async def image_model_text(event: AstrMessageEvent, plugin: QbotPlugin) -> str:
    permissions = plugin.permissions
    key = preference_key(event)
    audience = permissions.audience(event)
    if not key or not (audience.group or audience.user):
        return "无法核验当前会话。"
    scope = "本群" if audience.group else "本私聊"
    sender = event.get_sender_id()
    args = event.get_message_str().split(maxsplit=1)
    value = args[1].strip() if len(args) == 2 else ""
    editable = permissions.can_adjust_chat(event)
    if value and not editable:
        return "仅高级用户和管理员可修改生图模型。"
    if value.casefold() in ("默认", "default"):
        await plugin.delete_kv_data(key)
        return f"{scope}生图已恢复跟随 Magpie 默认模型。"

    role = await plugin._persona(event)
    config = plugin.context.get_config(umo=event.unified_msg_origin)
    if not config.get("provider_settings", {}).get("enable", True):
        return "当前会话未启用模型。"
    model = await plugin.effort.current(event, role)
    if not model or not _supports_tools(model):
        return "当前聊天模型不支持生图工具。"
    tools = await _registered(plugin, event, role, config, only=magpie.GENERATE)
    catalog = ImageModels.from_tool(tools.get(magpie.GENERATE))
    saved = None if value else await catalog.saved(plugin, event)
    if (
        key != preference_key(event)
        or sender != event.get_sender_id()
        or audience != permissions.audience(event)
        or editable != permissions.can_adjust_chat(event)
    ):
        return "会话或权限已变化，请重新操作。"
    if not catalog.choices:
        return "当前会话没有可选的生图模型。"
    if not value:
        return catalog.menu(saved, editable)
    selected = catalog.select(value)
    if selected is None:
        return "未修改。请用 /生图模型 查看序号和名称，或用 /生图模型 默认 恢复默认。"
    await plugin.put_kv_data(key, selected)
    return f"{scope}默认使用 {image_label(selected)} 生图。单次指定其他模型不会更改此设置。"


async def _tools(
    plugin: QbotPlugin,
    event: AstrMessageEvent,
    role: Persona | None,
    model: ChatModel,
    rank: Role,
    config: dict,
) -> tuple[list[str], FunctionTool | None]:
    if not _supports_tools(model):
        return [], None
    settings = config.get("provider_settings", {})
    group = event.get_message_type() == MessageType.GROUP_MESSAGE
    names = []
    if settings.get("proactive_capability", {}).get("add_cron_tools", True):
        names.append("future_task")
    if event.platform_meta.support_proactive_message:
        names.append("send_message_to_user")
    if group and config.get("provider_ltm_settings", {}).get("group_message_history_enable"):
        names.append("get_group_message_history")
    if config.get("kb_agentic_mode"):
        names.append("astr_kb_search")
    if settings.get("web_search"):
        source = settings.get("websearch_provider", "tavily")
        names.append("web_search_" + ("baidu" if source == "baidu_ai_search" else source))
    if role:
        if role.resources:
            names.append("qbot_read_resource")
        names.extend(state_tools(event, role))
        names = [name for name in names if role.allows_tool(name)]

    labels = []
    for name in names:
        if (
            name == "future_task"
            and not group
            and not rank.allows(Action.CREATE_PRIVATE_TASK)
        ):
            labels.append("定时任务（不可新建）")
        elif name.startswith("web_search_"):
            labels.append("网页搜索")
        else:
            labels.append(_LABELS[name])
    registered = {}
    try:
        registered = await _registered(plugin, event, role, config)
    except Exception as exc:
        plugin.logger.warning("Qbot 工具权限查询失败（%s）。", type(exc).__name__)
        labels.append("扩展工具暂无法核验")
    else:
        for name in registered:
            if re.fullmatch(r"[\w.:-]{1,128}", name):
                labels.append(_LABELS.get(name, name))
    return list(dict.fromkeys(labels)), registered.get(magpie.GENERATE)


def _pages(lines: list[str], tools: list[str]) -> list[str]:
    # Leave room for the next-page command even with long model IDs.
    limit = TEXT_LIMIT - 20
    pages = [""]
    for line in lines:
        if len(line) > limit:
            line = line[:limit - 1] + "…"
        if len(pages[-1]) + 1 + len(line) > limit and pages[-1]:
            pages.append("")
        pages[-1] += ("\n" if pages[-1] else "") + line
    prefix = "\n可用工具 "
    for label in tools or ["无"]:
        if len(pages[-1]) + len(prefix) + len(label) > limit:
            pages.append("可用工具 " + label)
        else:
            pages[-1] += prefix + label
        prefix = "、"
    return pages


async def status_menu(event: AstrMessageEvent, plugin: QbotPlugin) -> Menu | str:
    args = event.get_message_str().split()[1:]
    plain = text_requested(args)
    if args and (len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", args[0])):
        return "用法 /状态 [页码]"
    permissions = plugin.permissions
    rank = permissions.role(event)
    if rank is None:
        return "无法核验当前账号的身份。"
    origin = event.unified_msg_origin
    sender = event.get_sender_id()
    audience = permissions.audience(event)
    role = await plugin._persona(event)
    label = role_label(role) if role else "不可用"
    lines = ["角色 " + (label if len(label) <= 68 else label[:67] + "…")]
    if role and role.qq_reply_policy and event.get_platform_name() in PLATFORMS:
        theme = await plugin.qq_replies.themes.effective(destination(event))
        lines.append("长图样式 " + theme)
    try:
        config = plugin.context.get_config(umo=origin)
        enabled = config.get("provider_settings", {}).get("enable", True)
        model = await plugin.effort.current(event, role) if enabled else None
    except Exception as exc:
        plugin.logger.warning("Qbot 模型查询失败（%s）。", type(exc).__name__)
        model = None
    tools = []
    if model:
        level = await plugin.effort.level(event, model)
        name = model.label()
        if not name or not name.isprintable():
            name = "未知"
        if len(name) > 50:
            name = name[:49] + "…"
        lines.extend([f"模型 {name}", f"思考等级 {level or '由模型决定'}"])
        extra = model.provider.provider_config.get("custom_extra_body") or {}
        if isinstance(extra.get("web_search_options"), dict):
            lines.append("模型联网搜索 已开启")
        tools, generate = await _tools(plugin, event, role, model, rank, config)
        catalog = ImageModels.from_tool(generate)
        if catalog.choices:
            saved = await catalog.saved(plugin, event)
            lines.append("生图模型 " + catalog.summary(saved))
    else:
        lines.extend(["模型 不可用", "思考等级 暂无法确认"])
    if (
        origin != event.unified_msg_origin
        or sender != event.get_sender_id()
        or rank != permissions.role(event)
        or audience != permissions.audience(event)
    ):
        return "会话或权限已变化，请重新查询。"
    pages = _pages(lines, tools)
    page = int(args[0]) if args else 1
    if not 1 <= page <= len(pages):
        return f"状态共 {len(pages)} 页。"
    text = pages[page - 1]
    fields = []
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        fields.append(Row(key, value))
    if page < len(pages):
        text += f"\n下一页 /状态 {page + 1}"
        fields.append(Row(f"/状态 {page + 1}", "下一页"))
    if plain:
        return text

    async def check(current):
        if role is not None:
            selected = await plugin.roles.selected(current)
            if role != await asyncio.to_thread(
                resolve_role, plugin.data_dir, selected, audience=plugin.permissions.audience(current)
            ):
                raise PermissionError

    return Menu(
        "会话状态", f"{rank.value} · {page}/{len(pages)}", [Group("", fields)], text,
        check=check, tip="文字版  /状态 文字",
    )
