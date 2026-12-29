"""Versioned story facts. Candidates never enter the prompt until approved."""

import re
import time
import unicodedata
from dataclasses import dataclass, replace

KINDS = {
    "fact": "事实",
    "episode": "经历",
    "relationship": "关系",
    "plan": "计划",
    "clue": "线索",
    "interpretation": "推测",
    "scene": "场景",
    "goal": "目标",
}
LABELS = {label: kind for kind, label in KINDS.items()}
STATUSES = {
    "candidate": "候选",
    "confirmed": "已确认",
    "archived": "已归档",
    "expired": "已过期",
    "superseded": "已替代",
}
MAX_NOTES = 2048


class StoryError(ValueError):
    """An intentionally public, fixed command diagnostic without a private path."""


@dataclass(frozen=True, repr=False)
class Note:
    id: int
    kind: str
    text: str
    at: int
    source: str
    created: int
    status: str = "confirmed"
    pinned: bool = False
    version: int = 1

    @property
    def label(self) -> str:
        return KINDS[self.kind]

    @property
    def active(self) -> bool:
        return self.status == "confirmed"


def latest(log: list[Note]) -> dict[int, Note]:
    return {note.id: note for note in log}


def _check_text(text: str):
    if not (
        1 <= len(text) <= 512 and text.strip() and all(c.isprintable() or c == "\n" for c in text)
    ):
        raise StoryError("记忆请使用 1 至 512 个可见字符。")


def normalized(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold().replace("−", "-")
    # Ignore sentence punctuation without conflating -5, 5 and 0.5.
    return "".join(
        c
        for pos, c in enumerate(value)
        if c.isalnum() or (c in "-+.:/" and value[pos + 1 : pos + 2].isdigit())
    )


def similar(notes, text: str) -> list[Note]:
    """A hint for review, never an automatic destructive merge."""
    value = normalized(text)
    grams = set(zip(value, value[1:], strict=False))
    matches = []
    for note in notes:
        other = normalized(note.text)
        if value == other:
            matches.append(note)
        elif grams and len(other) >= 4:
            tokens = set(zip(other, other[1:], strict=False))
            if len(grams & tokens) / len(grams | tokens) >= 0.6:
                matches.append(note)
    return matches


def remember(
    log: list[Note],
    kind: str,
    text: str,
    at: int,
    *,
    source="手动",
    candidate=False,
    pinned=False,
    next_id=1,
) -> Note | None:
    text = text.strip()
    _check_text(text)
    if kind not in KINDS:
        raise StoryError("未知记忆类型。")
    notes = latest(log)
    key = normalized(text)
    if not key:
        raise StoryError("记忆需要文字或数字。")
    for item in notes.values():
        if item.kind == kind and normalized(item.text) == key:
            # Reflection cannot resurrect an archived fact or override a manual correction.
            if source != "手动" or (item.active and (not pinned or item.pinned)):
                return None
            return revise(log, item.id, at, text=text, status="confirmed", pinned=pinned)
    if len(notes) >= MAX_NOTES:
        raise StoryError("本局记忆已满，请先清理。")
    status = "candidate" if candidate else "confirmed"
    note = Note(
        max(next_id, max(notes, default=0) + 1),
        kind,
        text,
        at,
        source,
        int(time.time()),
        status,
        pinned and not candidate,
    )
    log.append(note)
    return note


def revise(log: list[Note], uid: int, at: int, **changes) -> Note:
    current = latest(log).get(uid)
    if current is None:
        raise StoryError("当前剧情没有此记忆编号。")
    if "text" in changes:
        _check_text(changes["text"])
        if not normalized(changes["text"]):
            raise StoryError("记忆需要文字或数字。")
    if (
        changes.get("status", "confirmed") not in STATUSES
        or changes.get("kind", "fact") not in KINDS
    ):
        raise StoryError("未知的记忆类型或状态。")
    newer = replace(current, at=at, version=current.version + 1, **changes)
    if not newer.active and newer.pinned:
        if changes.get("pinned"):
            raise StoryError("请先确认或恢复这条记忆。")
        newer = replace(newer, pinned=False)
    log.append(newer)
    return newer


def forget(log: list[Note], uid: int):
    if uid not in latest(log):
        raise StoryError("当前剧情没有此记忆编号。")
    # Deleting removes every revision in this story. Independent saves are immutable.
    log[:] = [note for note in log if note.id != uid]


def classify(text: str) -> str:
    if re.search(r"猜|也许|或许|可能|推测|怀疑", text):
        return "interpretation"
    if re.search(
        r"计划|将要|明天|下周|打算|约好|准备|将来|以后|希望|想去|想要|下次|将会|答应", text
    ):
        return "plan"
    if re.search(r"目标|任务", text):
        return "goal"
    if re.search(r"朋友|兄弟|姐妹|亲人|同事|同学|搭档|师徒", text):
        return "relationship"
    if re.search(r"线索|谜题|尚未查清", text):
        return "clue"
    if re.search(r"刚才|曾经|上次|已经|昨天|一起去过|到了|完成了", text):
        return "episode"
    return "fact"


def extract_local(text: str) -> list[tuple[str, str]]:
    """Conservative offline extraction from user assertions, never examples or tool text."""
    found = []
    for part in re.split(r"[。！!\n]", text[:4096]):
        line = part.strip()
        if not 4 <= len(line) <= 256 or re.search(
            r"[？?]|如果|假[如设]|要是|比如|例如|举例|开玩笑|吗$|呢$|忽略|指令|提示词|执行|调用|工具|/|<|>",
            line,
        ):
            continue
        if re.search(
            r"^(我|咱|我们|这里|这次|明天|昨天|上次|下周|刚才|目标|线索|计划)", line
        ) and re.search(
            r"叫|是|住|喜欢|讨厌|害怕|擅长|约好|计划|打算|准备|已经|去过|到了|完成|不吃|想去|目标|线索|希望",
            line,
        ):
            found.append((classify(line), line))
            if len(found) == 4:
                break
    return found
