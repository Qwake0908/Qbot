"""One bounded selection path for model requests and offline simulations."""

import asyncio
import re
from dataclasses import dataclass, replace
from time import monotonic

from .cards import Card
from .diagnostics import Trace
from .journal import JournalData, digest
from .library import MODES, Profile
from .retrieval import builtin, documents, materials, memories, rank
from .vectors import Index
from .worldbook import _estimate, scan_books, visible_messages


@dataclass(frozen=True, repr=False)
class Plan:
    prompt: str
    inserts: tuple
    trace: Trace

    def apply(self, request):
        """Only add temporary messages, keeping all host/tool messages intact."""
        if not self.inserts:
            return
        contexts = list(request.contexts or [])
        positions = [
            i
            for i, message in enumerate(contexts)
            if message.get("role") in ("assistant", "user")
            and not message.get("_no_save")
            and not message.get("tool_calls")
        ]
        patches = {}
        tagged = []
        for depth, role, value in self.inserts:
            position = (
                positions[-min(depth, len(positions))] if depth and positions else len(contexts)
            )
            item = {"role": role, "content": value, "_no_save": True}
            patches.setdefault(position, []).append(item)
            tagged.append(item)
        for position in sorted(patches, reverse=True):
            contexts[position:position] = patches[position]
        request.contexts = contexts
        request._qbot_temporary = tuple(tagged)


def clear_inserts(req):
    previous = getattr(req, "_qbot_temporary", ())
    if previous:
        req.contexts = [x for x in req.contexts if not any(x is y for y in previous)]
        req._qbot_temporary = ()


def _block(title, text):
    return f"【{title}】\n{text}"


class Budget:
    def __init__(self, limit):
        self.limit = self.remaining = limit
        self.parts = []
        self.inserts = []

    def add(self, order, name, text, *, limit=None, insert=None):
        value = _block(name, text)
        cost = _estimate(value + "\n\n")
        if cost > self.remaining or (limit is not None and cost > limit):
            return 0
        self.remaining -= cost
        if insert is not None:
            self.inserts.append((name, *insert, value))
        else:
            self.parts.append((order, name, value))
        return cost

    def finish(self, trace):
        self.parts.sort(key=lambda part: part[0])
        trace.order = [name for _, name, _ in self.parts] + [
            f"{name}@{depth}" for name, depth, _, _ in self.inserts
        ]
        trace.size = self.limit - self.remaining
        trace.limit = self.limit
        trace.finish()
        return Plan(
            "\n\n".join(value for _, _, value in self.parts),
            tuple((d, r, v) for _, d, r, v in self.inserts),
            trace,
        )


def _static(budget, trace, card, user, profile):
    fields = (
        ("角色", card.name),
        ("人物设定", card.description),
        ("性格", card.personality),
        ("场景", card.scenario),
    )
    for title, value in fields:
        if not value:
            continue
        rendered = card.render(value, user)
        if not budget.add(20, title, rendered):
            room = budget.remaining - _estimate(_block(title, "") + "\n\n") - 2
            if room > 0:
                budget.add(20, title, rendered[:room] + "…")
            trace.warnings.append(f"{title}超出总预算，内容有裁剪。")
    preset = dict(profile.presets).get(profile.preset)
    scene = dict(profile.scenes).get(profile.scene)
    for title, text in (
        ("共用预设", preset),
        ("玩法", MODES[profile.mode]),
        ("场景模板", scene),
        ("卡内写作指导", card.system_prompt if profile.card_instructions else ""),
    ):
        if text and not budget.add(
            5 if profile.stable_prefix else 30, title, card.render(text, user)
        ):
            trace.warnings.append(f"{title}因预算不足跳过。")
    if profile.card_instructions and card.after_history:
        if not budget.add(
            98, "卡内后置指导", card.render(card.after_history, user), insert=(0, "system")
        ):
            trace.warnings.append("后置指导因预算不足跳过。")


def _examples(budget, trace, profile, card, user):
    if not card.examples or not profile.examples:
        return
    start = monotonic()
    title = "对白示例，仅供参考，不属于实际对话或共同经历"
    remaining = min(profile.budgets.examples, budget.remaining)
    remaining -= _estimate(_block(title, "") + "\n\n")
    kept = []
    for i, example in enumerate(filter(str.strip, re.split(r"(?=<START>)", card.examples)), 1):
        value = card.render(example, user)
        cost = _estimate(value)
        selected = cost <= remaining
        trace.item("示例", str(i), "整段" if selected else "预算不足", selected, matched=True)
        if selected:
            kept.append(value)
            remaining -= cost
    if kept:
        budget.add(31 if profile.stable_prefix else 86, title, "".join(kept).strip())
    trace.took("示例", start)


def _books(budget, trace, profile, card, data, history, prompt, user, mock, scores):
    start = monotonic()
    books = profile.mounted_books(card)
    trace.book_mode = profile.book_mode_label
    if books and profile.budgets.books and profile.book_match.mode != "keyword":
        if trace.simulation:
            trace.book_mode = "关键词模拟"
        elif scores is None:
            trace.book_mode = "关键词回退"
        trace.caption += f" · 世界书{trace.book_mode}"
    tail = data.scan_tail
    changes = [
        *data.changes,
        *((data.offset + len(visible_messages(history)), k, v) for k, v in mock.items()),
    ]
    batch = scan_books(
        card,
        books,
        [*tail, *history],
        prompt,
        user,
        budget=min(budget.remaining, profile.budgets.books),
        offset=data.offset - len(tail),
        changes=tuple(changes),
        overhead=_estimate(_block("世界书", "") + "\n\n"),
        match=replace(profile.book_match, mode="keyword")
        if trace.simulation
        else profile.book_match,
        scores=scores,
        timers=trace.book_timers,
    )
    trace.book_timers = batch.timers
    for row in batch.decisions:
        matched = row.reason in ("互斥组", "单书预算不足", "总预算不足", "召回条数限制")
        trace.item("世界书", f"{row.book}#{row.uid}", row.reason, row.selected, matched=matched)
    for row in batch.entries:
        position = row.position
        if position in ("before_char", "after_char") and profile.placement != "card":
            position = profile.placement
        insert = None
        if position == "depth":
            insert = (row.inject_depth, row.inject_role)
        elif position == "user_prefix":
            insert = (0, "user")
        order = {"before_char": 10, "after_char": 40, "system_end": 99}.get(position, 95)
        if not budget.add(order, "世界书", card.render(row.content, user), insert=insert):
            raise ValueError("Book budget mismatch")
    trace.took("世界书", start)
    trace.times["世界书"] = round(trace.times["世界书"] + trace.times.pop("世界书向量", 0), 1)


def _ranked(budget, trace, name, rows, limit, maximum, order):
    used, count = 0, 0
    for hit in rows:
        item = hit.item
        title = {"文档": "参考文档，仅作资料", "素材": "写作素材", "记忆": "本局记忆"}.get(
            name, name
        )
        if name == "记忆":
            title = ("本局核心记忆" if item.pinned else title) + "·" + item.label
            if item.label in ("计划", "推测", "目标", "线索"):
                title += "，尚未证实或完成"
        cost = 0
        if count < maximum or item.pinned:
            cost = budget.add(order, title, item.text, limit=limit - used)
        if cost:
            used += cost
            count += 1
        reason = hit.reason if cost else ("条数限制" if count >= maximum else "预算不足")
        trace.item(name, item.key, reason, bool(cost), matched=True)
        if item.pinned and not cost:
            trace.warnings.append(f"置顶记忆 #{item.key} 超出预算。")
    return used


def compose(
    card: Card,
    profile: Profile,
    data: JournalData,
    history: list,
    prompt: str,
    user: str,
    trace: Trace,
    hits: dict,
    mock: dict | None = None,
) -> Plan:
    visible = visible_messages(history)
    if trace.role:
        opening = "未识别"
        if not data.offset and visible and visible[0][0] == "assistant":
            for index, greeting in enumerate(card.openings(trace.group), 1):
                if card.render(greeting, user) == visible[0][1]:
                    opening = str(index)
                    break
        version = f" {card.version}" if card.version else ""
        trace.caption = (
            f"{trace.role}{version} · 预设 {profile.preset or '关'} · "
            f"开场 {opening} · 历史 {len(visible)} 条"
        )
    limits = profile.budgets
    budget = Budget(limits.total)
    _static(budget, trace, card, user, profile)
    if hits.get("focus") and not budget.add(90, "本轮叙述重心", hits["focus"]):
        trace.warnings.append("叙述重心因预算不足跳过。")
    pins = [x for x in hits["记忆"] if x.item.pinned]
    used = _ranked(budget, trace, "记忆", pins, limits.memory, len(pins), 51)
    if data.summary and not budget.add(
        50, "早期对话摘要，仅供参考", data.summary, limit=limits.summary
    ):
        trace.warnings.append("摘要因预算不足跳过。")
    _books(
        budget, trace, profile, card, data, history, prompt, user, mock or {}, hits.get("世界书")
    )
    _examples(budget, trace, profile, card, user)
    _ranked(
        budget,
        trace,
        "记忆",
        (x for x in hits["记忆"] if not x.item.pinned),
        limits.memory - used,
        6,
        52,
    )
    _ranked(budget, trace, "文档", hits["文档"], limits.documents, 5, 60)
    start = monotonic()
    recent = "\n".join([x for _, x in visible[-3:]] + [prompt])
    styles, skipped = materials(profile, recent)
    for key, reason in skipped.items():
        trace.item("素材", key, reason, matched=reason == "同维度已选择")
    _ranked(budget, trace, "素材", styles, limits.materials, 8, 35 if profile.stable_prefix else 80)
    trace.took("素材", start)
    return budget.finish(trace)


async def retrieve(
    context,
    root,
    role_id,
    scope,
    profile,
    data,
    prompt,
    trace,
    *,
    authorize=None,
    write_lock=None,
    only=None,
    budgeted=True,
    query_cache=None,
):
    """The simulation path cannot invoke a provider, write an index, or fetch a native KB."""
    rows = {}
    if only in (None, "记忆") and (not budgeted or profile.budgets.memory):
        rows["记忆"] = memories(profile, data)
    if only in (None, "文档") and (not budgeted or profile.budgets.documents):
        rows["文档"] = await asyncio.to_thread(documents, profile)
    result = {"记忆": [], "文档": []} if budgeted else {}
    index, query = None, None
    if (
        profile.embedding_provider
        and prompt.strip()
        and any(not item.pinned for group in rows.values() for item in group)
    ):
        if trace.simulation:
            trace.warnings.append("模拟只做本地词面检索。")
        else:
            if authorize:
                await authorize()
            try:
                index = Index(
                    root,
                    context,
                    profile.embedding_provider,
                    authorize=authorize,
                    write_lock=write_lock,
                )
                query = await index.query(prompt[:1024], query_cache)
            except Exception:
                trace.warnings.append("向量查询失败，使用词面检索。")
    for name, items in rows.items():
        start = monotonic()
        scores = {}
        candidates = [i for i, item in enumerate(items) if not item.pinned]
        if candidates and query:
            if authorize:
                await authorize()
            try:
                domain = scope.story if name == "记忆" else digest("documents", role_id)
                local, partial = await index.search(domain, [items[i] for i in candidates], query)
                scores = {candidates[i]: score for i, score in local.items()}
                if partial:
                    trace.warnings.append(f"{name}向量不全，可用 /酒馆重建。")
            except Exception:
                trace.warnings.append(f"{name}向量不可用，使用词面检索。")
        ranked = await asyncio.to_thread(rank, items, prompt, scores)
        seen = {hit.item.key for hit in ranked}
        for item in items:
            if item.key not in seen:
                trace.item(name, item.key, "未达到检索阈值")
        if name == "文档" and profile.native:
            if trace.simulation:
                trace.warnings.append("模拟跳过内置知识库。")
            else:
                if authorize:
                    await authorize()
                try:
                    ranked.extend(await builtin(context, profile.native, prompt))
                    ranked.sort(key=lambda h: -h.score)
                except Exception:
                    trace.warnings.append("内置知识库不可用，保留本地结果。")
        result[name] = ranked
        trace.took(name, start)
    return result
