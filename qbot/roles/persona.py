"""Read one validated local or bundled role without merging its files."""

import os
import re
import stat
import tomllib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ..tavern.cards import FILENAME, MAX_BYTES, SPEC, Card, parse_card
from .access import Audience, Rule, parse_access
from .access import valid_name as _valid_name

_MAX_CONTENT_BYTES = 1024 * 1024
_MAX_MODULES = 16
ZHIHU = "mcp__magpie_hub__qbot_zhihu__"
_DIRECT = "mcp__zhihu__"


@contextmanager
def _directory(name: str | Path, parent: int | None = None):
    # Keep the directory open so a concurrent rename cannot redirect a read.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(directory: int, name: str, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file with one link")
        data = source.read(limit + 1)
    if len(data) > limit or b"\x00" in data:
        raise ValueError("Invalid profile data")
    return data


@dataclass(frozen=True)
class Persona:
    prompt: str = field(repr=False)
    qq_reply_policy: bool | None  # None indicates invalid legacy settings.
    provider: str | None = None
    model: str | None = None
    enable: tuple[str, ...] | None = None
    disable: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    source: Path | None = field(default=None, repr=False)
    role_id: str = ""
    display_name: str = ""
    role_state: bool = False
    tavern: Card | None = field(default=None, repr=False)

    def allows_tool(self, name: str) -> bool:
        # Keep the same role grants and exclusions across both Zhihu transports.
        names = {name}
        if name.startswith(ZHIHU):
            names.add(_DIRECT + name.removeprefix(ZHIHU))
        elif name.startswith(_DIRECT):
            names.add(ZHIHU + name.removeprefix(_DIRECT))
        return (self.enable is None or not names.isdisjoint(self.enable)) and names.isdisjoint(self.disable)


def _qq_reply_policy(folder: int, role_id: str) -> bool | None:
    default = role_id == "assistant"
    try:
        raw = _read(folder, "settings.toml", 4096)
        settings = tomllib.loads(raw.decode("utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError, RecursionError):
        return None

    enabled = settings.get("qq_reply_policy", default)
    if settings.keys() - {"qq_reply_policy"} or not isinstance(enabled, bool):
        return None
    return enabled


def load_persona(root: Path) -> Persona | None:
    """Return one complete role, or None when no profile has been selected."""
    with _directory(root) as data_dir:
        try:
            raw = _read(data_dir, "active.toml", 4096)
        except FileNotFoundError:
            return None
        manifest = tomllib.loads(raw.decode("utf-8-sig"))
        profile = manifest.get("id")
        modules = manifest.get("modules")
        if (
            set(manifest) != {"id", "modules"}
            or not _valid_name(profile)
            or not isinstance(modules, list)
            or not 1 <= len(modules) <= _MAX_MODULES
            or not all(map(_valid_name, modules))
            or len(set(modules)) != len(modules)
        ):
            raise ValueError("Invalid profile manifest")

        parts = []
        remaining = _MAX_CONTENT_BYTES
        with _directory(profile, data_dir) as folder:
            for name in modules:
                content = _read(folder, f"{name}.md", remaining)
                remaining -= len(content)
                text = content.decode("utf-8-sig").strip()
                if not text:
                    raise ValueError("Empty profile module")
                parts.append(text)
            policy = _qq_reply_policy(folder, profile)
        return Persona("\n\n".join(parts), policy)


# Public cards live in the plugin's roles/ directory, separate from this package.
_BUNDLED = Path(__file__).resolve().parents[2]
_RESOURCE = re.compile(
    r"(?:[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}/){0,7}[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}\.(?:md|txt)"
)
_TOOL = re.compile(r"[a-zA-Z0-9_.:-]{1,128}")


def _names(values, valid, *, maximum=128):
    if (
        not isinstance(values, list)
        or len(values) > maximum
        or not all(isinstance(v, str) and valid(v) for v in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("Invalid list")
    return tuple(values)


def _options(raw: dict, keys: set[str]) -> dict:
    fields = {
        "features": {"qq_reply_policy", "role_state"},
        "model": {"provider", "model"},
        "tools": {"enable", "disable"},
    }
    if raw.keys() - keys - fields.keys():
        raise ValueError("Unexpected settings")
    for section, allowed in fields.items():
        table = raw.get(section, {})
        if not isinstance(table, dict) or table.keys() - allowed:
            raise ValueError("Invalid settings")
        for key, value in table.items():
            if section == "features" and not isinstance(value, bool):
                raise ValueError("Expected boolean")
            if section == "tools":
                _names(value, _TOOL.fullmatch)
            if section == "model" and not (
                isinstance(value, str)
                and 0 < len(value) <= 160
                and value.isprintable()
                and value.strip() == value
            ):
                raise ValueError("Invalid model setting")
    return raw


def read_config(folder: int) -> dict:
    try:
        raw = _read(folder, "config.toml", 16384)
    except FileNotFoundError:
        return {}
    config = _options(tomllib.loads(raw.decode("utf-8-sig")), {"default_role"})
    if not _valid_name(config.get("default_role", "assistant")):
        raise ValueError("Invalid default role")
    return config


def read_card(folder: int, role_id: str) -> tuple[dict, dict[str, bytes]]:
    raw = tomllib.loads(_read(folder, "role.toml", 16384).decode("utf-8-sig"))
    card = _options(raw, {"id", "name", "modules", "resources", "format"})
    name = card.get("name", role_id)
    if (
        not _valid_name(role_id)
        or card.get("id") != role_id
        or not (
            isinstance(name, str)
            and name.isprintable()
            and name.strip()
            and len(name) <= 64
        )
    ):
        raise ValueError("Invalid role")
    _names(card.get("resources", []), _RESOURCE.fullmatch)
    if "format" in card:
        if card["format"] != SPEC or "modules" in card:
            raise ValueError("Invalid card format")
        return card, {FILENAME: _read(folder, FILENAME, MAX_BYTES)}
    modules = _names(card.get("modules"), _valid_name, maximum=_MAX_MODULES)
    if not modules:
        raise ValueError("Missing prompts")
    prompts = {}
    with _directory("prompts", folder) as directory:
        remaining = _MAX_CONTENT_BYTES
        for module in modules:
            filename = module + ".md"
            data = _read(directory, filename, remaining)
            remaining -= len(data)
            if not data.decode("utf-8-sig").strip():
                raise ValueError("Empty prompt")
            prompts["prompts/" + filename] = data
    return card, prompts


def read_resource(folder: int, path: str) -> bytes:
    if not isinstance(path, str) or not _RESOURCE.fullmatch(path):
        raise ValueError("Invalid resource path")
    *parts, filename = path.split("/")
    with ExitStack() as stack:
        for name in ("resources", *parts):
            folder = stack.enter_context(_directory(name, folder))
        data = _read(folder, filename, _MAX_CONTENT_BYTES)
        data.decode("utf-8-sig")
        return data


def resource_text(role: Persona, path: str) -> str:
    if role.source is None or path not in role.resources:
        raise ValueError("Unknown resource")
    with (
        _directory(role.source) as root,
        _directory("roles", root) as roles,
        _directory(role.role_id, roles) as folder,
    ):
        return read_resource(folder, path).decode("utf-8-sig")


def _load_card(root: Path, base: int, role_id: str, config: dict) -> Persona | None:
    # Only an absent role can fall through. A broken local card must never
    # take prompt modules, permissions or assets from a different source.
    with ExitStack() as stack:
        try:
            roles = stack.enter_context(_directory("roles", base))
            folder = stack.enter_context(_directory(role_id, roles))
        except FileNotFoundError:
            return None
        card, prompts = read_card(folder, role_id)

    def settings(section):
        return config.get(section, {}) | card.get(section, {})

    features = settings("features")
    tools = settings("tools")
    model = settings("model")
    tavern = parse_card(prompts[FILENAME]) if FILENAME in prompts else None
    return Persona(
        tavern=tavern,
        prompt="" if tavern else "\n\n".join(
            data.decode("utf-8-sig").strip() for data in prompts.values()
        ),
        qq_reply_policy=features.get("qq_reply_policy", role_id == "assistant"),
        role_state=features.get("role_state", False),
        provider=model.get("provider"),
        model=model.get("model"),
        enable=tuple(tools["enable"]) if "enable" in tools else None,
        disable=tuple(tools.get("disable", ())),
        resources=tuple(card.get("resources", ())),
        source=root,
        role_id=role_id,
        display_name=card.get("name", tavern.name if tavern else ""),
    )


def read_access(folder: int) -> dict[str, Rule]:
    try:
        raw = _read(folder, "access.toml", 65536)
    except FileNotFoundError:
        return {}
    return parse_access(raw)


@contextmanager
def _library(data_dir: Path):
    # Pin settings, access rules and cards to the same installed snapshot.
    with ExitStack() as stack:
        try:
            base = stack.enter_context(_directory(data_dir / "library"))
        except FileNotFoundError:
            yield None, {}, {}
        else:
            yield base, read_config(base), read_access(base)


def _allowed(role_id: str, rules: dict[str, Rule], audience: Audience) -> bool:
    rule = rules.get(role_id)
    # Only the default assistant ships enabled on an unconfigured installation.
    return role_id == "assistant" if rule is None else rule.allows(audience)


def _find_card(data_dir, base, bundled, role_id, config):
    if base is not None:
        role = _load_card(data_dir / "library", base, role_id, config)
        if role is not None:
            return role
    with _directory(bundled) as folder:
        return _load_card(bundled, folder, role_id, config)


def resolve_role(
    data_dir: Path,
    selected: str | None = None,
    *,
    bundled: Path = _BUNDLED,
    audience: Audience | None = None,
    strict: bool = False,
) -> Persona:
    """Check before opening a card. Offline installation validates all cards."""
    if selected is not None and not _valid_name(selected):
        raise ValueError("Invalid role ID")
    with _library(data_dir) as (base, config, rules):
        if base is None and selected is None:
            legacy = load_persona(data_dir)
            if legacy is not None:
                return legacy
        default = config.get("default_role", "assistant")
        choices = [selected or default]
        if audience is not None and not (strict and selected):
            choices.extend([default, "assistant"])
        for role_id in dict.fromkeys(choices):
            if audience is not None and not _allowed(role_id, rules, audience):
                continue
            role = _find_card(data_dir, base, bundled, role_id, config)
            if role is not None:
                return role
    raise ValueError("Role unavailable")


def visible_roles(data_dir: Path, audience: Audience) -> list[str]:
    with _library(data_dir) as (base, config, rules):
        entries = []
        for role_id in sorted({"assistant", *rules}):
            if not _allowed(role_id, rules, audience):
                continue
            role = _find_card(data_dir, base, _BUNDLED, role_id, config)
            if role is not None:
                label = role_label(role)
                if role.tavern and role.tavern.greetings:
                    label += f" · {len(role.tavern.greetings)} 个开场"
                entries.append(label)
        return entries


def role_label(role: Persona) -> str:
    if not role.role_id:
        return "默认角色"
    if role.display_name and role.display_name != role.role_id:
        return f"{role.role_id}（{role.display_name}）"
    return role.role_id
