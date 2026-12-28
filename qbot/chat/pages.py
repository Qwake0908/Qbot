"""Extract readable text for a Magpie web_fetch network fallback."""

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

from .web import Resource

_BLOCKS = {
    "article", "section", "br", "hr", "p", "div", "li", "tr", "pre",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote",
}


class _Text(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.skip = None
        self.title = ""
        self.in_title = False
        self.link = ""
        self.parts = []
        # Expanding thousands of short relative links against a long base URL
        # must not multiply a bounded page into an unbounded intermediate string.
        self.link_budget = 1024 * 1024

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("script", "style", "noscript", "template", "svg", "iframe"):
            self.skip = tag
        elif tag == "title":
            self.in_title = True
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "a" and (href := dict(attrs).get("href")) and not href.startswith("#"):
            if self.link_budget > 0 and len(href) <= 8192:
                self.link = urljoin(self.url, href)
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip == tag:
                self.skip = None
        elif tag == "title":
            self.in_title = False
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "a":
            if self.link.startswith(("http://", "https://")):
                self.parts.append(f" ({self.link})")
                self.link_budget -= len(self.link)
            self.link = ""

    def handle_data(self, data):
        if not self.skip:
            if self.in_title:
                self.title = (self.title + data)[:512]
            else:
                self.parts.append(data)


def page_text(page: Resource, offset: int, limit: int) -> str:
    media = page.content_type.partition(";")[0].lower().strip()
    html = media in ("text/html", "application/xhtml+xml")
    if not (
        html or media.startswith("text/") or media.endswith(("+xml", "+json"))
        or media in ("application/json", "application/xml", "application/javascript", "application/x-ndjson")
    ):
        raise ValueError("Not a text page")
    charset = re.search(r"charset\s*=\s*['\"]?([\w-]+)", page.content_type, re.I)
    text = page.data.decode(charset[1] if charset else "utf-8-sig", errors="replace")
    header = f"URL: {page.url}\n"
    if html:
        parser = _Text(page.url)
        parser.feed(text)
        parser.close()
        if parser.title:
            header += "Title: " + " ".join(parser.title.split()) + "\n"
        rows = (" ".join(row.split()) for row in "".join(parser.parts).splitlines())
        text = "\n".join(row for row in rows if row)
    end = offset + min(limit if limit > 0 else 20000, 100000)
    body = text[offset:end] or f"(the page has {len(text)} characters, none from offset {offset})"
    if end < len(text):
        body += f"\n\n[{len(text) - end} more characters: call web_fetch with offset={end} to read on]"
    return f"{header}Via: Qbot proxy\n\n{body}"
