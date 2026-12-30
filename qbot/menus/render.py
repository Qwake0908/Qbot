"""Render a self-contained, script-free guide to one bounded PNG."""

import asyncio
from functools import lru_cache
from html import escape
from pathlib import Path

from ..browser import Browser
from . import Group, Menu

WIDTH = 432
MAX_HEIGHT = 1100
_SCALE = 2.5


@lru_cache(maxsize=1)
def _styles():
    return Path(__file__).with_name("menu.css").read_text(encoding="utf-8")


def _group(group: Group, grouped: bool, states: bool) -> str:
    lines = []
    for index, item in enumerate(group.rows):
        heading = ""
        if grouped and index == 0:
            heading = f'<th rowspan="{len(group.rows)}">{escape(group.title)}</th>'
        args = f" <em>{escape(item.args)}</em>" if item.args else ""
        key = f"<b>{escape(item.key)}</b>{args}"
        if not item.description and not states:
            lines.append(f'<tr>{heading}<td colspan="2">{key}</td></tr>')
            continue
        state = f'<td class="state">{escape(item.state)}</td>' if states else ""
        lines.append(
            f'<tr>{heading}<td class="key">{key}</td>'
            f"<td>{escape(item.description)}</td>{state}</tr>"
        )
    return "<tbody>" + "".join(lines) + "</tbody>"


def document(menu: Menu) -> str:
    grouped = any(group.title for group in menu.groups)
    states = any(row.state for group in menu.groups for row in group.rows)
    table = "".join(_group(group, grouped, states) for group in menu.groups if group.rows)
    style = "grouped" if grouped else ""
    if not grouped and all(
        not row.key.startswith("/") and len(row.key) <= 8 for group in menu.groups for row in group.rows
    ):
        style = "fields"
    tip = f"<footer>{escape(menu.tip)}</footer>" if menu.tip else ""
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
 content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<style>{_styles()}</style><body>
<header><h1>{escape(menu.title)}</h1><span>{escape(menu.subtitle)}</span></header>
<table class="{style}">{table}</table>{tip}
</body></html>"""


async def render(browser: Browser, menu: Menu) -> bytes:
    html = await asyncio.to_thread(document, menu)
    async with browser.slots, browser.page(WIDTH, 100, scale=_SCALE) as page:
        await page.set_content(html, wait_until="load")
        width, height = await page.evaluate(
            "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
        )
        if width != WIDTH or not 0 < height <= MAX_HEIGHT:
            raise ValueError("Menu exceeds image bounds")
        return await page.screenshot(type="png", full_page=True)
