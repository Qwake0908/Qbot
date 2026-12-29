"""Read portable Character Card V3 text without interpreting scripts or paths."""

import json
import re
from dataclasses import dataclass, field

from .conditions import Condition, parse_condition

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
    cooldown: int = 0
    delay: int = 0
    conditions: tuple[Condition, ...] = ()
    group: str = ""
    group_weight: int = 0
    prevent_recursion: bool = False
    exclude_recursion: bool = False
    inject_depth: int = 0
    inject_role: str = "system"
    all_keys: bool = False
    sensitivity: int = 100


@dataclass(frozen=True, repr=False)
class Book:
    entries: tuple[Entry, ...]
    budget: int = 0
    recursive: bool = False
    warnings: tuple[str, ...] = field(default=(), compare=False)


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
    recursive: bool = False
    group_greetings: tuple[str, ...] = ()
    system_prompt: str = ""
    after_history: str = ""
    version: str = ""

    @property
    def book(self) -> Book:
        return Book(self.entries, self.budget, self.recursive)

    def render(self, text: str, user: str) -> str:
        # One pass, so a nickname containing a macro never expands a second time.
        values = {"char": self.name, "user": user}
        return _MACRO.sub(lambda match: values[match[1].lower()], text)

    def openings(self, group=False) -> tuple[str, ...]:
        return self.greetings + self.group_greetings if group else self.greetings

    def greeting(self, number: int, user: str, group=False) -> str:
        choices = self.openings(group)
        if not 1 <= number <= len(choices):
            raise CardError("开场编号超出范围")
        return self.render(choices[number - 1], user)


_ALIASES = {
    "key": "keys",
    "keysecondary": "secondary_keys",
    "uid": "id",
    "order": "insertion_order",
    "caseSensitive": "case_sensitive",
    "scanDepth": "scan_depth",
    "groupWeight": "group_weight",
    "excludeRecursion": "exclude_recursion",
    "preventRecursion": "prevent_recursion",
    "match_sensitivity": "sensitivity",
    "secondaryKeys": "secondary_keys",
}
_RULE_KEYS = {
    "scan_depth",
    "sticky",
    "prevent_recursion",
    "exclude_recursion",
    "selectiveLogic",
    "cooldown",
    "delay",
    "conditions",
    "condition",
    "group",
    "group_weight",
    "position",
    "depth",
    "role",
    "all_keys",
    "sensitivity",
    "case_sensitive",
}


def _normalize(row: dict, path: str, warnings: list[str], advanced: bool) -> dict:
    ext = row.get("extensions", {})
    _check(isinstance(ext, dict), path + ".extensions")
    if ext.keys() - (_RULE_KEYS | _ALIASES.keys()):
        warnings.append(path + " 含未执行的扩展")
    # Accept native book keys and CC extensions without granting any other field semantics.
    result = dict(row)
    if advanced:
        # Standalone books may use null to inherit the scanner's defaults.
        for key in ("scan_depth", "case_sensitive", "sticky", "cooldown", "delay", "depth", "role"):
            if result.get(key) is None:
                result.pop(key, None)
        for source, key in _ALIASES.items():
            if source in row and row[source] is not None:
                result.setdefault(key, row[source])
        for source, value in ext.items():
            key = _ALIASES.get(source, source)
            if key in _RULE_KEYS and value is not None:
                result[key] = value
    else:
        for key in (
            "scan_depth",
            "sticky",
            "selectiveLogic",
            "cooldown",
            "delay",
            "prevent_recursion",
            "exclude_recursion",
        ):
            if key in ext:
                result[key] = ext[key]
    return result


def _placement(row: dict, path: str, content: str, advanced: bool):
    position = row.get("position", "before_char")
    depth, role = row.get("depth", 0), row.get("role", "system")
    if advanced:
        if type(position) is int:
            position = {0: "before_char", 1: "after_char", 4: "depth"}.get(position)
        if type(role) is int:
            role = {0: "system", 1: "user", 2: "assistant"}.get(role)
        while content.startswith(("@@depth", "@@role")):
            directive, _, content = content.partition("\n")
            key, _, value = directive.strip().partition(" ")
            value = value.strip()
            _check(key in ("@@depth", "@@role"), path, "插入指令无效")
            if key == "@@depth":
                _check(re.fullmatch("[0-9]{1,3}", value), path, "深度无效")
                depth = int(value)
            else:
                role = value
            position = "depth"
            content = content.strip()
    allowed = (
        ("before_char", "after_char", "depth", "system_end", "user_prefix")
        if advanced
        else ("before_char", "after_char")
    )
    _check(position in allowed, path + ".position", "不支持此插入位置")
    if position == "depth":
        depth = _number(depth, path + ".depth", 256)
        _check(role in ("system", "assistant", "user"), path + ".role", "插入身份无效")
    else:
        depth, role = 0, "system"
    _check(content, path + ".content", "缺少条目正文")
    return position, depth, role, content


def _entry(row: dict, index: int, depth: int, advanced: bool) -> Entry:
    path = f"character_book.entries[{index}]"
    _check(not _flag(row, "use_regex", path), path, "不支持正则关键词")
    keys = _strings(row.get("keys", []), path + ".keys")
    constant = _flag(row, "constant", path)
    _check(constant or keys, path + ".keys", "触发条目需要主关键词")
    secondary = _strings(row.get("secondary_keys", []), path + ".secondary_keys")
    selective = _flag(row, "selective", path)
    if (
        selective
        and not secondary
        and advanced
        and ("keysecondary" in row or row.get("secondary_keys") == [])
    ):
        # A native ST export can leave the switch on with no secondary keys.
        selective = False
    _check(not selective or secondary, path + ".secondary_keys", "缺少次级关键词")
    _check(
        len(keys) + len(secondary) <= 256 and all(len(x) <= 512 for x in keys + secondary),
        path,
        "关键词过多或过长",
    )
    content = _text(row.get("content"), path + ".content")
    position, at, role, content = _placement(row, path, content, advanced)
    timer = {}
    for key in ("cooldown", "delay", "sticky"):
        value = _number(row.get(key, 0), path + "." + key, 100000 if key == "delay" else 256)
        _check(advanced or key == "sticky" or not value, path + "." + key, "需要启用高级规则")
        timer[key] = value
    conditions = row.get("conditions", row.get("condition", []))
    if isinstance(conditions, str):
        conditions = [conditions] if conditions.strip() else []
    items = _strings(conditions, path + ".conditions")
    _check(len(items) <= 16, path, "条件过多")
    try:
        rules = tuple(map(parse_condition, items))
    except ValueError:
        raise CardError(path + ".conditions 条件语法无效") from None
    group = _text(row.get("group", ""), path + ".group")
    _check(len(group) <= 64 and (not group or group.isprintable()), path + ".group")
    sensitivity = _number(row.get("sensitivity", 100), path + ".sensitivity", 100)
    _check(sensitivity >= 50, path + ".sensitivity", "应在 50 至 100 之间")
    return Entry(
        uid=_number(row.get("id", index), path + ".id"),
        keys=keys,
        secondary=secondary if selective else (),
        logic=_number(row.get("selectiveLogic", 0), path + ".selectiveLogic", 3),
        constant=constant,
        case_sensitive=_flag(row, "case_sensitive", path),
        content=content,
        position=position,
        order=_number(row.get("insertion_order", 100), path + ".insertion_order"),
        depth=_number(row.get("scan_depth", depth), path + ".scan_depth", 256),
        conditions=rules,
        group=group,
        group_weight=_number(row.get("group_weight", 0), path + ".group_weight"),
        prevent_recursion=_flag(row, "prevent_recursion", path),
        exclude_recursion=_flag(row, "exclude_recursion", path),
        inject_depth=at,
        inject_role=role,
        all_keys=_flag(row, "all_keys", path),
        sensitivity=sensitivity,
        **timer,
    )


def parse_book(book: dict, *, advanced: bool = True) -> Book:
    _check(isinstance(book, dict), "data.character_book")
    recursive = _flag(book, "recursive_scanning", "character_book")
    _check(advanced or not recursive, "character_book", "递归扫描需要高级规则")
    depth = _number(book.get("scan_depth", 4), "character_book.scan_depth", 256)
    budget = _number(book.get("token_budget", 0), "character_book.token_budget")
    rows = book.get("entries")
    if advanced and isinstance(rows, dict):
        rows = list(rows.values())
    _check(
        isinstance(rows, list) and len(rows) <= 2048,
        "character_book.entries",
        "应为不超过 2048 条的列表",
    )
    entries, warnings, ids = [], [], set()
    for i, source in enumerate(rows):
        path = f"character_book.entries[{i}]"
        _check(isinstance(source, dict), path)
        if not _flag(source, "enabled", path, True) or _flag(source, "disable", path):
            continue
        row = _normalize(source, path, warnings, advanced)
        entry = _entry(row, i, depth, advanced)
        _check(entry.uid not in ids, path + ".id", "条目标识重复")
        ids.add(entry.uid)
        entries.append(entry)
    return Book(tuple(entries), budget, recursive, tuple(warnings))


def json_object(raw: bytes) -> dict:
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
    _check(isinstance(doc, dict), "JSON", "需要对象")
    return doc


def native_fields(data: dict) -> dict:
    """Only text and paired dialogue. Ignore all tool, skill and authorization metadata."""
    dialogs = data.get("begin_dialogs") or []
    _check(
        isinstance(dialogs, list)
        and len(dialogs) % 2 == 0
        and all(isinstance(x, str) for x in dialogs),
        "人格预设对话应为成对文本",
    )
    examples = [
        "<START>\n{{user}}: " + left + "\n{{char}}: " + right
        for left, right in zip(dialogs[::2], dialogs[1::2], strict=True)
    ]
    return {
        "name": data.get("persona_id", data.get("name")),
        "description": data.get("system_prompt", data.get("prompt")),
        "mes_example": "\n".join(examples),
    }


def parse_card(raw: bytes, *, advanced: bool = False) -> Card:
    """The strict portable subset is also available independently of the runtime."""
    doc = json_object(raw)
    _check(doc.get("spec") == SPEC, "spec", "需要 chara_card_v3")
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
            mode = (
                "需本地显式启用"
                if key in ("system_prompt", "post_history_instructions")
                else "仅保留原文，不执行"
            )
            if advanced and key == "group_only_greetings":
                mode = "仅在群聊提供"
            warnings.append(f"data.{key} {mode}")
    book = parse_book(data.get("character_book", {"entries": []}), advanced=advanced)
    version = data.get("character_version")
    return Card(
        name=name,
        version=version
        if isinstance(version, str) and re.fullmatch(r"[a-zA-Z0-9._+-]{1,32}", version)
        else "",
        description=_text(data.get("description", ""), "data.description"),
        personality=_text(data.get("personality", ""), "data.personality"),
        scenario=_text(data.get("scenario", ""), "data.scenario"),
        examples=_text(data.get("mes_example", ""), "data.mes_example"),
        greetings=((first,) if first else ()) + other,
        entries=book.entries,
        budget=book.budget,
        recursive=book.recursive,
        group_greetings=_strings(data.get("group_only_greetings", []), "data.group_only_greetings"),
        system_prompt=_text(data.get("system_prompt", ""), "data.system_prompt"),
        after_history=_text(
            data.get("post_history_instructions", ""), "data.post_history_instructions"
        ),
        warnings=tuple(warnings) + book.warnings,
    )
