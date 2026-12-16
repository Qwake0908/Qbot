"""Parse TeX delimiters before Markdown escapes can change their contents."""

import re
from bisect import bisect_left
from functools import cache

# Match TeX escapes as units, so an escaped dollar or a paired backslash
# cannot end a formula. An opener of the same kind starts a new candidate.
_MARK = re.compile(r"\\.|[$]{1,2}")
_DISPLAY = {"$$": "$$", r"\[": r"\]"}
_PAIRS = {**_DISPLAY, "$": "$", r"\(": r"\)"}


def _formula(src: str, start: int, limit: int) -> tuple[str, int] | None:
    """Return the opener and exclusive end of one unescaped formula."""
    if src[start] == "$" and (
        (start and src[start - 1] == "$") or src.startswith("$$$", start)
    ):
        return None  # Do not reinterpret the second half of a broken display delimiter.
    opening = src[start : start + 2]
    if opening not in _PAIRS:
        if src[start] != "$":
            return None
        opening = "$"
    body = start + len(opening)
    if body >= limit or (opening == "$" and src[body].isspace()):
        return None

    closing = _PAIRS[opening]
    for mark in _MARK.finditer(src, body, limit):
        symbol = mark.group()
        if symbol != closing:
            if symbol == opening or (opening.startswith("$") and symbol.startswith("$")):
                return None
            continue
        end, after = mark.span()
        if opening.startswith("$") and after < limit and src[after] == "$":
            return None
        # A closing dollar may not border inner whitespace or an outside digit.
        # This keeps both "$5 to $10" and "$5-$10" as currency.
        if opening == "$" and (
            src[end - 1].isspace() or (after < limit and src[after].isdigit())
        ):
            return None
        if not src[body:end].strip() or src.find("`", body, end) >= 0:
            return None
        return opening, after
    return None


def _inline(state, silent: bool) -> bool:
    start = state.pos
    match = _formula(state.src, start, state.posMax)
    if not match:
        return False
    opening, end = match
    if not silent:
        kind = "math_block" if opening in _DISPLAY else "math_inline"
        token = state.push(kind, "math", 0)
        token.markup = opening
        token.content = state.src[start + len(opening) : end - len(opening)].strip()
    state.pos = end
    return True


def _block(state, first: int, limit: int, silent: bool) -> bool:
    start = state.bMarks[first] + state.tShift[first]
    if state.is_code_block(first) or state.src[start : start + 2] not in _DISPLAY:
        return False
    match = _formula(state.src, start, state.eMarks[limit - 1])
    if not match:
        return False
    opening, end = match
    last = bisect_left(state.eMarks, end, first, limit)
    if state.src[end : state.eMarks[last]].strip():
        return False  # Mixed prose and display math belong to the inline parser.
    for line in range(first + 1, last + 1):
        if state.sCount[line] < state.blkIndent and not state.isEmpty(line):
            return False
    if not silent:
        # getLines removes list indentation and quote markers from continuation lines.
        lines = state.getLines(first, last + 1, state.blkIndent, False)
        token = state.push("math_block", "math", 0)
        token.markup = opening
        token.content = lines.strip()[2:-2].strip()
        token.map = [first, last + 1]
        state.line = last + 1
    return True


def math_plugin(md) -> None:
    """Register parsing rules only. The card renderer owns the HTML output."""
    md.inline.ruler.before("escape", "math_inline", _inline)
    md.block.ruler.before("fence", "math_block", _block, {"alt": ["paragraph"]})


@cache
def _parser():
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark", {"html": False}).enable("table").use(math_plugin)


def has_math(text: str) -> bool:
    if "$" not in text and r"\(" not in text and r"\[" not in text:
        return False
    try:
        parser = _parser()
    except ImportError:
        return False  # Without the renderer, keep short answers as readable text.
    for token in parser.parse(text):
        if token.type == "math_block" or any(
            child.type in ("math_inline", "math_block") for child in token.children or ()
        ):
            return True
    return False
