"""Session preferences for the models offered by Magpie's image tool."""

import re
from dataclasses import dataclass

from astrbot.api import FunctionTool
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Star

from ..context.sessions import session_key

# Only display names and shortcuts. The tool's enum controls availability.
_NAMES = {
    "codex/gpt-image-2": ("GPT Image 2", "GPT", "GPT Image"),
    "grok/grok-imagine-image-quality": (
        "Grok Imagine", "Grok", "Grok Imagine Quality", "Grok Imagine 2.0",
    ),
    "grok/grok-imagine-image-2.0": ("Grok Imagine 2.0", "Grok", "Grok Imagine"),
    "minimax-cn/MiniMax-H3-Image": ("MiniMax H3 Image", "H3", "H3 Image", "MiniMax"),
}


def image_label(model: str) -> str:
    return _NAMES.get(model, (model,))[0]


def preference_key(event: AstrMessageEvent) -> str | None:
    return session_key(event, "image_model")


@dataclass(frozen=True)
class ImageModels:
    choices: tuple[str, ...]
    default: str | None

    @classmethod
    def from_tool(cls, tool: FunctionTool | None) -> "ImageModels":
        if not tool or not tool.active:
            return cls((), None)
        props = (tool.parameters or {}).get("properties")
        prop = props.get("model") if isinstance(props, dict) else None
        choices = prop.get("enum") if isinstance(prop, dict) else None
        if not isinstance(choices, list):
            return cls((), None)
        ids = tuple(dict.fromkeys(
            name for name in choices
            if isinstance(name, str) and re.fullmatch(r"[\w.@+-]+/[\w./@:+~-]+", name)
        ))
        default = prop.get("default")
        if default not in ids:
            # Magpie 0.1.7867 describes the default instead of setting schema.default.
            match = re.search(r"\bnow ([^()\s]+)\)", str(prop.get("description", "")))
            default = match[1] if match and match[1] in ids else None
        return cls(ids, default)

    def select(self, value: str) -> str | None:
        if re.fullmatch(r"[1-9][0-9]{0,4}", value):
            index = int(value) - 1
            return self.choices[index] if index < len(self.choices) else None
        if value in self.choices:
            return value
        name = value.casefold()
        for model in self.choices:
            if name == image_label(model).casefold():
                return model
        matches = [
            model for model in self.choices
            if any(name == alias.casefold() for alias in (model, *_NAMES.get(model, ())))
        ]
        return matches[0] if len(matches) == 1 else None

    async def saved(self, star: Star, event: AstrMessageEvent) -> str | None:
        if not self.choices:
            return None
        key = preference_key(event)
        if not key:
            return None
        value = await star.get_kv_data(key, None)
        return value if isinstance(value, str) else None

    def summary(self, saved: str | None) -> str:
        if saved in self.choices:
            return image_label(saved)
        current = image_label(self.default) if self.default else "Magpie"
        note = "原选择不可用，跟随默认" if saved else "跟随默认"
        return f"{current}（{note}）"

    def menu(self, saved: str | None, editable: bool) -> str:
        current = saved if saved in self.choices else self.default
        lines = ["生图模型 " + self.summary(saved)]
        for number, model in enumerate(self.choices, 1):
            mark = " ✓" if model == current else ""
            lines.append(f"{number}. {image_label(model)}{mark}")
        if editable:
            lines.append("/生图模型 序号、名称或默认")
        return "\n".join(lines)
