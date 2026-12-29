"""Bind roles to AstrBot conversations. All history stays in the host."""

import hashlib
import json
from weakref import WeakKeyDictionary

from astrbot.api.event import AstrMessageEvent

from ..tavern.cards import Card
from ..tavern.worldbook import build_prompt
from .persona import Persona
from .sessions import SaveSelection


class RepeatedSwitch(ValueError):
    """The same platform message was already handled."""


def speaker(event: AstrMessageEvent) -> str:
    name = " ".join(event.get_sender_name().split())[:64]
    return name if name and name.isprintable() and name != event.get_sender_id() else "用户"


def card_prompt(card: Card, history: str, prompt: str, user: str) -> str:
    """Scan the conversation snapshot, excluding other hooks' temporary context."""
    messages = json.loads(history or "[]")
    if not isinstance(messages, list):
        raise TypeError("Invalid conversation history")
    return build_prompt(card, messages, prompt, user)


def _slot(role: Persona | None) -> str:
    if not role:
        return "none"
    return ("v3/" if role.tavern else "text/") + role.role_id


def _key(origin: str) -> str:
    return "role_chats_v1_" + hashlib.sha256(origin.encode()).hexdigest()


def _receipt(event: AstrMessageEvent) -> str:
    message_id = getattr(event.message_obj, "message_id", None)
    if not message_id:
        return ""
    key = json.dumps([event.get_sender_id(), message_id], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()


class RoleChats:
    """Use the same session lock as role selection, also for isolated group members."""

    def __init__(self, star):
        self.star = star
        self._prepared: WeakKeyDictionary[AstrMessageEvent, str] = WeakKeyDictionary()

    async def route(
        self,
        event: AstrMessageEvent,
        role: Persona | None,
        *,
        previous: Persona | None = None,
        opening: int | None = None,
        save: SaveSelection | None = None,
    ) -> str:
        """Select the right CID before the host loads history. Return a new opening once."""
        if not isinstance(event, AstrMessageEvent):
            if save:
                raise ValueError("Unverified event")
            return ""
        card = role.tavern if role else None
        origin = event.unified_msg_origin
        key = _key(origin)
        state = await self.star.get_kv_data(key, None)
        if state is None and not card:
            if save:
                await save()
            return ""  # Preserve the legacy workflow until this chat uses V3.
        if not role or not origin or not event.get_platform_id() or not event.get_session_id():
            raise ValueError("Unverified conversation owner")
        slot = _slot(role)
        manager = self.star.context.conversations
        current = await manager.get_curr_conversation_id(origin)
        if state is None:
            # Record the previous selection before new_conversation changes it.
            old = _slot(previous) if previous and not previous.tavern else "text/assistant"
            state = {"links": {old: current} if current else {}, "active": old}
            await self.star.put_kv_data(key, state)
        links = dict(state["links"])
        target = links.get(slot)
        receipt = _receipt(event) if save else ""
        receipts = state.get("receipts", [])
        if receipt and receipt in receipts:
            raise RepeatedSwitch
        fresh = opening is not None
        if event.unified_msg_origin != origin:
            raise ValueError("Conversation changed")
        if not save and target and current == target and state["active"] == slot:
            self._prepared[event] = target
            return ""
        if getattr(event, "source", None) is not None:
            raise ValueError("An automatic wakeup cannot switch roles")

        # A native /new creates a blank conversation. Never adopt a populated
        # conversation of unknown provenance just because it is selected.
        if not save and current and current not in links.values() and slot == state["active"]:
            selected = await manager.get_conversation(origin, current)
            if selected and selected.user_id == origin and not json.loads(selected.history or "[]"):
                target = current
        if target and not fresh:
            saved = await manager.get_conversation(origin, target)
            if saved is None:
                target = None
            elif saved.user_id != origin:
                raise ValueError("Wrong conversation owner")

        greeting = ""
        changed = False
        created = False
        saved_binding = False
        try:
            if fresh or not target:
                # A greeting is only a real turn when it is also the command reply.
                if save and card and card.greetings:
                    greeting = card.greeting(opening or 1, speaker(event))
                content = [{"role": "assistant", "content": greeting}] if greeting else []
                changed = True
                target = await manager.new_conversation(
                    origin,
                    event.get_platform_id(),
                    content=content,
                )
                created = True
            elif target != current:
                changed = True
                await manager.switch_conversation(origin, target)
            if not target or event.unified_msg_origin != origin:
                raise ValueError("Invalid conversation selection")
            links[slot] = target
            if receipt:
                receipts = [*receipts[-15:], receipt]
            await self.star.put_kv_data(key, {"active": slot, "links": links, "receipts": receipts})
            saved_binding = True
            if save:
                await save()
            else:
                self._prepared[event] = target
        except BaseException:
            # Only discard an uncommitted conversation created by this command.
            # A resumed conversation may contain earlier messages and must survive.
            try:
                if changed and current and current != target:
                    await manager.switch_conversation(origin, current)
                if created and target:
                    await manager.delete_conversation(origin, target)
            finally:
                if saved_binding:
                    await self.star.put_kv_data(key, state)
            raise
        if changed:
            event.set_extra("_clean_group_context_session", True)
        return greeting

    async def matches(self, event: AstrMessageEvent, role: Persona | None, conversation) -> bool:
        """Reject a queued turn if its native history and its role no longer match."""
        if not isinstance(event, AstrMessageEvent):
            return True
        origin = event.unified_msg_origin
        state = await self.star.get_kv_data(_key(origin), None)
        if state is None:
            return not (role and role.tavern)
        slot = _slot(role)
        return bool(
            role
            and conversation
            and conversation.user_id == origin
            and state["active"] == slot
            and state["links"].get(slot) == conversation.cid
            and self._prepared.get(event) == conversation.cid
        )
