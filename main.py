"""Qbot's public AstrBot entry point."""

import asyncio
import sys
from weakref import WeakKeyDictionary, ref

from astrbot.api import AstrBotConfig, FunctionTool, ToolSet
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.platform import MessageType
from astrbot.api.provider import LLMResponse, Provider, ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from .qbot.chat.attachments import DeliveryTool, adapt_delivery, stage_reply
from .qbot.chat.effort import ChatEffort
from .qbot.chat.errors import decorate_error, prepare_error_reply, set_error_reply
from .qbot.chat.magpie import adapt_magpie, image_preference, use_originals
from .qbot.chat.models import handle_model
from .qbot.chat.tasks import PrivateTaskTool
from .qbot.chat.web import PublicWeb
from .qbot.commands import roles
from .qbot.commands.codex import handle_codex
from .qbot.commands.info import help_menu, image_model_text, status_menu
from .qbot.commands.tavern import ALIASES, handle_tavern
from .qbot.commands.users import handle_command
from .qbot.context.commands import CommandIndex
from .qbot.context.history import wrap_history
from .qbot.context.images import limit_history_images
from .qbot.menus.delivery import MenuReplies
from .qbot.permissions import Permissions
from .qbot.qq.card import CardRenderer
from .qbot.qq.policy import GUIDE
from .qbot.qq.replies import PLATFORMS, QQReplies
from .qbot.qq.scenes import QQGroupScenes
from .qbot.qq.waiting import QQWaiting
from .qbot.roles.conversations import RoleChats
from .qbot.roles.persona import Persona, resolve_role, role_label
from .qbot.roles.sessions import RoleSessions
from .qbot.roles.skills import select_skills
from .qbot.roles.state import attach_state, clear_saved_data
from .qbot.roles.tools import RoleRequest, role_tools
from .qbot.tavern.prompt import clear_inserts
from .qbot.tavern.runtime import Tavern

CHAT_PLATFORMS = (*PLATFORMS, "telegram")


def _plain_reply(event: AstrMessageEvent, text: str) -> MessageEventResult:
    return event.plain_result(text).use_t2i(False).use_markdown(False)


class QbotPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config if config is not None else {}
        self.permissions = Permissions(self.config)
        self.command_index = CommandIndex(self)
        self.effort = ChatEffort(self, self.permissions)
        self.roles = RoleSessions(self, self.permissions)
        self.chats = RoleChats(self)
        self.tavern = Tavern(self)
        self._personas: WeakKeyDictionary[AstrMessageEvent, Persona | None] = (
            WeakKeyDictionary()
        )
        self.qq_waiting = QQWaiting()
        self.web = PublicWeb(self.config.get("web_fallback_proxy", ""))
        self.renderer = CardRenderer(self.web)
        self.menus = MenuReplies(self, self.renderer)
        self.qq_replies = QQReplies(self, self.config.get("qq_card_theme"), renderer=self.renderer)
        self.scenes = QQGroupScenes(self, self.config.get("excluded_qq_groups", []))

    async def terminate(self) -> None:
        await self.tavern.jobs.close()
        await self.qq_waiting.close()
        await self.renderer.close()

    async def initialize(self) -> None:
        self.data_dir = StarTools.get_data_dir("astrbot_plugin_qbot")
        await self.scenes.restore()

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=sys.maxsize - 3)
    async def mark_group_command(self, event: AstrMessageEvent) -> None:
        """AstrBot persists the incoming group message at maxsize - 2."""
        if self.config.get("exclude_commands_from_context", True):
            try:
                await self.command_index.remember(event)
            except Exception as exc:
                self.logger.warning("无法记录群指令标记（%s）", type(exc).__name__)

    @filter.on_decorating_result(priority=-110)
    async def mark_command_reply(self, event: AstrMessageEvent) -> None:
        if self.config.get("exclude_commands_from_context", True):
            self.command_index.remember_reply(event)
        await self.menus.decorate(event)

    @filter.on_llm_request(priority=-105)
    async def filter_command_context(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """Apply per-request limits after role and quote preparation."""
        if event.get_platform_name() in CHAT_PLATFORMS:
            prepare_error_reply(event)
            limit_history_images(req)
        model = await image_preference(self, event, req)
        adapt_magpie(req, self.web, image_model=model)
        adapt_delivery(req, self.web, self._format_message)
        if self.config.get("exclude_commands_from_context", True):
            wrap_history(event, req, self.command_index)
            self.command_index.filter_quotes(event, req)

    @filter.on_platform_loaded()
    async def restore_qq_groups(self) -> None:
        await self.scenes.restore()

    @filter.platform_adapter_type(
        filter.PlatformAdapterType.QQOFFICIAL
        | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK
    )
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=100)
    async def remember_qq_group(self, event: AstrMessageEvent) -> None:
        """Observe incoming groups without sending a reply or requesting a model."""
        await self.scenes.observe(event)

    async def _permission_reply(
        self, event: AstrMessageEvent, command: str
    ) -> MessageEventResult:
        # AstrBot 4.30.5 runs the default agent only when event.call_llm is false.
        event.should_call_llm(True)
        try:
            text = await handle_command(event, self.permissions, command)
        except Exception as exc:
            self.logger.error("Qbot 权限指令处理失败（%s）。", type(exc).__name__)
            text = "权限操作失败，请检查插件配置并重新查询名单。"
        return _plain_reply(event, text)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("codex")
    async def codex_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """QQ 管理员私聊管理 Qbot 开发任务。"""
        event.should_call_llm(True)
        try:
            text = await handle_codex(event, self.permissions, self.data_dir)
        except Exception as exc:
            self.logger.error("Qbot 开发服务请求异常（%s）。", type(exc).__name__)
            text = "开发请求未确认，请先用 /codex 状态 查询。"
        return _plain_reply(event, text)

    @filter.command("reset", alias={"clear"})
    async def reset_context(self, event: AstrMessageEvent) -> MessageEventResult | None:
        """清空当前对话上下文。共享群聊仅限高级用户和管理员。"""
        event.should_call_llm(True)
        try:
            if not self.permissions.can_clear_context(event):
                return _plain_reply(event, "无法清空上下文。共享群聊仅限高级用户和管理员。")
            if len(event.get_message_str().split()) != 1:
                return _plain_reply(event, "请单独发送 /clear 或 /reset，不带参数。")
            builtin = self.context.get_registered_star("builtin_commands")
            if not (builtin and builtin.reserved and builtin.activated and builtin.star_cls):
                return _plain_reply(event, "AstrBot 内置指令不可用，未清空上下文。")
            # During installation both plugins may still match /reset. Let AstrBot
            # handle it once until the duplicate command is disabled in the panel.
            matched = event.get_extra("handlers_parsed_params", {})
            if any(name in matched for name in builtin.star_handler_full_names):
                return None
            await builtin.star_cls.reset(event)
            result = event.get_result()
            if result is not None:
                return result.use_t2i(False).use_markdown(False)
        except Exception as exc:
            self.logger.error("Qbot 清空上下文失败（%s）。", type(exc).__name__)
        return _plain_reply(event, "无法确认上下文是否已清空，请稍后再试。")

    @filter.command("model")
    async def model_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """高级用户和管理员可查看或切换当前会话的聊天模型。"""
        return await self._chat_setting_reply(event, "model")

    @filter.command("effort")
    async def effort_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """高级用户和管理员可查看、设置或重置当前会话的思考等级。"""
        return await self._chat_setting_reply(event, "effort")

    async def _chat_setting_reply(
        self, event: AstrMessageEvent, command: str
    ) -> MessageEventResult:
        event.should_call_llm(True)
        try:
            if not self.permissions.can_adjust_chat(event):
                text = f"仅高级用户和管理员可使用 /{command}。"
            else:
                origin = event.unified_msg_origin
                sender = event.get_sender_id()
                role = await self._persona(event)
                if (
                    event.unified_msg_origin != origin
                    or event.get_sender_id() != sender
                    or not self.permissions.can_adjust_chat(event)
                ):
                    text = "会话或权限已变化，请重新操作。"
                elif command == "model":
                    text = await handle_model(self.context, event, role)
                else:
                    text = await self.effort.command(event, role)
        except Exception as exc:
            self.logger.error("Qbot /%s 操作失败（%s）。", command, type(exc).__name__)
            text = f"无法确认操作结果，请稍后用 /{command} 查询。"
        return _plain_reply(event, text)

    @filter.on_llm_request(priority=-110)
    async def apply_effort(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """Use the final model after role selection, without changing shared settings."""
        try:
            await self.effort.apply(event, req)
        except Exception as exc:
            self.logger.warning("Qbot 未应用思考等级（%s）。", type(exc).__name__)

    @filter.command("生图模型")
    async def image_model_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """查看当前生图模型，高级用户和管理员可修改或恢复默认。"""
        event.should_call_llm(True)
        try:
            async with asyncio.timeout(5):
                text = await image_model_text(event, self)
        except Exception as exc:
            self.logger.warning("Qbot 生图模型操作失败（%s）。", type(exc).__name__)
            text = "无法确认生图设置，请稍后用 /生图模型 查询。"
        return _plain_reply(event, text)

    @filter.command("长图样式")
    async def card_theme_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """查询 QQ 长图样式，高级用户和管理员可修改当前群或私聊的样式。"""
        event.should_call_llm(True)
        try:
            text = await self.qq_replies.themes.command(event, self.permissions)
        except Exception as exc:
            self.logger.warning("Qbot 长图样式操作失败（%s）。", type(exc).__name__)
            text = "无法确认长图样式，请稍后用 /长图样式 查询。"
        return _plain_reply(event, text)

    @filter.command("帮助", alias={"qhelp"})
    async def show_help(self, event: AstrMessageEvent) -> MessageEventResult:
        """按当前用户权限和会话类型列出可用指令。"""
        event.should_call_llm(True)
        return self.menus.reply(event, help_menu(event, self.permissions))

    @filter.command("状态", alias={"qstatus"})
    async def show_status(self, event: AstrMessageEvent) -> MessageEventResult:
        """查询本会话的角色、模型、思考等级和工具。"""
        event.should_call_llm(True)
        try:
            async with asyncio.timeout(5):
                text = await status_menu(event, self)
        except Exception as exc:
            self.logger.warning("Qbot 状态查询失败（%s）。", type(exc).__name__)
            text = "暂时无法读取当前会话状态，请稍后重试。"
        return self.menus.reply(event, text)

    @filter.command("权限")
    async def show_permissions(self, event: AstrMessageEvent) -> MessageEventResult:
        """查询自己的 Qbot 权限等级。"""
        return await self._permission_reply(event, "权限")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("高级用户列表")
    async def list_advanced_users(self, event: AstrMessageEvent) -> MessageEventResult:
        """私聊查看当前平台的高级用户，可指定页码。"""
        return await self._permission_reply(event, "高级用户列表")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("添加高级用户")
    async def add_advanced_user(self, event: AstrMessageEvent) -> MessageEventResult:
        """群聊 @ 一位成员或私聊指定 UID，添加高级用户。"""
        return await self._permission_reply(event, "添加高级用户")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("移除高级用户")
    async def remove_advanced_user(self, event: AstrMessageEvent) -> MessageEventResult:
        """群聊 @ 一位成员或私聊指定 UID，移除高级用户。"""
        return await self._permission_reply(event, "移除高级用户")

    def _check_provider(self, role: Persona) -> None:
        if role.provider and not isinstance(
            self.context.get_provider_by_id(role.provider), Provider
        ):
            raise ValueError("Unavailable role provider")

    @filter.command("角色列表")
    async def list_roles(self, event: AstrMessageEvent) -> MessageEventResult:
        """查看当前会话可见的角色，可指定页码。"""
        event.should_call_llm(True)
        return self.menus.reply(event, await roles.list_roles(event, self))

    @filter.command("酒馆", alias=ALIASES)
    async def tavern_command(self, event: AstrMessageEvent) -> MessageEventResult:
        """管理本局剧情、记忆、预设和资料。"""
        event.should_call_llm(True)
        return self.menus.reply(event, await handle_tavern(event, self))

    @filter.regex(r"^@记住\s*[:：]")
    async def inline_memory(self, event: AstrMessageEvent) -> MessageEventResult | None:
        """在酒馆对话中显式添加一条记忆。"""
        if not self.permissions.can_manage_tavern(event):
            return None
        role = await self._persona(event)
        if not role or not role.tavern:
            return None
        return await self.tavern_command(event)

    @filter.command("当前角色")
    async def current_role(self, event: AstrMessageEvent) -> MessageEventResult:
        """查看本次实际生效的角色。"""
        event.should_call_llm(True)
        role = await self._persona(event)
        text = f"当前角色为 {role_label(role)}。" if role else "当前会话暂无可用角色。"
        return _plain_reply(event, text)

    @filter.command("切换角色")
    async def switch_role(self, event: AstrMessageEvent) -> MessageEventResult:
        """切换角色或恢复默认角色。V3 角色后加开场编号可另开对话。"""
        event.should_call_llm(True)
        text = await roles.switch_role(event, self)
        return _plain_reply(event, text)

    @filter.on_llm_request()
    async def guard_private_tasks(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Replace only the current request's native scheduling tool."""
        tools = req.func_tool
        if not tools:
            return
        try:
            if event.get_message_type() != MessageType.FRIEND_MESSAGE:
                return
            native = tools.get_tool("future_task")
            if not native or not native.active or isinstance(native, PrivateTaskTool):
                return

            scoped = ToolSet(tools=list(tools))
            scoped.add_tool(PrivateTaskTool(native, self.permissions))
            req.func_tool = scoped
        except Exception:
            # AstrBot logs hook exceptions and otherwise continues with the old tools.
            req.func_tool = None
            event.stop_event()
            self.logger.error("Qbot 私聊任务权限检查初始化失败，已停止本次请求。")

    async def _persona(self, event: AstrMessageEvent) -> Persona | None:
        # Keep the same role across all hooks without putting private text in event extras.
        if event in self._personas:
            return self._personas[event]
        try:
            selected = await self.roles.selected(event)
            role = await asyncio.to_thread(
                resolve_role,
                self.data_dir,
                selected,
                audience=self.permissions.audience(event),
            )
            if selected and role.role_id != selected:
                event.set_extra("_qbot_role_fallback", True)
        except (OSError, ValueError, RecursionError):
            # Parsing exceptions can contain private paths or source lines.
            self.logger.warning("Qbot 人设读取失败，本次请求保留原有提示词。")
            role = None
        except Exception as exc:
            self.logger.error("Qbot 会话角色读取失败（%s）。", type(exc).__name__)
            role = None
        if role is not None and role.qq_reply_policy is None:
            self.logger.warning(
                "Qbot 角色的 settings.toml 无效或不可读，本次关闭 QQ 回复限制和长图。"
            )
        return self._personas.setdefault(event, role)

    async def _policy_enabled(self, event: AstrMessageEvent) -> bool:
        role = await self._persona(event)
        return role is not None and role.qq_reply_policy is True

    @filter.on_llm_request(priority=-100)
    async def inject_persona(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Apply the deployment's role without replacing framework instructions."""
        clear_saved_data(req)
        clear_inserts(req)
        previous = getattr(req, "_qbot_prompt", "")
        if previous:
            req.system_prompt = (req.system_prompt or "").replace(previous, "", 1)
            req._qbot_prompt = ""
        role = await self._persona(event)
        try:
            if not await self.chats.matches(event, role, req.conversation):
                event.stop_event()
                self.logger.warning("Qbot 角色与当前对话不匹配，已停止请求。")
                return
            if not role:
                return
            prompt = role.prompt
            if role.tavern:
                prompt = await self.tavern.prepare(event, role, req)
        except Exception as exc:
            event.stop_event()
            self.logger.error("Qbot 无法确认角色上下文，已停止请求（%s）。", type(exc).__name__)
            return

        request = RoleRequest(ref(event), role, self.roles, self.data_dir)
        if role.provider or role.model:
            req.model = role.model
        req.func_tool = role_tools(req.func_tool, request)
        block = f"<qbot_persona>\n{prompt}\n</qbot_persona>"
        try:
            guide = await attach_state(req, request)
        except Exception as exc:
            self.logger.warning(
                "Qbot 角色存档加载失败（%s），本次不提供存档工具。", type(exc).__name__
            )
            guide = "角色存档暂不可用，不要声称已读取或保存。"
        if guide:
            block += "\n\n" + guide
        current = req.system_prompt or ""
        if block not in current:
            req._qbot_prompt = ("\n\n" if current else "") + block
            req.system_prompt = current + req._qbot_prompt

    async def _prepare_qq_reply(self, event: AstrMessageEvent) -> bool:
        if event.get_platform_name() not in PLATFORMS:
            return False
        if not await self._policy_enabled(event):
            return False
        event.set_extra("enable_streaming", False)
        event.set_extra("enable_reasoning", False)
        return True

    @filter.on_waiting_llm_request()
    async def prepare_qq_reply(self, event: AstrMessageEvent) -> None:
        """Select the conversation, skills and provider before AstrBot reads history."""
        if event.get_platform_name() in CHAT_PLATFORMS:
            prepare_error_reply(event)
        try:
            async with self.roles.lock(event):
                role = await self._persona(event)
                await self.chats.route(event, role)
                await self.tavern.before_history(event, role)
        except Exception as exc:
            event.stop_event()
            self.logger.error("Qbot 无法隔离角色对话，已停止请求（%s）。", type(exc).__name__)
            return
        profiles = self.config.get("skill_profiles", [])
        if profiles:
            try:
                selected = select_skills(
                    self.context, event, role.role_id if role else "", profiles
                )
            except Exception as exc:
                # Skipping selection would expose all skills on a persona-less bot.
                event.stop_event()
                self.logger.error("Qbot 无法隔离 Skill，已停止请求（%s）。", type(exc).__name__)
                return
            if not selected:
                self.logger.warning("Qbot 角色的 Skill 清单不可用，本轮使用空清单。")
        if role and role.provider:
            try:
                self._check_provider(role)
            except Exception:
                event.stop_event()
                self.logger.error("Qbot 当前角色指定的模型提供商不可用。")
                return
            event.set_extra("selected_provider", role.provider)
            event.set_extra("selected_model", None)
        await self._prepare_qq_reply(event)

    @filter.on_llm_request()
    async def guide_qq_reply(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if not await self._prepare_qq_reply(event):
            return
        current = req.system_prompt or ""
        if GUIDE not in current:
            req.system_prompt = f"{current}\n\n{GUIDE}" if current else GUIDE

    @filter.on_llm_response()
    async def collect_qq_images(self, event: AstrMessageEvent, response: LLMResponse) -> None:
        """Keep model image parts available until the final QQ reply is rendered."""
        if event.get_platform_name() in PLATFORMS and await self._policy_enabled(event):
            self.qq_replies.collect_images(event, response)

    @filter.on_agent_begin()
    async def start_qq_wait(self, event: AstrMessageEvent, run_context) -> None:
        self.qq_waiting.begin(event)

    @filter.on_agent_done()
    async def finish_qq_wait(self, event: AstrMessageEvent, run_context, response) -> None:
        if run_context.run_end_reason == "error" and event.get_platform_name() in CHAT_PLATFORMS:
            set_error_reply(event, run_context.run_error)
        await self.qq_waiting.finish(event)
        await self.tavern.finish(event, run_context, response)

    @filter.on_decorating_result(priority=-100)
    async def format_qq_reply(self, event: AstrMessageEvent) -> None:
        """Keep ordinary QQ replies short and render long Markdown locally."""
        if decorate_error(event):
            return
        result = event.get_result()
        if event.get_platform_name() in PLATFORMS:
            await self._decorate_qq(event, result)
        if self.web.proxy and result and result.is_llm_result() and result.chain:
            await stage_reply(event, result, self.web)

    async def _decorate_qq(self, event, result):
        # Keep command output copyable even when AstrBot enables automatic T2I.
        if result and not result.is_llm_result() and (
            result.use_t2i_ is False or event.get_extra("handlers_parsed_params")
        ):
            result.use_t2i(False)
            return
        if await self._policy_enabled(event):
            await self.qq_replies.decorate(event)

    @filter.on_using_llm_tool(priority=-100)
    async def format_qq_tool(
        self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict | None
    ) -> None:
        """Cover native scheduled and proactive messages before delivery."""
        if tool.name != "send_message_to_user" or not tool_args or isinstance(tool, DeliveryTool):
            return
        use_originals(event, tool_args)
        await self._format_message(event, tool_args)

    async def _format_message(self, event, args):
        if await self._policy_enabled(event):
            await self.qq_replies.format_tool(event, args)
