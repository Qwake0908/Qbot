"""Per-session reasoning levels for Magpie chat models."""

import hashlib
from dataclasses import dataclass

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType
from astrbot.api.provider import Provider, ProviderRequest
from astrbot.api.star import Star

from ..permissions import Permissions
from ..roles.persona import Persona
from .effort_catalog import SUFFIXES, EffortCatalog

DEFAULT = "high"


def _key(event: AstrMessageEvent) -> str | None:
    # Match /provider, including AstrBot's optional per-member group sessions.
    if not isinstance(event, AstrMessageEvent) or event.get_message_type() not in (
        MessageType.FRIEND_MESSAGE,
        MessageType.GROUP_MESSAGE,
    ):
        return None
    for field in (event.get_platform_id(), event.get_session_id()):
        if not isinstance(field, str) or not field or field.strip() != field:
            return None
    return "effort_v1_" + hashlib.sha256(event.unified_msg_origin.encode()).hexdigest()


def _effective(value: object, levels: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and value in levels:
        return value
    return DEFAULT if DEFAULT in levels else None


@dataclass(frozen=True)
class ChatModel:
    provider: Provider
    name: str

    def label(self, *, full: bool = False) -> str:
        if self.name in ("codex/gpt-6.3-astra", "openai/gpt-6.3-astra"):
            if self.provider.provider_config.get("provider_source_id") == "magpie":
                route = "订阅" if self.name.startswith("codex/") else "API"
                return f"GPT-6.3 Astra（{route}）"
        return self.name if full else self.name.rsplit("/", 1)[-1]


class ChatEffort:
    def __init__(self, star: Star, permissions: Permissions) -> None:
        self.star = star
        self.permissions = permissions
        self.catalog = EffortCatalog()

    async def _model(
        self, event: AstrMessageEvent, model: str | None, provider_id: str | None = None
    ) -> ChatModel | None:
        context = self.star.context
        selected = provider_id or event.get_extra("selected_provider")
        if selected:
            provider = context.get_provider_by_id(selected)
        else:
            provider = await context.get_using_provider_async(umo=event.unified_msg_origin)
        if not isinstance(provider, Provider):
            return None
        name = model or provider.get_model()
        return ChatModel(provider, name) if name else None

    async def current(
        self, event: AstrMessageEvent, role: Persona | None
    ) -> ChatModel | None:
        if role and (role.provider or role.model):
            return await self._model(event, role.model, role.provider)
        return await self._model(event, event.get_extra("selected_model"))

    async def level(self, event: AstrMessageEvent, model: ChatModel) -> str | None:
        return await self._read_level(_key(event), model)

    async def _read_level(self, key: str | None, model: ChatModel) -> str | None:
        if not key:
            return None
        levels = await self.catalog.levels(model.provider, model.name)
        if not levels:
            return None
        try:
            saved = await self.star.get_kv_data(key, None)
        except Exception as exc:
            self.star.logger.warning(
                "Qbot 读取思考等级失败，使用默认值（%s）。", type(exc).__name__
            )
            saved = None
        return _effective(saved, levels)

    async def command(self, event: AstrMessageEvent, role: Persona | None) -> str:
        key = _key(event)
        if not key:
            return "无法核验当前会话，未修改思考等级。"
        args = event.get_message_str().split()[1:]
        sender = event.get_sender_id()
        model = await self.current(event, role)
        if not model:
            return "当前模型暂不支持 /effort。"
        levels = await self.catalog.levels(model.provider, model.name)
        if levels is None:
            return "暂时无法读取 Magpie 思考档位，未修改设置，请稍后重试。"
        if not levels:
            return "当前模型暂不支持 /effort。"
        options = " / ".join(levels)
        if not args:
            saved = await self.star.get_kv_data(key, None)
            level = _effective(saved, levels)
            current = f"当前思考等级为 {level}" if level else "当前思考等级由模型决定"
            detail = ""
            if saved is None:
                detail = "（默认）"
            elif saved in SUFFIXES and saved != level:
                detail = f"（当前模型不支持已保存的 {saved}，使用默认值）"
            return (
                f"{model.label(full=True)} {current}{detail}。\n"
                f"可选 {options}。\n/effort 档位 设置，/effort default 恢复默认。"
            )
        choice = args[0].lower()
        if len(args) != 1 or choice not in (*levels, "default", "默认"):
            return f"未修改。当前模型可选 {options}，或用 /effort default 恢复默认。"
        if (
            key != _key(event)
            or sender != event.get_sender_id()
            or not self.permissions.can_adjust_chat(event)
        ):
            return "会话或权限已变化，未修改思考等级。"
        value = choice if choice in levels else None
        await self.star.put_kv_data(key, value)
        if value is None:
            if DEFAULT not in levels:
                return "已清除会话偏好，当前思考等级由模型决定。"
            return f"当前会话已恢复默认思考等级 {DEFAULT}。"
        return f"当前会话的思考等级已设为 {value}。"

    async def apply(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        key = _key(event)
        if not key:
            return
        model = await self._model(event, req.model)
        if model and (level := await self._read_level(key, model)):
            # Provider instances are shared. Only this request receives the suffix.
            req.model = f"{model.name}:{level}"
