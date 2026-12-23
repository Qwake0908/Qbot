"""Select only the current AstrBot session's chat provider."""

from astrbot.api.event import AstrMessageEvent
from astrbot.api.provider import Provider, ProviderType
from astrbot.api.star import Context

from ..roles.persona import Persona
from .effort import ChatModel


async def handle_model(
    context: Context, event: AstrMessageEvent, role: Persona | None
) -> str:
    # Match /provider numbering. Never accept a provider ID or a voice command.
    providers = list(context.get_all_providers())
    if not providers:
        return "当前没有可用的聊天模型。"
    umo = event.unified_msg_origin
    if not isinstance(umo, str) or not umo.strip():
        # set_provider without a session would change the global provider.
        return "无法核验当前会话，未切换模型。"
    pinned = role and (role.provider or role.model)
    note = "当前角色指定了模型，优先使用角色配置。" if pinned else ""
    args = event.get_message_str().split()[1:]
    if not args:
        current = await context.get_using_provider_async(umo=umo)
        lines = ["聊天模型（/model 序号）"]
        for index, provider in enumerate(providers, 1):
            label = ChatModel(provider, provider.get_model()).label()
            marker = " ✓" if provider is current else ""
            lines.append(f"{index}. {label}{marker}")
        if note:
            lines.append(note)
        return "\n".join(lines)

    value = args[0]
    if (
        len(args) != 1
        or len(value) > 5
        or not value.isascii()
        or not value.isdigit()
        or not 1 <= int(value) <= len(providers)
    ):
        return "请用 /model 查看列表，再发送 /model 序号。"
    selected = providers[int(value) - 1]
    if not isinstance(selected, Provider):
        return "所选聊天模型不可用，请用 /model 重新查询。"
    await context.provider_manager.set_provider(
        provider_id=selected.meta().id,
        provider_type=ProviderType.CHAT_COMPLETION,
        umo=umo,
    )
    # AstrBot holds the old provider in this message's configuration snapshot.
    label = ChatModel(selected, selected.get_model()).label(full=True)
    return f"当前会话已选择 {label}。" + (note or "下一条消息生效。")
