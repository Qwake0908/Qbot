"""Read portable Character Card V3 text without interpreting scripts or paths."""

import json
import re
from dataclasses import dataclass, field

MAX_BYTES = 1024 * 1024
SPEC = "chara_card_v3"
FILENAME = "card.v3.json"
_MACRO = re.compile(r"\{\{(char|user)\}\}", re.IGNORECASE | re.ASCII)


class CardError(ValueError):
    """Diagnostics contain schema locations, never supplied values or card text."""


def _check(ok: object, location: str, why: str = "字段无效") -> None:
    if not ok:
        raise CardError(f"{location} {why}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _check(key not in result, "JSON", "包含重复字段")
        result[key] = value
    return result


def _invalid_number(_):
    raise CardError("JSON 包含无效数字")


def _text(value, path: str) -> str:
    _check(isinstance(value, str) and "\0" not in value, path, "应为文本")
    return value.strip()


def _strings(value, path: str) -> tuple[str, ...]:
    _check(isinstance(value, list), path, "应为文本列表")
    items = tuple(_text(item, path) for item in value)
    _check(all(items), path, "包含空文本")
    return items


def _number(value, path: str, limit: int = 2**31 - 1) -> int:
    _check(type(value) is int and 0 <= value <= limit, path, f"应为 0 至 {limit} 的整数")
    return value


def _flag(obj: dict, key: str, path: str, default=False) -> bool:
    value = obj.get(key, default)
    _check(type(value) is bool, f"{path}.{key}", "应为布尔值")
    return value


@dataclass(frozen=True, repr=False)
class Entry:
    uid: int
    keys: tuple[str, ...]
    secondary: tuple[str, ...]
    logic: int
    constant: bool
    case_sensitive: bool
    content: str
    position: str
    order: int
    depth: int
    sticky: int


@dataclass(frozen=True, repr=False)
class Card:
    name: str
    description: str
    personality: str
    scenario: str
    examples: str
    greetings: tuple[str, ...]
    entries: tuple[Entry, ...]
    budget: int
    warnings: tuple[str, ...] = field(default=(), compare=False)

    def render(self, text: str, user: str) -> str:
        # One pass, so a nickname containing a macro never expands a second time.
        values = {"char": self.name, "user": user}
        return _MACRO.sub(lambda match: values[match[1].lower()], text)

    def greeting(self, number: int, user: str) -> str:
        if not 1 <= number <= len(self.greetings):
            raise CardError("开场编号超出范围")
        return self.render(self.greetings[number - 1], user)


def _entry(row: dict, index: int, depth: int) -> Entry:
    path = f"character_book.entries[{index}]"
    ext = row.get("extensions", {})
    _check(isinstance(ext, dict), path + ".extensions")
    _check(not _flag(row, "use_regex", path), path, "不支持正则关键词")
    keys = _strings(row.get("keys", []), path + ".keys")
    constant = _flag(row, "constant", path)
    _check(constant or keys, path + ".keys", "触发条目需要主关键词")
    secondary = _strings(row.get("secondary_keys", []), path + ".secondary_keys")
    selective = _flag(row, "selective", path)
    _check(not selective or secondary, path + ".secondary_keys", "缺少次级关键词")
    logic = _number(ext.get("selectiveLogic", 0), path + ".extensions.selectiveLogic", 3)
    position = row.get("position", "before_char")
    _check(position in ("before_char", "after_char"), path + ".position", "不支持此插入位置")
    content = _text(row.get("content"), path + ".content")
    _check(content, path + ".content", "缺少条目正文")
    for key in ("prevent_recursion", "exclude_recursion"):
        _flag(ext, key, path + ".extensions")
    for key in ("cooldown", "delay"):
        location = f"{path}.extensions.{key}"
        _check(_number(ext.get(key, 0), location) == 0, location, "暂不支持")
    return Entry(
        uid=_number(row.get("id", index), path + ".id"),
        keys=keys,
        secondary=secondary if selective else (),
        logic=logic,
        constant=constant,
        case_sensitive=_flag(row, "case_sensitive", path),
        content=content,
        position=position,
        order=_number(row.get("insertion_order", 100), path + ".insertion_order"),
        depth=_number(ext.get("scan_depth", depth), path + ".extensions.scan_depth", 256),
        sticky=_number(ext.get("sticky", 0), path + ".extensions.sticky", 256),
    )


def _book(book: dict, warnings: list[str]) -> tuple[tuple[Entry, ...], int]:
    _check(isinstance(book, dict), "data.character_book")
    _check(
        not _flag(book, "recursive_scanning", "character_book"),
        "character_book",
        "暂不支持递归扫描",
    )
    depth = _number(book.get("scan_depth", 4), "character_book.scan_depth", 256)
    budget = _number(book.get("token_budget", 0), "character_book.token_budget")
    rows = book.get("entries")
    _check(isinstance(rows, list), "character_book.entries", "应为条目列表")
    entries = []
    ids = set()
    known = {
        "scan_depth",
        "sticky",
        "prevent_recursion",
        "exclude_recursion",
        "selectiveLogic",
        "cooldown",
        "delay",
    }
    for i, row in enumerate(rows):
        path = f"character_book.entries[{i}]"
        _check(isinstance(row, dict), path)
        if not _flag(row, "enabled", path, True):
            continue
        entry = _entry(row, i, depth)
        _check(entry.uid not in ids, path + ".id", "条目标识重复")
        ids.add(entry.uid)
        if row.get("extensions", {}).keys() - known:
            warnings.append(path + " 含未执行的扩展")
        entries.append(entry)
    return tuple(entries), budget


def parse_card(raw: bytes) -> Card:
    """Validate the supported text profile before installation and on each load."""
    _check(len(raw) <= MAX_BYTES, "JSON", "超过 1 MiB")
    try:
        doc = json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_invalid_number
        )
        # Reject lone escaped surrogates as well as invalid UTF-8 on disk.
        json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except CardError:
        raise
    except (ValueError, RecursionError):
        raise CardError("JSON 编码、结构或数值无效") from None
    _check(isinstance(doc, dict) and doc.get("spec") == SPEC, "spec", "需要 chara_card_v3")
    _check(doc.get("spec_version") == "3.0", "spec_version", "需要 3.0")
    data = doc.get("data")
    _check(isinstance(data, dict), "data", "需要角色对象")
    name = _text(data.get("name"), "data.name")
    _check(0 < len(name) <= 64 and name.isprintable(), "data.name", "需要单行名称")
    first = _text(data.get("first_mes", ""), "data.first_mes")
    other = _strings(data.get("alternate_greetings", []), "data.alternate_greetings")
    warnings = []
    for key in (
        "system_prompt",
        "post_history_instructions",
        "group_only_greetings",
        "assets",
        "extensions",
    ):
        if data.get(key):
            warnings.append(f"data.{key} 仅保留原文，不执行")
    entries, budget = _book(data.get("character_book", {"entries": []}), warnings)
    return Card(
        name=name,
        description=_text(data.get("description", ""), "data.description"),
        personality=_text(data.get("personality", ""), "data.personality"),
        scenario=_text(data.get("scenario", ""), "data.scenario"),
        examples=_text(data.get("mes_example", ""), "data.mes_example"),
        greetings=((first,) if first else ()) + other,
        entries=entries,
        budget=budget,
        warnings=tuple(warnings),
    )
