"""Select a text-only lorebook from this conversation's own message history."""

import re
from collections.abc import Iterable

from .cards import Card, Entry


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


def _matches(entry: Entry, text: str) -> bool:
    def found(key: str) -> bool:
        return (key if entry.case_sensitive else key.casefold()) in text

    if not any(map(found, entry.keys)):
        return False
    if not entry.secondary:
        return True
    # SillyTavern selectiveLogic: AND_ANY, NOT_ALL, NOT_ANY, AND_ALL.
    hits = map(found, entry.secondary)
    matched = all(hits) if entry.logic in (1, 3) else any(hits)
    return not matched if entry.logic in (1, 2) else matched


def _estimate(text: str) -> int:
    # An offline approximation, independent of provider and tokenizer downloads.
    return sum(
        (len(run) + 3) // 4 if run.isascii() else len(run)
        for run in re.findall(r"[\x00-\x7f]+|[^\x00-\x7f]+", text)
    )


def select_entries(card: Card, history: Iterable[dict], prompt: str, user: str) -> list[Entry]:
    """Replay the visible chat so a retry, edit or clear needs no separate timer."""
    if not card.entries:
        return []
    messages = [
        (msg["role"], msg.get("content"))
        for msg in history
        if isinstance(msg, dict)
        and msg.get("role") in ("user", "assistant")
        and not msg.get("_no_save")
        and not msg.get("tool_calls")
    ]
    messages.append(("user", prompt))
    ordered = sorted(card.entries, key=lambda row: (row.constant, row.order), reverse=True)

    def hits(end: int, entries: Iterable[Entry]):
        scans = {}
        for entry in entries:
            if entry.constant:
                yield entry.uid
                continue
            if not entry.depth:
                continue
            key = (entry.depth, entry.case_sensitive)
            if key not in scans:
                recent = messages[max(0, end - entry.depth) : end]
                text = "\n".join(_text(content) for _, content in recent)
                scans[key] = text if entry.case_sensitive else text.casefold()
            if _matches(entry, scans[key]):
                yield entry.uid

    # Walk back only while an earlier match could influence a later scan.
    # A gap without a surviving trigger also cuts off all budget dependencies.
    timed = [e for e in ordered if e.sticky > 1]
    duration = max((e.sticky for e in timed), default=1)
    first = len(messages)
    for end in range(first - 1, 0, -1):
        age = first - end
        if age >= duration:
            break
        if messages[end - 1][0] == "user":
            candidates = (e for e in timed if e.sticky > age)
            if next(hits(end, candidates), None) is not None:
                first = end

    until: dict[int, int] = {}
    costs: dict[int, int] = {}
    # Only a user message triggers a scan. Replies count toward depth and expiry.
    for end in range(first, len(messages) + 1):
        if messages[end - 1][0] != "user":
            continue
        triggered = set(hits(end, ordered))
        remaining = card.budget
        chosen = []
        for entry in sorted(ordered, key=lambda e: end < until.get(e.uid, 0), reverse=True):
            held = end < until.get(entry.uid, 0)
            if not held and entry.uid not in triggered:
                continue
            if card.budget:
                if entry.uid not in costs:
                    costs[entry.uid] = _estimate(card.render(entry.content, user))
                if costs[entry.uid] > remaining:
                    continue
                remaining -= costs[entry.uid]
            chosen.append(entry)
            # Repeated hits inside the interval must not extend its lifetime.
            if not held and entry.sticky:
                until[entry.uid] = end + entry.sticky
    return sorted(chosen, key=lambda row: row.order)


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
