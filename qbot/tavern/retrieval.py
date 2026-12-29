"""Bounded local retrieval and allowlisted AstrBot knowledge-base results."""

import asyncio
import math
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass

from .journal import JournalData
from .library import Profile
from .memory import Note

_TERMS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", re.UNICODE)
_STOP = frozenset("了的是吗呢呀吧我你他她它们啊在有去也和与这那就都来")

_SKIP = re.compile("[" + "".join(sorted(_STOP)) + "]")


@dataclass(frozen=True, repr=False)
class Item:
    key: str
    text: str
    label: str = ""
    created: int = 0
    pinned: bool = False


@dataclass(frozen=True, repr=False)
class Hit:
    item: Item
    score: float
    reason: str


def chunks(text: str, size=480, overlap=64):
    """Prefer a paragraph, then a sentence boundary. Even a long single line progresses."""
    if not 0 <= overlap < size // 2:
        raise ValueError("Invalid overlap")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            for sep in ("\n\n", "\n", "。", ". ", " "):
                cut = text.rfind(sep, start + size // 2, end)
                if cut >= 0:
                    end = cut + len(sep)
                    break
        value = text[start:end].strip()
        if value:
            yield value
        if end == len(text):
            break
        start = end - overlap


def documents(profile: Profile):
    return [
        Item(f"文档{i}.{j}", chunk, name)
        for i, (name, text) in enumerate(profile.documents, 1)
        for j, chunk in enumerate(chunks(text), 1)
    ]


def note_item(note: Note):
    return Item(str(note.id), note.text, note.label, note.created, note.pinned)


def memories(profile: Profile, data: JournalData):
    if profile.memory == "off":
        return []
    return [note_item(n) for n in data.active_notes()]


def tokens(text: str):
    text = unicodedata.normalize("NFKC", text).casefold()
    for word in _TERMS.findall(text):
        if "\u3400" <= word[0] <= "\u9fff":
            yield from (ch for ch in word if ch not in _STOP)
            yield from (a + b for a, b in zip(word, word[1:], strict=False))
        elif len(word) > 1 or word.isdigit():
            yield word


def _frequencies(text, terms):
    # Avoid materializing hundreds of irrelevant unigrams and bigrams per chunk.
    if len(terms) > 48:
        freq = Counter(tokens(text))
        return sum(freq.values()), {w: freq[w] for w in terms & freq.keys()}
    length, matches = 0, Counter()
    for word in _TERMS.findall(unicodedata.normalize("NFKC", text).casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            length += len(word) - 1 + len(_SKIP.sub("", word))
            for token in terms:
                if token not in word:
                    continue
                if len(token) == 2 and token[0] == token[1]:
                    # Consecutive identical characters yield overlapping pairs.
                    matches[token] += sum(word.startswith(token, i) for i in range(len(word) - 1))
                else:
                    matches[token] += word.count(token)
        elif len(word) > 1 or word.isdigit():
            length += 1
            if word in terms:
                matches[word] += 1
    return length, matches


def lexical(items: list[Item], query: str):
    """BM25 over the authorized corpus only. Bound memory by retaining query terms."""
    terms = set(tokens(query[-1024:]))
    if not terms or not items:
        return {}
    df = Counter()
    lengths, matches = [], []
    for item in items:
        length, freq = _frequencies(item.text, terms)
        lengths.append(length)
        matches.append(freq)
        df.update(freq.keys())
    average = max(1, sum(lengths) / len(items))
    scores = {}
    for index, values in enumerate(matches):
        if not values:
            continue
        if len(terms) > 2 and not any(len(k) > 1 for k in values) and len(values) == 1:
            continue
        score = 0.0
        k = 1.2 * (0.25 + 0.75 * lengths[index] / average)
        for word, freq in values.items():
            weight = math.log(1 + (len(items) - df[word] + 0.5) / (df[word] + 0.5))
            score += weight * freq * 2.2 / (freq + k) * (2 if len(word) > 1 else 1)
        scores[index] = score
    return scores


def _ranks(scores):
    return {
        index: rank for rank, index in enumerate(sorted(scores, key=scores.get, reverse=True), 1)
    }


def rank(
    items: list[Item], query: str, semantic: dict[int, float] | None = None, *, now=None
) -> list[Hit]:
    """Reciprocal rank fusion with soft time cues. Never decay a pinned memory."""
    lexical_ranks = _ranks(lexical(items, query))
    vector_ranks = _ranks({k: v for k, v in (semantic or {}).items() if v >= 0.45})
    now = now or time.time()
    time_hint = next(
        (
            days
            for word, days in (
                ("上周", 7),
                ("昨天", 1),
                ("上次", 0),
                ("最近", 0),
                ("刚才", 0),
                ("前天", 2),
            )
            if word in query
        ),
        None,
    )
    hits = []
    for i, item in enumerate(items):
        if item.pinned:
            hits.append(Hit(item, 1, "置顶"))
            continue
        score, reasons = 0, []
        for source, labels in ((lexical_ranks, "词面"), (vector_ranks, "向量")):
            if i in source:
                score += 1 / (30 + source[i])
                reasons.append(labels)
        if item.created:
            age = max(0, (now - item.created) / 86400)
            score *= 0.65 + 0.35 * math.exp(-age / 45)
            if time_hint is not None and abs(time_hint - age) < (4 if time_hint == 7 else 1.5):
                score += 0.025 / (1 + abs(time_hint - age))
                reasons.append("时间")
            if item.label in ("计划", "目标", "线索", "场景") and not score:
                score = 0.008 / (1 + age / 30)
                reasons.append("剧情")
            elif item.label == "推测":
                score *= 0.6
        if score:
            hits.append(Hit(item, score, "+".join(reasons)))
    return sorted(hits, key=lambda x: (x.score, x.item.created), reverse=True)


async def builtin(context, grants: tuple[str, ...], query: str) -> list[Hit]:
    """Never use the host's unfiltered concatenated context or accept a foreign hit."""
    if not grants or not query.strip():
        return []
    names = list(dict.fromkeys(g[3:].split("/", 1)[0] for g in grants))
    count = 32 if any("/" in g for g in grants) else 8
    async with asyncio.timeout(8):
        answer = await context.kb_manager.retrieve(
            query=query[:1024], kb_names=names, top_k_fusion=count * 2, top_m_final=count
        )
    if answer == {}:
        raise ValueError("Missing knowledge base")
    hits = []
    for row in (answer or {}).get("results", [])[:count]:
        kb, doc = row.get("kb_name"), row.get("doc_name")
        if kb not in names or not isinstance(doc, str):
            continue
        ref = f"kb:{kb}"
        if ref not in grants and f"{ref}/{doc}" not in grants:
            continue
        content = row.get("content")
        if not isinstance(content, str) or not content.strip() or "\0" in content:
            continue
        if any(h.item.text == content.strip()[:1600] for h in hits):
            continue
        ordinal = len(hits) + 1
        item = Item(f"内置库{ordinal}", content.strip()[:1600], f"{kb}/{doc}")
        hits.append(Hit(item, 1 / (30 + ordinal), "内置库"))
    return hits


def materials(profile: Profile, query: str):
    """Style dimensions are exclusive across all mounted categories."""
    fixed = set(dict(profile.styles).get(profile.style, ()))
    text = query[-4096:].casefold()
    choices, rejected = [], {}
    for item in profile.materials:
        hits = sum(word.casefold() in text for word in item.keys)
        secondary = sum(word.casefold() in text for word in item.secondary)
        if item.ref in fixed:
            score, reason = 10000, "指定风格"
        elif item.constant:
            score, reason = 5000, "常驻"
        elif hits:
            score = 20 * hits + 10 * secondary + item.weight
            reason = "关键词+次词" if secondary else "关键词"
        else:
            rejected[item.ref] = "主关键词未命中" if item.keys else "未指定该风格"
            continue
        choices.append((score, item, reason))
    selected, dims = [], set()
    for score, item, reason in sorted(choices, key=lambda x: -x[0]):
        if item.dimension and item.dimension in dims:
            rejected[item.ref] = "同维度已选择"
            continue
        if item.dimension:
            dims.add(item.dimension)
        selected.append(Hit(Item(item.ref, item.content, item.dimension), score, reason))
    return selected, rejected
