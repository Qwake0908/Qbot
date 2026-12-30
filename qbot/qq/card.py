"""Local, offline QQ cards. One browser per plugin, one fresh context per reply."""

import asyncio
import base64
import os
import re
from functools import lru_cache
from pathlib import Path

from ..browser import Browser
from .illustrations import resolve

WIDTH, MAX_HEIGHT = 1000, 7680
MAX_CHARS, MAX_PAGES = 16000, 4
DEFAULT_THEME = "朱墨笺"
THEMES = ("白瓷蓝", DEFAULT_THEME, "松间手记", "公文版")
_HERE = Path(__file__).parent


@lru_cache(maxsize=1)
def _assets():
    directory = Path(os.environ.get("QBOT_KATEX_DIR", "/opt/qbot/katex"))

    def embed(match):
        data = (directory / "fonts" / match[1]).read_bytes()
        return "src:url(data:font/woff2;base64," + base64.b64encode(data).decode() + ")"

    # Only WOFF2 is needed. No file:// access or font requests from the page.
    css = (directory / "katex.min.css").read_text(encoding="utf-8")
    css = re.sub(r"src:url\(fonts/([\w-]+\.woff2)\)[^}]*", embed, css)
    if "data:font/woff2" not in css or "url(fonts/" in css:
        raise ValueError("Unexpected KaTeX distribution")
    return (
        css + "\n" + (_HERE / "card.css").read_text(encoding="utf-8"),
        (directory / "katex.min.js").read_text(encoding="utf-8"),
        (_HERE / "layout.js").read_text(encoding="utf-8"),
    )


def _document(markdown: str, news: bool, theme: str, pictures: list[str] | None):
    from .markup import render_markdown

    if theme not in THEMES:
        raise ValueError("Unknown card theme")
    body = render_markdown(markdown[:MAX_CHARS], pictures)
    if not body.strip():
        raise ValueError("Empty Markdown document")
    css, katex, layout = _assets()
    label = "新闻简报" if news else "长文阅读"
    html = f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
 content="default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:; base-uri 'none'; form-action 'none'">
<style>{css}</style>
<body class="{theme}">
<header>
  <div class="brand">Qbot</div>
  <span>{theme}</span>
  <aside>{label}</aside>
</header>
<main><article>{body}</article></main>
<footer><i></i><span></span></footer>
</body></html>"""
    return html, katex, layout


class CardRenderer(Browser):
    def __init__(self, web=None):
        super().__init__(_HERE)
        self.web = web

    async def render(
        self, text: str, news: bool = False, theme: str = DEFAULT_THEME,
        *, sources: dict[str, str] | None = None,
    ) -> list[bytes]:
        async with asyncio.timeout(25), self.slots:
            pictures = [] if sources is not None else None
            html, katex, layout = await asyncio.to_thread(_document, text, news, theme, pictures)
            images = await resolve(pictures, sources, self.web) if pictures else []
            async with self.page(WIDTH, 1600, scripts=True) as page:
                await page.set_content(html)
                # Both scripts are local. The model's text is never evaluated as JS.
                if await page.locator(".tex").count():
                    await page.evaluate("() => {\n" + katex + "\n}")
                count = await page.evaluate(
                    layout,
                    {
                        "height": MAX_HEIGHT,
                        "limit": MAX_PAGES,
                        "images": images,
                        "truncated": len(text) > MAX_CHARS,
                    },
                )
                pages = []
                for index in range(count):
                    height = await page.evaluate("i => window.showPage(i)", index)
                    if not 0 < height <= MAX_HEIGHT:
                        raise ValueError("Invalid card height")
                    await page.set_viewport_size({"width": WIDTH, "height": height})
                    pages.append(await page.screenshot(type="png"))
                return pages
