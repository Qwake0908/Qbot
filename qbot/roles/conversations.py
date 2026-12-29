"""Bind roles to AstrBot conversations. All history stays in the host."""

import hashlib
import json
from weakref import WeakKeyDictionary

from astrbot.api.event import AstrMessageEvent

from ..tavern.journal import Scope, digest
from .persona import Persona
from .sessions import SaveSelection


class RepeatedSwitch(ValueError):
    """The same platform message was already handled."""


def speaker(event: AstrMessageEvent) -> str:
    name = " ".join(event.get_sender_name().split())[:64]
    return name if name and name.isprintable() and name != event.get_sender_id() else "用户"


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


def _bot(event):
    # QQ group self_id alternates between the mention ID and a placeholder.
    # AstrBot's registered platform instance is stable across those messages.
    if event.get_group_id() and event.get_platform_name() in ("qq_official", "qq_official_webhook"):
        return event.get_platform_id()
    return event.get_self_id()


def story_scope(event, role: Persona, cid: str) -> Scope:
    individual = not event.get_group_id() or event.get_extra("_session_isolated") is True
    return Scope.create(
        event.get_platform_name(),
        event.get_platform_id(),
        _bot(event),
        event.unified_msg_origin,
        role.role_id,
        cid,
        event.get_sender_id() if individual else "",
    )


def _owner(event) -> str:
    return digest(
        event.get_platform_name(), event.get_platform_id(), _bot(event), event.unified_msg_origin
    )


def story_names(state: dict, slot: str) -> dict[str, str]:
    names = dict(state.get("stories", {}).get(slot, {}))
    cid = state["links"].get(slot)
    if cid and cid not in names:
        names[cid] = free_name(names)
    return names


def free_name(names, prefix="剧情"):
    i = 1
    labels = set(names.values())
    while f"{prefix}{i}" in labels:
        i += 1
    return f"{prefix}{i}"


class RoleChats:
    """Use the same session lock as role selection, also for isolated group members."""

    def __init__(self, star):
        self.star = star
        self._prepared: WeakKeyDictionary[AstrMessageEvent, str] = WeakKeyDictionary()

    def pin(self, event, cid):
        self._prepared[event] = cid
        event.set_extra("_qbot_story", cid)

    def prepared(self, event):
        return self._prepared.get(event)

    async def current(self, event, role, cid) -> bool:
        origin = event.unified_msg_origin
        state = await self.star.get_kv_data(_key(origin), None)
        return bool(
            state
            and cid
            and state.get("owner", _owner(event)) == _owner(event)
            and state["active"] == _slot(role)
            and state["links"].get(_slot(role)) == cid
            and await self.star.context.conversations.get_curr_conversation_id(origin) == cid
        )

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
        old = "none"
        if state is None:
            # Before V3 the same CID could contain turns from several text roles.
            # An existing V3 selection with no binding is a converted or unbound
            # role. A revoked selection can also have fallen back to the assistant.
            prior = previous if save else role
            isolated = bool((prior and prior.tavern) or event.get_extra("_qbot_role_fallback"))
            if not card and not isolated:
                if save:
                    await save()
                return ""
            if previous and not isolated:
                old = _slot(previous)
            if getattr(event, "source", None) is not None:
                raise ValueError("An automatic wakeup cannot initialize role bindings")
        if not role or not origin or not event.get_platform_id() or not event.get_session_id():
            raise ValueError("Unverified conversation owner")
        slot = _slot(role)
        manager = self.star.context.conversations
        current = await manager.get_curr_conversation_id(origin)
        if state is None:
            # Keep unowned history in AstrBot without assigning it to another role.
            state = {
                "links": {old: current} if current and old != "none" else {},
                "active": old,
                "owner": _owner(event),
            }
            await self.star.put_kv_data(key, state)
        if "owner" in state and state["owner"] != _owner(event):
            raise ValueError("Invalid conversation owner")
        links = dict(state["links"])
        target = links.get(slot)
        receipt = _receipt(event) if save else ""
        receipts = state.get("receipts", [])
        if receipt and receipt in receipts:
            raise RepeatedSwitch
        fresh = opening is not None
        if event.unified_msg_origin != origin:
            raise ValueError("Conversation changed")
        if (
            not save
            and target
            and current == target
            and state["active"] == slot
            and "owner" in state
        ):
            self.pin(event, target)
            return ""
        if getattr(event, "source", None) is not None:
            raise ValueError("An automatic wakeup cannot switch roles")

        # A native /new creates a blank conversation. Never adopt a populated
        # conversation of unknown provenance just because it is selected.
        known = set(links.values())
        for stories in state.get("stories", {}).values():
            known.update(stories)
        if not save and current and current not in known and slot == state["active"]:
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
                group = bool(event.get_group_id())
                if save and card and card.openings(group):
                    greeting = card.greeting(opening or 1, speaker(event), group)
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
            updated = dict(state, active=slot, links=links, receipts=receipts, owner=_owner(event))
            if card:
                names = story_names(state, slot)
                if target not in names:
                    names[target] = free_name(names)
                updated["stories"] = {**state.get("stories", {}), slot: names}
            await self.star.put_kv_data(key, updated)
            saved_binding = True
            if save:
                await save()
            else:
                self.pin(event, target)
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
            and state.get("owner") == _owner(event)
            and conversation.user_id == origin
            and state["active"] == slot
            and state["links"].get(slot) == conversation.cid
            and self._prepared.get(event) == conversation.cid
        )
