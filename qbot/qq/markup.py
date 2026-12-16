"""Turn untrusted model output into inert markup for the local QQ template."""

from html import escape
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from .mathtext import math_plugin


def _formula(tokens, index, *_):
    token = tokens[index]
    mode = "display" if token.type == "math_block" else "inline"
    return f'<span class="tex {mode}">{escape(token.content)}</span>'


def _link(tokens, index, options, env):
    try:
        domain = urlsplit(tokens[index].attrGet("href") or "").hostname
    except ValueError:
        domain = None
    env["link_domain"] = domain
    return '<span class="link">'


def _end_link(tokens, index, options, env):
    domain = env.pop("link_domain", None)
    suffix = f'<small> ({escape(domain)})</small>' if domain else ""
    return "</span>" + suffix


def _code(tokens, index, *_):
    token = tokens[index]
    language = (token.info.strip().split() or [""])[0][:24].lower()
    text = token.content.rstrip("\n").expandtabs(4)
    body = escape(text)
    if language in {
        "python", "py", "javascript", "js", "typescript", "ts", "java", "go",
        "c", "cpp", "rust", "bash", "sh", "sql", "json", "css", "html", "yaml",
    }:
        try:
            lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
        except ClassNotFound:
            pass
        else:
            body = highlight(text, lexer, HtmlFormatter(nowrap=True)).rstrip("\n")
    label = f'<div class="language">{escape(language)}</div>' if language else ""
    return f'<pre>{label}<code>{body}</code></pre>\n'


def render_markdown(text: str) -> str:
    md = MarkdownIt("commonmark", {"html": False, "breaks": True})
    md.enable("table").use(math_plugin)
    md.renderer.rules.update(
        math_inline=_formula,
        math_block=_formula,
        link_open=_link,
        link_close=_end_link,
        image=lambda tokens, i, *_: escape(tokens[i].content or "〔图片〕"),
        fence=_code,
        code_block=_code,
    )
    return md.render(text)
