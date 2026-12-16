"""Choose AstrBot's native Skill list for the current pipeline message."""

from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context

from .role_access import valid_name


def _bindings(entries: list[str]) -> dict[str, str]:
    if not isinstance(entries, list):
        raise ValueError("Expected a list of Skill bindings")
    result = {}
    for entry in entries:
        if not isinstance(entry, str):
            raise ValueError("Expected a Skill binding")
        role, _, profile = entry.partition("=")
        role, profile = role.strip(), profile.strip()
        if (
            (role != "*" and not valid_name(role))
            or not profile
            or not profile.isprintable()
            or role in result
        ):
            raise ValueError("Invalid or duplicate Skill binding")
        result[role] = profile
    if "*" not in result:
        raise ValueError("An empty default Skill list is required")
    return result


def _skill_list(context: Context, name: str) -> list | None:
    profile = context.persona_manager.get_persona_v3_by_id(name)
    if (
        not profile
        or profile["name"] != name
        or profile["prompt"]
        or profile.get("begin_dialogs")
        or profile.get("_begin_dialogs_processed")
        or profile.get("custom_error_message")
        or profile.get("tools") is not None
        or not isinstance(profile.get("skills"), list)
    ):
        return None
    return profile["skills"]


def select_skills(
    context: Context, event: AstrMessageEvent, role_id: str, entries: list[str]
) -> bool:
    """Return False if a role-specific list had to fall back to the empty list."""
    from astrbot.core.config.snapshot import AstrBotConfigSnapshot

    bindings = _bindings(entries)
    empty = bindings["*"]
    # No persona and skills=None both advertise *all* active local skills.
    if _skill_list(context, empty) != []:
        raise ValueError("Missing or unsafe default Skill list")
    name = bindings.get(role_id, empty)
    valid = name == empty or _skill_list(context, name) is not None
    snapshot = context.get_config(umo=event.unified_msg_origin)
    # Outside a message pipeline get_config can return a shared profile.
    if not isinstance(snapshot, AstrBotConfigSnapshot):
        raise ValueError("No message snapshot")
    agent = snapshot["agent"]
    if agent["runtime"] != "astrbot":
        raise ValueError("Unsupported agent runtime")
    persona = agent["config"].setdefault("persona", {})
    persona["persona_id"] = name if valid else empty
    return valid
