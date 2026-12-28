"""QQ reply length and Markdown conventions. No platform or model dependencies."""

import re

from .mathtext import has_math

TEXT_LIMIT = 200
GUIDE = """<qbot_qq_reply>
普通回答先说结论，尽量在 100 字以内，纯文字最多 200 字。省去寒暄、重复提问和无关的延伸建议。
多条新闻、用户明确要求的详解或确需展开的内容可以写完整，系统会将长文排成图片。不要分多条消息规避长度限制。
长文直接输出 Markdown，首行用「# 具体标题」，可用「> 一句话摘要」，各节用「## 小标题」，下接简短段落或列表。新闻每条一节，保留时间、关键事实和可核实的来源，用「[来源名](原始链接)」。没有可靠来源时不要编造。不要给全文套代码围栏。
用户要图片时，用 send_message_to_user 在当前会话发送，每张图一个 image，可在 messages 中一次放多张和简短说明。已发送的图片无需重复展示。
文章配图可在对应段落下单独写 ![简短图注](HTTPS图片直链)。只用实际获得的图片，不编造地址。
数学公式用 LaTeX，行内写 $...$，独立公式用 $$...$$，不要用代码块包裹公式。
</qbot_qq_reply>"""

_NEWS = re.compile(r"新闻|简报|早报|晚报|周报|资讯|快讯|热点|news\b", re.I)
_ITEM = re.compile(r"(?m)^\s*(?:#{2,4}\s+|[-*+]\s+|\d+[.、)]\s*)")


def is_news(text: str, question: str) -> bool:
    return bool(_NEWS.search(text[:80]) or _NEWS.search(question[:300]))


def needs_card(text: str, question: str = "", *, prefix: str = "") -> bool:
    if not text.strip():
        return len(text) + len(prefix) > TEXT_LIMIT
    if len(text) + len(prefix) > TEXT_LIMIT or has_math(text):
        return True
    if "![" in text:
        from .markup import render_markdown

        pictures = []
        render_markdown(text, pictures)
        if pictures:
            return True
    # A brief single news answer can still be plain text.
    return is_news(text, question) and (
        len(_ITEM.findall(text)) >= 2 or (text.startswith("# ") and "\n" in text)
    )


def preview(text: str, *, prefix: str = "") -> str:
    """A bounded, explicit fallback if local rendering fails."""
    if "![" in text:
        text = re.sub(r"!\[([^\]\n]*)\]\([^\n]*?\)", r"〔配图未加载〕\1", text)
    if len(text) + len(prefix) <= TEXT_LIMIT:
        return text
    body = re.sub(r"\s+", " ", text[:300]).strip().lstrip("#> ")
    end = max(body.rfind(c, 0, 100) for c in "。！？")
    snippet = body[: end + 1] if end >= 25 else body[:96].rstrip() + "…"
    message = f"长图生成失败，以下是节选。\n{snippet}"
    return message[: max(0, TEXT_LIMIT - len(prefix))]
