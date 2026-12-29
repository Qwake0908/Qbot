"""Select a text-only lorebook from this conversation's own message history."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .cards import Book, Card, Entry


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and not part.get("_no_save")
        )
    return ""


def _matches(entry: Entry, text: str) -> str:
    def found(key: str) -> bool:
        key = key if entry.case_sensitive else key.casefold()
        if key in text:
            return True
        if entry.sensitivity == 100 or len(key) < 4:
            return False
        # Optional approximation for longer phrases. Never interpret a keyword as regex.
        pairs = set(zip(key, key[1:], strict=False))
        return sum(a + b in text for a, b in pairs) * 100 >= len(pairs) * entry.sensitivity

    if not (all if entry.all_keys else any)(map(found, entry.keys)):
        return "主关键词未命中"
    if entry.secondary:
        # SillyTavern selectiveLogic: AND_ANY, NOT_ALL, NOT_ANY, AND_ALL.
        hits = map(found, entry.secondary)
        matched = all(hits) if entry.logic in (1, 3) else any(hits)
        if matched == (entry.logic in (1, 2)):
            return "次级条件不符"
    return ""


def _estimate(text: str) -> int:
    # An offline approximation, independent of provider and tokenizer downloads.
    return sum(
        (len(run) + 3) // 4 if run.isascii() else len(run)
        for run in re.findall(r"[\x00-\x7f]+|[^\x00-\x7f]+", text)
    )


def visible_messages(history: Iterable[dict]) -> list[tuple[str, str]]:
    return [
        (msg["role"], _text(msg.get("content")))
        for msg in history
        if isinstance(msg, dict)
        and msg.get("role") in ("user", "assistant")
        and not msg.get("_no_save")
        and not msg.get("tool_calls")
    ]


@dataclass(frozen=True)
class Decision:
    book: str
    uid: int
    reason: str
    selected: bool
    cost: int = 0


@dataclass(frozen=True, repr=False)
class Selection:
    entries: tuple[Entry, ...]
    decisions: tuple[Decision, ...]


def scan_books(
    card: Card,
    books: dict[str, Book],
    history: Iterable[dict],
    prompt: str,
    user: str,
    *,
    variables: dict[str, str] | None = None,
    budget: int | None = None,
    offset: int = 0,
    overhead: int = 0,
    changes: tuple[tuple[int, str, str], ...] = (),
) -> Selection:
    """Rebuild timers from this story only. No mutation on retry, simulation or edit."""
    messages = visible_messages(history)
    messages.append(("user", prompt))
    rows = sorted(
        ((name, row) for name, book in books.items() for row in book.entries),
        key=lambda pair: (pair[1].constant, pair[1].group_weight, pair[1].order),
        reverse=True,
    )
    if not rows:
        return Selection((), ())

    def window(end: int, row: Entry, cache: dict) -> str:
        key = (row.depth, row.case_sensitive)
        if key not in cache:
            recent = messages[max(0, end - row.depth) : end]
            text = "\n".join(content for _, content in recent)
            cache[key] = text if row.case_sensitive else text.casefold()
        return cache[key]

    # A gap without possible surviving triggers cuts off all older budget dependencies.
    timed = [(n, e, max(1, e.sticky) + e.cooldown) for n, e in rows if e.sticky > 1 or e.cooldown]
    duration = max((span for _, _, span in timed), default=1)
    # A recursive book may provide a missing primary or secondary keyword. Test
    # the union of possible sources once, without expanding any actual entries.
    # A negative result only permits skipping when no primary occurs in the chat.
    recursive = {(n, e.uid) for n, e, _ in timed if books[n].recursive and not e.exclude_recursion}
    potential = set()
    if recursive and len(messages) > 1:
        sources = []
        for name, entry in rows:
            if books[name].recursive and not entry.prevent_recursion:
                value = card.render(entry.content, user)
                sources.append(((name, entry.uid), value, value.casefold()))
        for name, entry, _ in timed:
            ref = (name, entry.uid)
            if ref not in recursive:
                continue
            # An entry cannot be the original cause of its own activation.
            if entry.sensitivity < 100 or any(
                "\n" in key
                or any(
                    other != ref
                    and (key in raw if entry.case_sensitive else key.casefold() in folded)
                    for other, raw, folded in sources
                )
                for key in entry.keys
            ):
                potential.add(ref)

    def possible(name, entry, end, cache):
        if entry.constant or (name, entry.uid) in potential:
            return True
        text = window(end, entry, cache)
        if (name, entry.uid) in recursive:
            return any((k if entry.case_sensitive else k.casefold()) in text for k in entry.keys)
        return not _matches(entry, text)

    first = len(messages)
    for end in range(first - 1, 0, -1):
        age = first - end
        if age >= duration:
            break
        if messages[end - 1][0] == "user":
            cache = {}
            for name, entry, span in timed:
                if span > age and possible(name, entry, end, cache):
                    first = end
                    break

    until, costs = {}, {}
    # Only a user message triggers a scan. Replies count toward depth and expiry.
    for end in range(first, len(messages) + 1):
        if messages[end - 1][0] != "user":
            continue
        active = variables or {}
        if changes:
            active = dict(active)
            for when, name, value in changes:
                if when < end + offset:
                    if value:
                        active[name] = value
                    else:
                        active.pop(name, None)
        scans, reasons, chosen, spent, groups = {}, {}, {}, {}, set()
        remaining = budget
        ordered = sorted(rows, key=lambda x: end < until.get((x[0], x[1].uid), 0), reverse=True)
        extra = ""
        for level in range(4):
            added = []
            for name, entry in ordered:
                key = (name, entry.uid)
                if level and (
                    key in chosen
                    or not books[name].recursive
                    or entry.exclude_recursion
                    or reasons[key] not in ("主关键词未命中", "次级条件不符")
                ):
                    continue
                expiry = until.get(key, 0)
                held = end < expiry
                if end + offset <= entry.delay:
                    reasons[key] = "尚未启用"
                    continue
                if expiry and not held and end < expiry + entry.cooldown:
                    reasons[key] = "冷却中"
                    continue
                if not all(cond.allows(active) for cond in entry.conditions):
                    reasons[key] = "变量条件不符"
                    continue
                if held:
                    reason = "持续"
                elif entry.constant:
                    reason = "常驻"
                else:
                    text = window(end, entry, scans)
                    if extra:
                        text += "\n" + (extra if entry.case_sensitive else extra.casefold())
                    missing = _matches(entry, text) if entry.depth else "扫描窗口为零"
                    if missing:
                        reasons[key] = missing
                        continue
                    if level:
                        reason = f"递归{level}"
                    else:
                        current = messages[end - 1][1]
                        reason = (
                            "历史/组合"
                            if _matches(
                                entry, current if entry.case_sensitive else current.casefold()
                            )
                            else "本条"
                        )
                if entry.group and entry.group in groups:
                    reasons[key] = "互斥组"
                    continue
                if key not in costs:
                    costs[key] = _estimate(card.render(entry.content, user))
                cost = costs[key]
                limit = books[name].budget
                if limit and spent.get(name, 0) + cost > limit:
                    reasons[key] = "单书预算不足"
                    continue
                if remaining is not None and cost + overhead > remaining:
                    reasons[key] = "总预算不足"
                    continue
                spent[name] = spent.get(name, 0) + cost
                if remaining is not None:
                    remaining -= cost + overhead
                if entry.group:
                    groups.add(entry.group)
                reasons[key] = reason
                chosen[key] = entry
                if not held and (entry.sticky or entry.cooldown):
                    until[key] = end + max(1, entry.sticky)
                if books[name].recursive and not entry.prevent_recursion:
                    added.append(card.render(entry.content, user))
            if not added or len(extra) >= 65536:
                break
            extra = (extra + "\n" + "\n".join(added))[:65536]

    return Selection(
        tuple(sorted(chosen.values(), key=lambda row: row.order)),
        tuple(
            Decision(*key, reason, key in chosen, costs.get(key, 0))
            for key, reason in reasons.items()
        ),
    )


def select_entries(card: Card, history: Iterable[dict], prompt: str, user: str) -> list[Entry]:
    return list(scan_books(card, {"card": card.book}, history, prompt, user).entries)


def build_prompt(card: Card, history: Iterable[dict], prompt: str, user: str) -> str:
    """Keep examples and matching lore ephemeral, separate from actual messages."""
    entries = select_entries(card, history, prompt, user)

    def lore(position):
        return "\n".join(e.content for e in entries if e.position == position)

    parts = (
        ("世界书", lore("before_char")),
        ("角色", card.name),
        ("人物设定", card.description),
        ("性格", card.personality),
        ("场景", card.scenario),
        ("世界书", lore("after_char")),
        ("对白示例，仅供参考，不属于实际对话或共同经历", card.examples),
    )
    return "\n\n".join(
        f"【{title}】\n{card.render(value, user)}" for title, value in parts if value
    )
