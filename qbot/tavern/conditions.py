"""Small, non-executable conditions over explicit story variables."""

import operator
import re
from dataclasses import dataclass
from decimal import Decimal

_NAME = re.compile(r"[^\W\d][\w-]{0,31}")
_RULE = re.compile(r"([^\W\d][\w-]{0,31})\s*(>=|<=|==|!=|=|>|<|\bin\b)\s*(.+)")
_NUMBER = re.compile(r"-?\d{1,18}(?:\.\d{1,8})?")
_ORDER = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}


def valid_variable(name: str, value: str) -> bool:
    return bool(_NAME.fullmatch(name) and 0 < len(value) <= 96 and value.isprintable())


def variables_at(changes, *, before=None, initial=None) -> dict[str, str]:
    """An edit at position N first applies when scanning message N + 1."""
    active = dict(initial or {})
    for when, name, value in changes:
        if before is not None and when >= before:
            continue
        if value:
            active[name] = value
        else:
            active.pop(name, None)
    return active


@dataclass(frozen=True, repr=False)
class Condition:
    name: str
    op: str
    values: tuple[str, ...]

    def allows(self, variables: dict[str, str]) -> bool:
        actual = variables.get(self.name)
        if actual is None:
            return False
        if self.op in _ORDER:
            return bool(_NUMBER.fullmatch(actual)) and _ORDER[self.op](
                Decimal(actual), Decimal(self.values[0])
            )
        return (actual in self.values) != (self.op == "!=")


def parse_condition(text: str) -> Condition:
    match = _RULE.fullmatch(text)
    if match:
        name, op, value = match.groups()
        options = tuple(x.strip() for x in re.split("[,，]", value)) if op == "in" else (value,)
        if (
            len(options) <= 32
            and all(valid_variable(name, x) for x in options)
            and (op not in _ORDER or _NUMBER.fullmatch(value))
            and not re.search(r"[<>=!&|(){}\[\]]", value)
        ):
            return Condition(name, op, options)
    raise ValueError("Invalid condition")
