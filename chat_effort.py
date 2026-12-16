"""Per-session reasoning levels for Magpie chat models."""

import hashlib

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import MessageType
from astrbot.api.provider import Provider, ProviderRequest
from astrbot.api.star import Star

from .permissions import Permissions
from .persona import Persona

DEFAULT = "high"
# Magpie v0.1.6574 accepts effort suffixes only up to max, even on GPT models
# advertising higher levels for the separate reasoning_effort body parameter.
_LEVELS = ("low", "medium", DEFAULT, "xhigh", "max")
_MODELS = {
    "minimax-cn/DeepSeek-Flash": ("low", DEFAULT, "max"),
    "minimax-cn/MiniMax-M4": _LEVELS,
    "minimax-cn/MiniMax-M3.1-Flash": _LEVELS,
    "codex/gpt-6.3-astra": _LEVELS,
    "codex/gpt-6.2-astra": _LEVELS,
    "codex/gpt-6.2-sol": _LEVELS,
    "codex/gpt-6.1-terra": _LEVELS,
    "codex/gpt-6-luna": _LEVELS,
}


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


def _effective(value: object, levels: tuple[str, ...]) -> str:
    return value if isinstance(value, str) and value in levels else DEFAULT


class ChatEffort:
    def __init__(self, star: Star, permissions: Permissions) -> None:
        self.star = star
        self.permissions = permissions

    async def _model(
        self, event: AstrMessageEvent, model: str | None, provider_id: str | None = None
    ) -> str | None:
        context = self.star.context
        selected = provider_id or event.get_extra("selected_provider")
        if selected:
            provider = context.get_provider_by_id(selected)
        else:
            provider = await context.get_using_provider_async(umo=event.unified_msg_origin)
        if not isinstance(provider, Provider):
            return None
        if provider.provider_config.get("provider_source_id") != "magpie":
            return None
        name = model or provider.get_model()
        return name if name in _MODELS else None

    async def command(self, event: AstrMessageEvent, role: Persona | None) -> str:
        key = _key(event)
        if not key:
            return "无法核验当前会话，未修改思考等级。"
        args = event.get_message_str().split()[1:]
        model = await self._model(
            event, role.model if role else None, role.provider if role else None
        )
        if not model:
            return "当前模型暂不支持 /effort。"
        levels = _MODELS[model]
        options = " / ".join(levels)
        if not args:
            saved = await self.star.get_kv_data(key, None)
            level = _effective(saved, levels)
            detail = ""
            if saved is None:
                detail = "（默认）"
            elif saved in _LEVELS and saved != level:
                detail = f"（当前模型不支持已保存的 {saved}，使用默认值）"
            return (
                f"{model} 当前思考等级为 {level}{detail}。\n"
                f"可选 {options}。\n/effort 档位 设置，/effort default 恢复默认。"
            )
        choice = args[0].lower()
        if len(args) != 1 or choice not in (*levels, "default", "默认"):
            return f"未修改。当前模型可选 {options}，或用 /effort default 恢复默认。"
        if key != _key(event) or not self.permissions.can_adjust_chat(event):
            return "会话或权限已变化，未修改思考等级。"
        value = choice if choice in levels else None
        await self.star.put_kv_data(key, value)
        if value is None:
            return f"当前会话已恢复默认思考等级 {DEFAULT}。"
        return f"当前会话的思考等级已设为 {value}。"

    async def apply(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        key = _key(event)
        if not key:
            return
        model = await self._model(event, req.model)
        if not model:
            return
        try:
            saved = await self.star.get_kv_data(key, None)
        except Exception as exc:
            self.star.logger.warning(
                "Qbot 读取思考等级失败，使用默认值（%s）。", type(exc).__name__
            )
            saved = None
        # Provider instances are shared. Only this request receives the suffix.
        req.model = f"{model}:{_effective(saved, _MODELS[model])}"
