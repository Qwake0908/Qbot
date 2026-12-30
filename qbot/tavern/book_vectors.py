"""Optional, operator-authorized semantic evidence for the current worldbook scan."""

import asyncio
import math
import sqlite3
from time import monotonic

from .journal import digest
from .retrieval import Item
from .vectors import Index
from .worldbook import positive_secondary, visible_messages


def book_items(card, profile, data, history, prompt=""):
    """Never embed expanded nicknames, inactive books, locked entries or the chat log."""
    turn = data.offset + len(visible_messages(history)) + 1
    active = data.variables(before=turn)
    prefix = profile.book_match.passage_prefix
    exclude = profile.book_match.excludes_selective(prompt)
    return {
        (name, entry.uid): Item(f"{name}#{entry.uid}", prefix + entry.content)
        for name, book in profile.mounted_books(card).items()
        for entry in book.entries
        if not entry.constant
        and not (exclude and positive_secondary(entry))
        and entry.depth
        and turn > entry.delay
        and all(condition.allows(active) for condition in entry.conditions)
    }


async def score_books(
    plugin, role, profile, data, history, prompt, trace, authorize, lock, *, query_cache=None
):
    """None means a keyword fallback. An empty mapping is a successful no-hit scan."""
    if profile.book_match.mode == "keyword" or not profile.budgets.books:
        return None
    if trace.simulation:
        trace.warnings.append("模拟跳过世界书向量，仅检查关键词。")
        return None
    if not prompt.strip():
        return {}
    items = await asyncio.to_thread(book_items, role.tavern, profile, data, history, prompt)
    if not items:
        return {}
    if not profile.book_provider:
        trace.warnings.append("世界书未配置向量提供商，使用关键词。")
        return None
    started = monotonic()
    await authorize()
    try:
        index = Index(
            plugin.data_dir,
            plugin.context,
            profile.book_provider,
            authorize=authorize,
            write_lock=lock,
        )
        query = profile.book_match.query_prefix + prompt.strip()[:1024]
        vector = await index.query(query, query_cache)
        await authorize()
        scores, partial = await index.search(
            digest("worldbook", role.role_id), list(items.values()), vector
        )
        if partial:
            trace.warnings.append("世界书向量不全，使用关键词。请用 /酒馆重建。")
            return None
        if len(scores) != len(items) or not all(math.isfinite(x) for x in scores.values()):
            raise ValueError("Invalid worldbook scores")
        return {key: scores[i] for i, key in enumerate(items)}
    except PermissionError:
        raise
    except (ValueError, OSError, sqlite3.Error) as exc:
        trace.warnings.append(f"世界书向量不可用（{type(exc).__name__}），使用关键词。")
        return None
    finally:
        trace.took("世界书向量", started)
