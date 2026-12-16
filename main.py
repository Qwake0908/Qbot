"""Qbot's public AstrBot entry point."""

import asyncio
from weakref import WeakKeyDictionary, ref

from astrbot.api import AstrBotConfig, FunctionTool, ToolSet
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.platform import MessageType
from astrbot.api.provider import Provider, ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from .chat_effort import ChatEffort
from .chat_info import help_text, status_text
from .chat_models import handle_model
from .codex_commands import handle_codex
from .permission_commands import handle_command
from .permissions import Permissions
from .persona import Persona, resolve_role, role_label, visible_roles
from .private_tasks import PrivateTaskTool
from .qq_group_scene import QQGroupScenes
from .qq_replies import PLATFORMS, QQReplies
from .reply_policy import GUIDE
from .role_sessions import RoleSessions
from .role_tools import RoleRequest, role_tools
from .skill_profiles import select_skills
from .state_tools import attach_state, clear_saved_data


class QbotPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config if config is not None else {}
        self.permissions = Permissions(self.config)
        self.effort = ChatEffort(self, self.permissions)
        self.roles = RoleSessions(self, self.permissions)
        self._personas: WeakKeyDictionary[AstrMessageEvent, Persona | None] = (
            WeakKeyDictionary()
        )
        self.qq_replies = QQReplies(context)
        self.scenes = QQGroupScenes(self, self.config.get("excluded_qq_groups", []))

    async def initialize(self) -> None:
        self.data_dir = StarTools.get_data_dir("astrbot_plugin_qbot")
        await self.scenes.restore()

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
        return event.plain_result(text).use_t2i(False).use_markdown(False)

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
        return event.plain_result(text).use_t2i(False).use_markdown(False)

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
        return event.plain_result(text).use_t2i(False).use_markdown(False)

    @filter.on_llm_request(priority=-110)
    async def apply_effort(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """Use the final model after role selection, without changing shared settings."""
        try:
            await self.effort.apply(event, req)
        except Exception as exc:
            self.logger.warning("Qbot 未应用思考等级（%s）。", type(exc).__name__)

    @filter.command("帮助", alias={"qhelp"})
    async def show_help(self, event: AstrMessageEvent) -> MessageEventResult:
        """按当前用户权限和会话类型列出可用指令。"""
        event.should_call_llm(True)
        text = help_text(event, self.permissions)
        return event.plain_result(text).use_t2i(False).use_markdown(False)

    @filter.command("状态", alias={"qstatus"})
    async def show_status(self, event: AstrMessageEvent) -> MessageEventResult:
        """查询本会话的角色、模型、思考等级和工具。"""
        event.should_call_llm(True)
        try:
            async with asyncio.timeout(5):
                text = await status_text(event, self)
        except Exception as exc:
            self.logger.warning("Qbot 状态查询失败（%s）。", type(exc).__name__)
            text = "暂时无法读取当前会话状态，请稍后重试。"
        return event.plain_result(text).use_t2i(False).use_markdown(False)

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
        parts = event.get_message_str().split()
        text = "用法：/角色列表 或 /角色列表 页码"
        if len(parts) == 1 or (
            len(parts) == 2
            and parts[1].isascii()
            and parts[1].isdigit()
            and len(parts[1]) <= 5
        ):
            page = int(parts[1]) if len(parts) == 2 else 1
            try:
                labels = await asyncio.to_thread(
                    visible_roles, self.data_dir, self.permissions.audience(event)
                )
                pages = [""]
                for label in labels:
                    if len(pages[-1]) + len(label) > 170:
                        pages.append("")
                    pages[-1] += "\n" + label
                if not labels:
                    text = "当前会话暂无可用角色。"
                elif 1 <= page <= len(pages):
                    text = f"可用角色（{page}/{len(pages)}）{pages[page - 1]}"
                else:
                    text = f"角色列表共 {len(pages)} 页。"
            except (OSError, ValueError, RecursionError):
                self.logger.warning("Qbot 角色列表读取失败。")
                text = "暂时无法读取角色列表。"
        return event.plain_result(text).use_t2i(False).use_markdown(False)

    @filter.command("当前角色")
    async def current_role(self, event: AstrMessageEvent) -> MessageEventResult:
        """查看本次实际生效的角色。"""
        event.should_call_llm(True)
        role = await self._persona(event)
        text = f"当前角色为 {role_label(role)}。" if role else "当前会话暂无可用角色。"
        return event.plain_result(text).use_t2i(False).use_markdown(False)

    @filter.command("切换角色")
    async def switch_role(self, event: AstrMessageEvent) -> MessageEventResult:
        """切换当前会话的角色，使用“默认”恢复默认角色。"""
        event.should_call_llm(True)
        parts = event.get_message_str().split()
        text = "用法：/切换角色 角色标识，或 /切换角色 默认"

        async def validate(role_id: str | None) -> None:
            role = await asyncio.to_thread(
                resolve_role,
                self.data_dir,
                role_id,
                audience=self.permissions.audience(event),
                strict=True,
            )
            self._check_provider(role)

        if len(parts) == 2:
            try:
                role_id = None if parts[1] == "默认" else parts[1]
                text = await self.roles.switch(event, role_id, validate)
            except (OSError, ValueError, RecursionError):
                text = "角色不可用，请检查角色标识和配置。"
            except Exception as exc:
                self.logger.error("Qbot 角色切换失败（%s）。", type(exc).__name__)
                text = "无法确认角色切换结果，请检查插件存储。"
        return event.plain_result(text).use_t2i(False).use_markdown(False)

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
        previous = getattr(req, "_qbot_prompt", "")
        if previous:
            req.system_prompt = (req.system_prompt or "").replace(previous, "", 1)
            req._qbot_prompt = ""
        role = await self._persona(event)
        if not role:
            return

        request = RoleRequest(ref(event), role, self.roles, self.data_dir)
        if role.provider or role.model:
            req.model = role.model
        req.func_tool = role_tools(req.func_tool, request)
        block = f"<qbot_persona>\n{role.prompt}\n</qbot_persona>"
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
        """Select the Skill list and provider before AstrBot builds the request."""
        role = await self._persona(event)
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

    @filter.on_decorating_result(priority=-100)
    async def format_qq_reply(self, event: AstrMessageEvent) -> None:
        """Keep ordinary QQ replies short and render long Markdown locally."""
        if event.get_platform_name() in PLATFORMS and await self._policy_enabled(event):
            await self.qq_replies.decorate(event)

    @filter.on_using_llm_tool(priority=-100)
    async def format_qq_tool(
        self, event: AstrMessageEvent, tool: FunctionTool, tool_args: dict | None
    ) -> None:
        """Cover native scheduled and proactive messages before delivery."""
        if (
            tool.name == "send_message_to_user"
            and tool_args
            and await self._policy_enabled(event)
        ):
            await self.qq_replies.format_tool(event, tool_args)
