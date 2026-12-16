"""Runtime role visibility, independent of the public export manifest."""

import re
import tomllib
from dataclasses import dataclass

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def valid_name(value: object) -> bool:
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


@dataclass(frozen=True)
class Audience:
    platform: str
    user: str | None = None
    group: str | None = None
    admin: bool = False


@dataclass(frozen=True)
class Rule:
    enabled: bool
    visibility: str
    platforms: frozenset[str]
    users: frozenset[str]
    groups: frozenset[str]

    def allows(self, audience: Audience) -> bool:
        if not self.enabled or audience.platform not in self.platforms:
            return False
        if self.visibility == "public":
            return True
        if audience.group is not None:
            return self.visibility == "restricted" and audience.group in self.groups
        if audience.user is None:
            return False
        if self.visibility == "private" and audience.admin:
            return True
        return audience.user in self.users


def _values(table, key, valid):
    values = table.get(key, [])
    if (
        not isinstance(values, list)
        or not all(isinstance(item, str) and valid(item) for item in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("Invalid access list")
    return frozenset(values)


def _principal(value: str) -> bool:
    instance, _, target = value.partition(":")
    return bool(
        instance
        and target
        and ":" not in target
        and value.isprintable()
        and instance.strip() == instance
        and target.strip() == target
    )


def parse_access(raw: bytes) -> dict[str, Rule]:
    doc = tomllib.loads(raw.decode("utf-8-sig"))
    roles = doc.get("roles", {})
    if doc.keys() - {"roles"} or not isinstance(roles, dict):
        raise ValueError("Invalid access manifest")
    result = {}
    for name, table in roles.items():
        if (
            not valid_name(name)
            or not isinstance(table, dict)
            or table.keys() - {"enabled", "visibility", "platforms", "users", "groups"}
        ):
            raise ValueError("Invalid access rule")
        enabled = table.get("enabled", False)
        visibility = table.get("visibility", "private" if not enabled else None)
        platforms = _values(table, "platforms", valid_name)
        users = _values(table, "users", _principal)
        groups = _values(table, "groups", _principal)
        if (
            not isinstance(enabled, bool)
            or visibility not in ("public", "restricted", "private")
            or (enabled and not platforms)
            or (visibility == "public" and (users or groups))
            or (visibility == "private" and groups)
        ):
            raise ValueError("Invalid access scope")
        result[name] = Rule(enabled, visibility, platforms, users, groups)
    return result
