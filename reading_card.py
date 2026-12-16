"""Fixed, offline Markdown layout for mobile QQ. No HTML or external resources."""

import re
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from PIL import Image, ImageDraw, ImageFont

WIDTH, MAX_HEIGHT, MARGIN = 1000, 7680, 62
MAX_CHARS, MAX_PAGES = 16000, 4
PAPER, INK, MUTED = "#FFFEFA", "#172B35", "#536872"
TEAL, MINT, RULE = "#006F66", "#E7F4EF", "#D2E2DE"


@dataclass
class Block:
    kind: str
    spans: list[tuple[str, str]]
    marker: str = ""


def _inline(children):
    bold = link = False
    domain = ""
    for node in children:
        kind = node.type
        if kind in ("strong_open", "strong_close"):
            bold = node.nesting == 1
        elif kind == "link_open":
            link = True
            href = node.attrGet("href") or ""
            try:
                domain = urlsplit(href).hostname or ""
            except ValueError:
                domain = ""
        elif kind == "link_close":
            if domain:
                yield f" ({domain})", "source"
            link = False
        elif kind == "image":
            yield node.content or "〔图片〕", "source"
        elif kind in ("softbreak", "hardbreak"):
            yield "\n", ""
        elif kind == "code_inline":
            yield node.content, "code"
        elif node.content:
            yield node.content, "link" if link else "bold" if bold else ""


def _blocks(text):
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    heading = marker = ""
    quote = number = 0
    lists = []
    row = None
    for token in parser.parse(text):
        kind = token.type
        if kind == "heading_open":
            heading = token.tag
        elif kind == "heading_close":
            heading = ""
        elif kind in ("blockquote_open", "blockquote_close"):
            quote += token.nesting
        elif kind == "ordered_list_open":
            lists.append(token.attrGet("start") or 1)
        elif kind == "bullet_list_open":
            lists.append(None)
        elif kind in ("ordered_list_close", "bullet_list_close"):
            lists.pop()
        elif kind == "list_item_open":
            marker = "•" if lists[-1] is None else f"{lists[-1]}."
            if lists[-1] is not None:
                lists[-1] += 1
        elif kind == "list_item_close":
            marker = ""
        elif kind in ("fence", "code_block"):
            yield Block("code", [(token.content.rstrip("\n").expandtabs(4), "code")])
        elif kind == "tr_open":
            row = []
        elif kind == "tr_close":
            yield Block("table", row)
            row = None
        elif kind == "inline":
            spans = list(_inline(token.children or []))
            if row is not None:
                if row:
                    row.append(("  /  ", "link"))
                row.extend(spans)
                continue
            style = {"h1": "title", "h2": "section"}.get(
                heading, "subhead" if heading else "body"
            )
            if quote:
                style = "quote"
            elif style == "section":
                number += 1
                # Keep supplied numbering, otherwise add a compact section index.
                if not re.match(r"\d+[.、)]", token.content):
                    marker = f"{number:02d}"
            elif (
                style == "body"
                and not marker
                and (
                    token.content.startswith(("来源", "资料来源", "参考来源"))
                    or (
                        spans
                        and all(
                            s in ("link", "source") or not t.strip() for t, s in spans
                        )
                    )
                )
            ):
                style = "source"
            yield Block(style, spans, marker)
            marker = ""


# Font size, baseline spacing, space above, weight.
_STYLES = {
    "title": (64, 91, 35, "serif"),
    "section": (49, 72, 51, "bold"),
    "subhead": (45, 68, 33, "bold"),
    "body": (42, 67, 21, "normal"),
    "quote": (41, 64, 29, "normal"),
    "code": (36, 54, 28, "normal"),
    "source": (33, 51, 13, "normal"),
    "table": (38, 58, 12, "normal"),
}


def _font(weight, size):
    family = "Serif" if weight == "serif" else "Sans"
    face = "Regular" if weight == "normal" else "Bold"
    return ImageFont.truetype(
        f"Noto{family}CJK-{face}.ttc",
        size,
        index=2,
        layout_engine=ImageFont.Layout.BASIC,
    )


class _Layout:
    def __init__(self, news):
        self.news = news
        self.fonts = {}
        self.pages = []
        self._new_page()

    def font(self, weight, size):
        if (weight, size) not in self.fonts:
            self.fonts[weight, size] = _font(weight, size)
        return self.fonts[weight, size]

    def _new_page(self):
        self.paper = Image.new("RGB", (WIDTH, MAX_HEIGHT), PAPER)
        d = self.draw = ImageDraw.Draw(self.paper)
        x = MARGIN
        d.rounded_rectangle((x, 44, x + 62, 106), radius=18, fill=TEAL)
        d.ellipse((x + 13, 56, x + 47, 90), outline=PAPER, width=7)
        d.line((x + 36, 80, x + 50, 94), fill=PAPER, width=7)
        d.text((x + 81, 72), "Qbot", font=self.font("bold", 45), fill=INK, anchor="lm")
        label = "新闻简报" if self.news else "长文阅读"
        d.text(
            (WIDTH - x, 73), label, font=self.font("bold", 32), fill=TEAL, anchor="rm"
        )
        d.line((x, 141, WIDTH - x, 141), fill=RULE, width=3)
        d.line((x, 141, x + 75, 141), fill=TEAL, width=5)
        self.y = 155

    def _finish(self, *, more=False, clipped=False):
        y = self.y + 36
        self.draw.line((MARGIN, y, WIDTH - MARGIN, y), fill=RULE, width=2)
        if clipped:
            footer = "内容过长，仅展示部分。可指定章节继续查看。"
        elif more or self.pages:
            footer = f"第 {len(self.pages) + 1} 页" + (
                "   /   续下页" if more else "   /   完"
            )
        else:
            footer = ""
        if footer:
            self.draw.text(
                (MARGIN, y + 42),
                footer,
                font=self.font("normal", 30),
                fill=MUTED,
                anchor="lm",
            )
        self.draw.rounded_rectangle(
            (WIDTH - MARGIN - 57, y + 34, WIDTH - MARGIN, y + 43), radius=4, fill=TEAL
        )
        output = BytesIO()
        self.paper.crop((0, 0, WIDTH, y + 85)).save(output, "PNG")
        self.pages.append(output.getvalue())

    def _lines(self, block, max_width):
        size, _, _, weight = _STYLES[block.kind]
        line = []
        used = 0
        for text, style in block.spans:
            bold = style == "bold" and weight == "normal"
            font = self.font("bold" if bold else weight, size)
            color = (
                TEAL
                if style in ("bold", "link", "code")
                else MUTED
                if style == "source" or block.kind == "source"
                else INK
            )
            # Keep short words together and reserve room for closing punctuation.
            for word in re.findall(r"[a-zA-Z0-9_]{1,10}|\n|.", text):
                if word == "\n":
                    yield line
                    line = []
                    used = 0
                    continue
                width = font.getlength(word)
                limit = (
                    max_width
                    if word in "，。、！？：；）】》”’.,!?;:)"
                    else max_width - size
                )
                if line and used + width > limit:
                    yield line
                    line = []
                    used = 0
                if not line and word.isspace() and block.kind != "code":
                    continue
                if line and line[-1][1:] == (font, color):
                    line[-1] = (line[-1][0] + word, font, color)
                else:
                    line.append((word, font, color))
                used += width
        if line:
            yield line

    def render(self, text):
        for block in _blocks(text[:MAX_CHARS]):
            _, height, gap, _ = _STYLES[block.kind]
            marker_font = self.font("bold", 35)
            indent = 0
            if block.marker:
                indent = max(53, int(marker_font.getlength(block.marker)) + 26)
            shaded = block.kind in ("quote", "code")
            pad = 32 if shaded else 0
            x = MARGIN + indent + pad
            for i, line in enumerate(self._lines(block, WIDTH - MARGIN - pad - x)):
                reserve = (
                    110
                    if not i and block.kind in ("section", "subhead", "title")
                    else 0
                )
                before = gap if not i else 0
                if self.y + before + height + reserve > MAX_HEIGHT - 140:
                    if len(self.pages) + 1 == MAX_PAGES:
                        self._finish(clipped=True)
                        return self.pages
                    self._finish(more=True)
                    self._new_page()
                    before = 29
                self.y += before
                d = self.draw
                mid = self.y + height // 2
                if shaded:
                    box = (MARGIN, self.y - 9, WIDTH - MARGIN, self.y + height + 9)
                    d.rectangle(box, fill=MINT if block.kind == "quote" else "#EFF2F3")
                    d.rectangle((MARGIN, box[1], MARGIN + 6, box[3]), fill=TEAL)
                if not i and block.marker:
                    d.text(
                        (MARGIN, mid),
                        block.marker,
                        font=marker_font,
                        fill=TEAL,
                        anchor="lm",
                    )
                offset = x
                for run, font, color in line:
                    d.text((offset, mid), run, font=font, fill=color, anchor="lm")
                    offset += font.getlength(run)
                self.y += height
            if shaded:
                self.y += 10
        if self.y == 155:
            raise ValueError("Empty Markdown document")
        self._finish(clipped=len(text) > MAX_CHARS)
        return self.pages


def render_pages(markdown: str, news: bool = False) -> list[bytes]:
    return _Layout(news).render(markdown)
