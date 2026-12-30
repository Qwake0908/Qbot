"""Per-story choices can only narrow operator grants, never create file/provider access."""

from dataclasses import replace

from .library import MEMORY_MODES, MODES, Profile
from .memory import StoryError

SELECTORS = {"预设": "preset", "风格": "style", "场景": "scene"}
MOUNTS = {"世界书": "books", "文档": "documents", "素材": "materials"}
SWITCHES = {"示例": "examples", "稳定前缀": "stable_prefix", "自动整理": "auto_compact"}
MEMORY = {"关闭": "off", "手动": "manual", "审核": "review", "自动": "auto"}
GAMEPLAY = {
    "轻量陪聊": {"examples": True, "stable_prefix": True, "auto_compact": False},
    "长篇冒险": {"examples": True, "stable_prefix": True, "auto_compact": True},
    "群聊推理": {"examples": False, "stable_prefix": True, "auto_compact": True},
    "电影群像": {"examples": True, "stable_prefix": False, "auto_compact": True},
    "默认": {},
}


def mounts(profile: Profile, key: str) -> list[str]:
    if key == "books":
        return (["card"] if profile.embedded else []) + list(dict(profile.books))
    if key == "documents":
        return list(dict(profile.documents)) + list(profile.native)
    return list(dict.fromkeys(x.category for x in profile.materials))


def effective(profile: Profile, options: dict) -> Profile:
    result = {}
    for key in SELECTORS.values():
        choice = options.get(key, getattr(profile, key))
        result[key] = choice if choice in dict(getattr(profile, key + "s")) else ""
    if options.get("mode") in MODES:
        result["mode"] = options["mode"]
    for key in SWITCHES.values():
        if type(options.get(key)) is bool:
            result[key] = options[key]
    if profile.memory != "off" and options.get("memory") in MEMORY_MODES:
        result["memory"] = options["memory"]
    for key in ("books", "documents"):
        disabled = options.get("disabled_" + key, [])
        result[key] = tuple(item for item in getattr(profile, key) if item[0] not in disabled)
        if key == "books":
            result["embedded"] = profile.embedded and "card" not in disabled
        else:
            result["native"] = tuple(x for x in profile.native if x not in disabled)
    result["materials"] = tuple(
        m
        for m in profile.materials
        if m.category not in options.get("disabled_materials", [])
        and m.ref not in options.get("disabled_materials", [])
    )
    if result["style"]:
        refs = dict(profile.styles)[result["style"]]
        if not set(refs) <= {m.ref for m in result["materials"]}:
            result["style"] = ""
    return replace(profile, **result)


def _choice(value, names):
    if value.isdecimal() and len(value) <= 4 and 1 <= int(value) <= len(names):
        return names[int(value) - 1]
    if value in names:
        return value
    raise StoryError("此角色没有这个选项，请先查看列表。")


def configure(profile: Profile, options: dict, section: str, args: list) -> tuple[list[str], bool]:
    """Return display rows and whether a write is needed."""
    active = effective(profile, options)
    if section in SELECTORS:
        key = SELECTORS[section]
        names = list(dict(getattr(profile, key + "s")))
        if not args:
            return [f"当前{section} · {getattr(active, key) or '关闭'}"] + [
                f"{i}. {name}" for i, name in enumerate(names, 1)
            ], False
        if len(args) != 1:
            raise StoryError("请指定一个编号、标识、关闭或默认。")
        if args[0] == "默认":
            options.pop(key, None)
        else:
            options[key] = "" if args[0] == "关闭" else _choice(args[0], names)
            if options[key] and not getattr(effective(profile, options), key):
                raise StoryError("请先启用该风格依赖的素材分类。")
        return [f"本局{section} · {getattr(effective(profile, options), key) or '关闭'}"], True
    if section in MOUNTS:
        key = MOUNTS[section]
        names = mounts(profile, key)
        opt = "disabled_" + key
        if not args or args == ["列表"]:
            enabled = set(mounts(active, key))
            title = f"{section} · {len(enabled)}/{len(names)}"
            if key == "books":
                title += f" · 匹配设置 {active.book_mode_label}"
            return [title] + [
                f"{i}. {'开' if x in enabled else '关'} {x}" for i, x in enumerate(names, 1)
            ], False
        if args == ["默认"]:
            options.pop(opt, None)
        elif args[0] in ("开", "关", "启用", "停用", "挂载", "卸载"):
            value = " ".join(args[1:])
            allowed = set(names)
            if key == "materials":
                allowed.update(m.ref for m in profile.materials)
            if not value:
                targets = allowed
            elif key == "documents" and value in dict(profile.groups):
                targets = set(dict(profile.groups)[value])
            elif value in allowed:
                targets = {value}
            else:
                targets = {_choice(value, names)}
            disabled = set(options.get(opt, [])) & allowed
            if args[0] in ("关", "停用", "卸载"):
                disabled.update(targets)
            else:
                disabled.difference_update(targets)
            options[opt] = sorted(disabled)
            if key == "materials" and "/" in value:
                enabled = any(x.ref == value for x in effective(profile, options).materials)
                return ["本局该条素材已" + ("启用。" if enabled else "停用。")], True
        else:
            raise StoryError("请用 开/关 [编号或标识]，或 默认。")
        return [
            f"本局{section}已启用 {len(mounts(effective(profile, options), key))}/{len(names)}。"
        ], True
    if section == "玩法":
        if not args:
            return [
                f"当前玩法 · {active.mode}",
                "、".join(GAMEPLAY),
                "用 预览/应用 玩法名 [选项]",
            ], False
        action = args[0] if args[0] in ("预览", "应用") else "应用"
        values = args[1:] if args[0] == action else args
        if not values or values[0] not in GAMEPLAY:
            raise StoryError("未知玩法，请先用 /玩法 查看。")
        name, keys = values[0], values[1:]
        if any(key not in SWITCHES for key in keys):
            raise StoryError("可选项为 示例、稳定前缀、自动整理。")
        changes = GAMEPLAY[name]
        labels = keys or list(SWITCHES)
        if action == "预览":
            rows = [name, MODES[name] or "使用角色默认值"]
            for title in labels:
                key = SWITCHES[title]
                value = changes.get(key, getattr(profile, key))
                rows.append(
                    f"{title} {'开' if getattr(active, key) else '关'} → {'开' if value else '关'}"
                )
            if profile.summary_provider and changes.get("auto_compact"):
                rows.append("整理会调用已配置的摘要模型。")
            return rows, False
        for title in labels:
            key = SWITCHES[title]
            if key in changes:
                options[key] = changes[key]
            else:
                options.pop(key, None)
        if name == "默认":
            options.pop("mode", None)
        else:
            options["mode"] = name
        return [f"已应用本局玩法 · {effective(profile, options).mode}"], True
    if section in SWITCHES:
        key = SWITCHES[section]
        if args not in (["开"], ["关"], ["默认"]):
            raise StoryError("可选 开、关、默认。")
        if args == ["默认"]:
            options.pop(key, None)
        else:
            options[key] = args == ["开"]
        return [
            f"本局{section} · {'开' if getattr(effective(profile, options), key) else '关'}"
        ], True
    raise StoryError("请用 /酒馆 查看可用选项。")
