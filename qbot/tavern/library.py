"""Resolve only the local assets explicitly granted to an authorized card."""

import re
import tomllib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from ..roles.access import valid_name
from ..roles.files import _directory, _read
from .cards import MAX_BYTES, Book, CardError, json_object, parse_book

_DOCUMENT = re.compile(r"(?:[a-z][a-z0-9_-]{0,63}/)?[a-z][a-z0-9_-]{0,63}\.(md|txt)")
_NATIVE = re.compile(r"kb:[\w. -]{1,80}(?:/[\w. -]{1,128})?")
_TABLE_BYTES = 65536
_TABLE_KEYS = {"defaults", "roles", "groups", "styles"}
_PROVIDERS = {"memory_provider", "summary_provider", "embedding_provider", "decision_provider"}
_SWITCHES = {"card_instructions", "stable_prefix", "embedded", "examples", "auto_compact"}
_OPTIONS = (
    _SWITCHES
    | _PROVIDERS
    | {
        "preset",
        "presets",
        "books",
        "book_match",
        "materials",
        "documents",
        "memory",
        "mode",
        "budgets",
        "compact_threshold",
        "keep_turns",
        "style",
        "scene",
        "scenes",
        "placement",
        "native_persona",
    }
)
MODES = {
    "默认": "",
    "轻量陪聊": "围绕当下互动。回应简短自然，一次只推进一个话题。",
    "长篇冒险": "保持地点、目标、线索与因果连贯。让行动产生后果，保留玩家的决定权。",
    "群聊推理": "区分每位发言者及其所知，分别记录已知事实和猜测，不替玩家揭晓答案。",
    "电影群像": "围绕同一场景交替聚焦人物。让动作与简短对白呈现各自立场，保持空间连续。",
}
MEMORY_MODES = ("off", "manual", "review", "auto")


@dataclass(frozen=True)
class Budgets:
    total: int = 8192
    examples: int = 2048
    books: int = 2048
    materials: int = 512
    documents: int = 1024
    memory: int = 1024
    summary: int = 768


@dataclass(frozen=True, repr=False)
class BookMatch:
    mode: str = "keyword"
    provider: str = ""
    threshold: float = 0.50
    keyword_bonus: float = 0.10
    limit: int = 2
    query_prefix: str = ""
    passage_prefix: str = ""
    selective_exclude: tuple[str, ...] = ()

    def excludes_selective(self, prompt: str) -> bool:
        if not self.selective_exclude:
            return False
        text = prompt.casefold()
        return any(term.casefold() in text for term in self.selective_exclude)


@dataclass(frozen=True, repr=False)
class Material:
    category: str
    uid: str
    content: str
    keys: tuple[str, ...]
    secondary: tuple[str, ...]
    dimension: str
    weight: int
    constant: bool

    @property
    def ref(self):
        return f"{self.category}/{self.uid}"


@dataclass(frozen=True, repr=False)
class Profile:
    presets: tuple[tuple[str, str], ...] = ()
    preset: str = ""
    scenes: tuple[tuple[str, str], ...] = ()
    scene: str = ""
    books: tuple[tuple[str, Book], ...] = ()
    book_match: BookMatch = BookMatch()
    materials: tuple[Material, ...] = ()
    documents: tuple[tuple[str, str], ...] = ()
    native: tuple[str, ...] = ()
    groups: tuple[tuple[str, tuple[str, ...]], ...] = ()
    styles: tuple[tuple[str, tuple[str, ...]], ...] = ()
    style: str = ""
    mode: str = "默认"
    memory: str = "manual"
    memory_provider: str = ""
    embedding_provider: str = ""
    summary_provider: str = ""
    decision_provider: str = ""
    native_persona: str = ""
    budgets: Budgets = Budgets()
    compact_threshold: int = 16000
    keep_turns: int = 2
    auto_compact: bool = False
    stable_prefix: bool = True
    card_instructions: bool = False
    embedded: bool = True
    examples: bool = True
    placement: str = "card"

    @property
    def book_provider(self) -> str:
        if self.book_match.mode == "keyword" or not self.budgets.books:
            return ""
        return self.book_match.provider or self.embedding_provider

    @property
    def book_mode_label(self) -> str:
        if not self.budgets.books or not (self.embedded or self.books):
            return "已关闭"
        if self.book_match.mode == "keyword":
            return "关键词"
        if not self.book_provider:
            return "关键词（未配置向量）"
        return {"semantic": "语义", "hybrid": "混合"}[self.book_match.mode]

    def mounted_books(self, card) -> dict[str, Book]:
        return ({"card": card.book} if self.embedded else {}) | dict(self.books)


def _require(value, message="酒馆配置字段无效"):
    if not value:
        raise CardError(message)


def _list(values, valid=valid_name, limit=64) -> tuple[str, ...]:
    _require(
        isinstance(values, list)
        and len(values) <= limit
        and all(isinstance(v, str) and valid(v) for v in values)
        and len(set(values)) == len(values),
        "酒馆配置列表无效或含重复项",
    )
    return tuple(values)


def _table(raw: bytes) -> dict:
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise CardError("酒馆配置 TOML 无效") from None
    _require(data.keys() <= _TABLE_KEYS and all(isinstance(x, dict) for x in data.values()))
    for section in ("roles", "groups", "styles"):
        _require(all(valid_name(name) for name in data.get(section, {})))
    return data


def _terms(values):
    return _list(values, lambda s: s.isprintable() and s.strip() == s and 1 <= len(s) <= 64)


def _materials(name: str, payload: bytes) -> list[Material]:
    rows = json_object(payload).get("entries")
    _require(isinstance(rows, list) and len(rows) <= 512, "素材需要 entries 列表")
    ids = set()
    result = []
    for row in rows:
        _require(
            isinstance(row, dict)
            and row.keys()
            <= {"id", "content", "keys", "secondary", "enabled", "dimension", "weight", "constant"}
        )
        uid = row.get("id")
        _require(valid_name(uid) and uid not in ids, "素材标识无效或重复")
        ids.add(uid)
        enabled, constant = row.get("enabled", True), row.get("constant", False)
        _require(isinstance(enabled, bool) and isinstance(constant, bool))
        if not enabled:
            continue
        text, dimension, weight = row.get("content"), row.get("dimension", ""), row.get("weight", 0)
        _require(isinstance(text, str) and 1 <= len(text.strip()) <= 2048 and "\0" not in text)
        _require(dimension == "" or valid_name(dimension))
        _require(type(weight) is int and 0 <= weight <= 100)
        keys = _terms(row.get("keys", []))
        _require(keys or constant or dimension, "素材需要关键词、常驻规则或风格维度")
        result.append(
            Material(
                name,
                uid,
                text.strip(),
                keys,
                _terms(row.get("secondary", [])),
                dimension,
                weight,
                constant,
            )
        )
    return result


def _grants(data: dict, role: str) -> dict:
    base = data.get("defaults", {})
    custom = data.get("roles", {}).get(role, {})
    _require(isinstance(custom, dict) and base.keys() | custom.keys() <= _OPTIONS)
    result = base | custom
    for name in ("budgets", "book_match"):
        _require(isinstance(base.get(name, {}), dict) and isinstance(custom.get(name, {}), dict))
        result[name] = base.get(name, {}) | custom.get(name, {})
    return result


def _book_match(settings: dict) -> BookMatch:
    _require(settings.keys() <= BookMatch.__dataclass_fields__.keys(), "未知世界书匹配选项")
    settings["selective_exclude"] = _terms(settings.get("selective_exclude", []))
    match = BookMatch(**settings)
    _require(match.mode in ("keyword", "semantic", "hybrid"), "世界书匹配模式无效")
    _require(type(match.limit) is int and 1 <= match.limit <= 64, "世界书召回条数无效")
    for value in (match.threshold, match.keyword_bonus):
        _require(type(value) in (int, float) and 0 <= value <= 1, "世界书匹配分值无效")
    for value in (match.provider, match.query_prefix, match.passage_prefix):
        _require(isinstance(value, str) and len(value) <= 160 and value.isprintable())
    _require(match.provider.strip() == match.provider, "世界书向量提供商标识无效")
    return match


def _documents(grants: dict, groups: dict) -> tuple[str, ...]:
    result = {}
    for src in _list(grants.get("documents", []), lambda s: len(s) <= 216, 256):
        if src.startswith("grp:"):
            _require(src[4:] in groups, "未声明的文档组")
            result.update(dict.fromkeys(_list(groups[src[4:]], _DOCUMENT.fullmatch, 256)))
        else:
            _require(
                (_NATIVE.fullmatch(src) and ".." not in src) or _DOCUMENT.fullmatch(src),
                "文档引用无效",
            )
            result[src] = None
    _require(len(result) <= 256, "文档过多")
    return tuple(result)


def _profile(data: dict, role: str, read) -> Profile:
    settings = _grants(data, role)
    settings["book_match"] = _book_match(settings["book_match"])
    for key in settings.keys() & _SWITCHES:
        _require(type(settings[key]) is bool)
    for key in settings.keys() & (_PROVIDERS | {"native_persona"}):
        value = settings[key]
        _require(
            isinstance(value, str)
            and len(value) <= 160
            and value.strip() == value
            and (not value or value.isprintable())
        )
    limits = settings["budgets"]
    _require(limits.keys() <= Budgets.__dataclass_fields__.keys())
    for key, value in limits.items():
        _require(type(value) is int and (128 if key == "total" else 0) <= value <= 131072)
    settings["budgets"] = Budgets(**limits)
    for key, low, high in (("compact_threshold", 128, 1000000), ("keep_turns", 1, 100)):
        if key in settings:
            _require(type(settings[key]) is int and low <= settings[key] <= high)
    _require(settings.get("memory", "manual") in MEMORY_MODES)
    _require(settings.get("placement", "card") in ("card", "system_end", "user_prefix"))
    _require(isinstance(settings.get("mode", ""), str) and settings.get("mode", "默认") in MODES)

    def text(path: str) -> str:
        body = read(path).decode("utf-8-sig").strip()
        _require(body, "酒馆素材为空")
        return body

    for kind in ("preset", "scene"):
        default = settings.get(kind, "")
        granted = _list(settings.get(kind + "s", [default] if default else []))
        _require(default == "" or default in granted, "默认预设或场景不在授权列表中")
        settings[kind + "s"] = tuple((x, text(f"{kind}s/{x}.md")) for x in granted)
    books = _list(settings.get("books", []), limit=32)
    _require("card" not in books, "card 保留给内嵌世界书")
    settings["books"] = tuple((x, parse_book(json_object(read(f"books/{x}.json")))) for x in books)
    settings["materials"] = tuple(
        item
        for name in _list(settings.get("materials", []))
        for item in _materials(name, read(f"materials/{name}.json"))
    )
    lookup = {m.ref: m for m in settings["materials"]}
    styles = {}
    for name, refs in data.get("styles", {}).items():
        items = _list(refs, lambda s: len(s.split("/")) == 2 and all(map(valid_name, s.split("/"))))
        if set(items) <= lookup.keys():
            dimensions = {lookup[ref].dimension for ref in items}
            _require(
                "" not in dimensions and len(dimensions) == len(items),
                "风格内同一维度只能选择一条素材",
            )
            styles[name] = items
    settings["styles"] = tuple(styles.items())
    default_style = settings.get("style", "")
    _require(
        default_style == "" or (isinstance(default_style, str) and default_style in styles),
        "风格引用了未授权或缺失的素材",
    )
    sources = _documents(settings, data.get("groups", {}))
    settings["groups"] = tuple(
        (src, tuple(data["groups"][src[4:]]))
        for src in settings.get("documents", [])
        if src.startswith("grp:")
    )
    settings["documents"] = tuple(
        (x, text("documents/" + x)) for x in sources if not x.startswith("kb:")
    )
    settings["native"] = tuple(x for x in sources if x.startswith("kb:"))
    return Profile(**settings)


def _asset(folder, path):
    *parents, name = path.split("/")
    with ExitStack() as stack:
        for part in parents:
            folder = stack.enter_context(_directory(part, folder))
        return _read(folder, name, MAX_BYTES)


def read_profile(root: int, role: str) -> Profile:
    """Fail closed on incomplete grants. Missing optional directory keeps card-only defaults."""
    with ExitStack() as stack:
        try:
            folder = stack.enter_context(_directory("tavern", root))
        except FileNotFoundError:
            return Profile()
        remaining = 8 * MAX_BYTES

        def read(path):
            nonlocal remaining
            raw = _asset(folder, path)
            remaining -= len(raw)
            _require(remaining >= 0, "单角色酒馆资料超过 8 MiB")
            return raw

        return _profile(_table(_read(folder, "settings.toml", _TABLE_BYTES)), role, read)


def copy_assets(folder: int, target: Path, roles: set[str]) -> None:
    """Installer allowlist. Unreferenced files and configuration outside this folder stay put."""
    raw = _read(folder, "settings.toml", _TABLE_BYTES)
    data = _table(raw)
    _require(data.get("roles", {}).keys() <= roles, "酒馆配置引用了不存在的 V3 角色")
    target.mkdir()
    (target / "settings.toml").write_bytes(raw)
    assets = {}
    remaining = 32 * MAX_BYTES

    def read(path):
        nonlocal remaining
        if path not in assets:
            payload = _asset(folder, path)
            remaining -= len(payload)
            _require(remaining >= 0, "酒馆资料总量超过 32 MiB")
            dest = target / path
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_bytes(payload)
            assets[path] = payload
        return assets[path]

    styles = set()
    for role in ("", *sorted(data.get("roles", {}))):
        styles.update(dict(_profile(data, role, read).styles))
    _require(data.get("styles", {}).keys() <= styles, "存在无可用角色的风格绑定")
