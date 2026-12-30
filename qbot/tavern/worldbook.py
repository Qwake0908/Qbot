"""Select a text-only lorebook from this conversation's own message history."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from .cards import Book, Card, Entry
from .conditions import variables_at
from .library import BookMatch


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


def _matches(entry: Entry, text: str, *, secondary_only=False) -> str:
    def found(key: str) -> bool:
        key = key if entry.case_sensitive else key.casefold()
        if key in text:
            return True
        if entry.sensitivity == 100 or len(key) < 4:
            return False
        # Optional approximation for longer phrases. Never interpret a keyword as regex.
        pairs = set(zip(key, key[1:], strict=False))
        return sum(a + b in text for a, b in pairs) * 100 >= len(pairs) * entry.sensitivity

    if not secondary_only and not (all if entry.all_keys else any)(map(found, entry.keys)):
        return "主关键词未命中"
    if entry.secondary:
        # SillyTavern selectiveLogic: AND_ANY, NOT_ALL, NOT_ANY, AND_ALL.
        hits = map(found, entry.secondary)
        matched = all(hits) if entry.logic in (1, 3) else any(hits)
        if matched == (entry.logic in (1, 2)):
            return "次级条件不符"
    return ""


def positive_secondary(entry: Entry) -> bool:
    return not entry.constant and bool(entry.secondary) and entry.logic in (0, 3)


def _independent(entry: Entry, text: str) -> bool:
    """A single substring (also a nested one) isn't two independent positive signals."""

    def bounds(keys):
        first_end, last_start = len(text) + 1, -1
        for key in keys:
            key = key if entry.case_sensitive else key.casefold()
            pos = text.find(key)
            if pos != -1:
                first_end = min(first_end, pos + len(key))
                last_start = max(last_start, text.rfind(key))
        return first_end, last_start

    primary_end, primary_start = bounds(entry.keys)
    secondary_end, secondary_start = bounds(entry.secondary)
    return primary_end <= secondary_start or secondary_end <= primary_start


def _hybrid_keywords(entry: Entry, text: str) -> str:
    if missing := _matches(entry, text):
        return missing
    if positive_secondary(entry) and not _independent(entry, text):
        return "主次关键词重叠"
    return ""


def _gate(entry: Entry, text: str, mode: str) -> str:
    # An explicit negative rule still vetoes a semantic match.
    if mode == "semantic":
        if entry.secondary and entry.logic in (1, 2):
            return _matches(entry, text, secondary_only=True)
        return ""
    if entry.secondary or entry.all_keys:
        return _hybrid_keywords(entry, text)
    return ""


def _rank_entries(rows, match, scores, prompt):
    """Current-message matches can add weight. Old words alone never add weight."""
    evidence = {}
    folded = prompt.casefold()
    for name, entry in rows:
        key = (name, entry.uid)
        if key not in scores:
            continue
        current = prompt if entry.case_sensitive else folded
        direct = match.mode == "hybrid" and not _hybrid_keywords(entry, current)
        bonus = match.keyword_bonus if direct else 0
        score = scores[key]
        label = f"混合 {score:.3f}+{bonus:.3f}" if direct else f"语义 {score:.3f}"
        evidence[key] = (score + bonus, label)

    def priority(pair):
        name, entry = pair
        score, _ = evidence.get((name, entry.uid), (-2, ""))
        return entry.constant, entry.group_weight, score

    return sorted(rows, key=priority, reverse=True), evidence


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
    timers: dict[tuple[str, int], tuple[int, int]] = field(default_factory=dict)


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
    match: BookMatch | None = None,
    scores: dict[tuple[str, int], float] | None = None,
    timers: dict | None = None,
) -> Selection:
    """Replay local rules or use actual vector activations from this story only."""
    messages = visible_messages(history)
    messages.append(("user", prompt))
    rows = sorted(
        ((name, row) for name, book in books.items() for row in book.entries),
        key=lambda pair: (pair[1].constant, pair[1].group_weight, pair[1].order),
        reverse=True,
    )
    if not rows:
        return Selection((), ())

    configured = match is not None and match.mode != "keyword"
    ranked = configured and scores is not None
    candidates = rows
    if ranked:
        candidates, evidence = _rank_entries(rows, match, scores, prompt)

    def window(end: int, row: Entry, cache: dict) -> str:
        key = (row.depth, row.case_sensitive)
        if key not in cache:
            recent = messages[max(0, end - row.depth) : end]
            text = "\n".join(content for _, content in recent)
            cache[key] = text if row.case_sensitive else text.casefold()
        return cache[key]

    # A gap without possible surviving triggers cuts off all older budget dependencies.
    timed = [(n, e, max(1, e.sticky) + e.cooldown) for n, e in rows if e.sticky > 1 or e.cooldown]
    duration = 1 if configured else max((span for _, _, span in timed), default=1)
    # A recursive book may provide a missing primary or secondary keyword. Test
    # the union of possible sources once, without expanding any actual entries.
    # A negative result only permits skipping when no primary occurs in the chat.
    recursive = {(n, e.uid) for n, e, _ in timed if books[n].recursive and not e.exclude_recursion}
    potential = set()
    if recursive and not configured and len(messages) > 1:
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

    until, costs, starts = {}, {}, {}
    if configured and timers:
        # Do not resend old messages to a provider or recreate vetoed hits from keywords.
        # Validate the original user turn and entry after edits, retries and compaction.
        for name, entry, span in timed:
            key = name, entry.uid
            if key not in timers:
                continue
            when, fingerprint = timers[key]
            pos = when - offset
            if 1 <= pos < first and first - pos < span:
                who, text = messages[pos - 1]
                if who == "user" and hash((match, entry, text)) == fingerprint:
                    until[key] = pos + max(1, entry.sticky)
                    starts[key] = timers[key]
    # Only a user message triggers a scan. Replies count toward depth and expiry.
    for end in range(first, len(messages) + 1):
        if messages[end - 1][0] != "user":
            continue
        active = variables_at(changes, before=end + offset, initial=variables)
        exclude = match and match.excludes_selective(messages[end - 1][1])
        scans, reasons, chosen, spent, groups = {}, {}, {}, {}, set()
        remaining = budget
        dynamic = 0
        ordered = sorted(
            candidates, key=lambda x: end < until.get((x[0], x[1].uid), 0), reverse=True
        )
        extra = ""
        for level in range(4):
            added = []
            for name, entry in ordered:
                key = (name, entry.uid)
                if level and (
                    key in chosen
                    or not books[name].recursive
                    or entry.exclude_recursion
                    or reasons[key] not in ("主关键词未命中", "次级条件不符", "主次关键词重叠")
                ):
                    continue
                expiry = until.get(key, 0)
                held = end < expiry
                if exclude and positive_secondary(entry):
                    reasons[key] = "本轮命中排除词"
                    if held:
                        until.pop(key)
                        starts.pop(key, None)
                    continue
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
                    if not entry.depth:
                        reasons[key] = "扫描窗口为零"
                        continue
                    if ranked:
                        missing = _gate(entry, text, match.mode)
                        if missing or key not in evidence:
                            reasons[key] = missing or "无语义候选"
                            continue
                        score, reason = evidence[key]
                        if score < match.threshold:
                            reasons[key] = f"低于阈值 · {reason}"
                            continue
                        if dynamic >= match.limit:
                            reasons[key] = "召回条数限制"
                            continue
                        if level:
                            reason = f"递归{level} · {reason}"
                    elif missing := _matches(entry, text):
                        reasons[key] = missing
                        continue
                    elif level:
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
                if not held and not entry.constant:
                    dynamic += 1
                if not held and (entry.sticky or entry.cooldown):
                    until[key] = end + max(1, entry.sticky)
                    if configured and (entry.sticky > 1 or entry.cooldown):
                        starts[key] = (end + offset, hash((match, entry, prompt)))
                if books[name].recursive and not entry.prevent_recursion:
                    added.append(card.render(entry.content, user))
            if not added or len(extra) >= 65536:
                break
            extra = (extra + "\n" + "\n".join(added))[:65536]

    # Ranking decides admission only. Keep the author's order even for tied priorities.
    admitted = (
        (row for name, row in rows if (name, row.uid) in chosen) if ranked else chosen.values()
    )
    return Selection(
        tuple(sorted(admitted, key=lambda row: row.order)),
        tuple(
            Decision(*key, reason, key in chosen, costs.get(key, 0))
            for key, reason in reasons.items()
        ),
        starts,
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
