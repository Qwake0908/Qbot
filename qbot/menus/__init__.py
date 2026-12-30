"""Structured command menus. Every menu has an independently usable plain reply."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.api.event import AstrMessageEvent

# Keep the same pagination for the image and the copyable fallback on short-message adapters.
TEXT_LIMIT = 200


@dataclass(frozen=True)
class Row:
    key: str
    description: str
    args: str = ""
    state: str = ""

    @property
    def usage(self) -> str:
        return f"{self.key} {self.args}".rstrip()


@dataclass(frozen=True)
class Group:
    title: str
    rows: list[Row]


@dataclass(frozen=True)
class Menu:
    title: str
    subtitle: str
    groups: list[Group]
    text: str
    tip: str = ""
    check: Callable[[AstrMessageEvent], Awaitable[None]] | None = field(default=None, repr=False)


def text_requested(args: list[str]) -> bool:
    """Only call this for read-only commands, never for free text or names."""
    if args[-1:] == ["文字"]:
        args.pop()
        return True
    return False
