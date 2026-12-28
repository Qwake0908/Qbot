"""Resolve a bounded set of model illustrations outside the offline browser."""

import asyncio
import base64
import io
import ipaddress
import logging
import re
import secrets
import socket

MAX_IMAGES = 4
MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 12_000_000
_DATA = re.compile(r"data:image/[\w.+-]+;base64,[a-z0-9+/=]+", re.I)
logger = logging.getLogger(__name__)


def reference(src: str, sources: dict[str, str]) -> str:
    if len(sources) >= MAX_IMAGES or len(src) > 4 * ((MAX_BYTES + 2) // 3) + 64:
        return "qbot-image:unavailable"
    ref = "qbot-image:" + secrets.token_hex(8)
    sources[ref] = src
    return ref


def compact(text: str, sources: dict[str, str]) -> str:
    """Keep inline binary data out of text limits, history and fallback messages."""
    if _DATA.fullmatch(text.strip()):
        return f"![]({reference(text.strip(), sources)})"
    return _DATA.sub(lambda match: reference(match[0], sources), text)


def _field(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _image_url(part):
    value = _field(part, "image_url") or part
    url = value if isinstance(value, str) else _field(value, "url")
    if isinstance(url, str) and url.startswith(("https://", "data:image/")):
        return url
    data = _field(part, "b64_json")
    if isinstance(data, str) and data:
        return "data:image/png;base64," + data
    return None


def model_text(text: str, completion, sources: dict[str, str]) -> str:
    """Recover image parts omitted by the chat adapter without restoring hidden text."""
    choices = _field(completion, "choices")
    if not isinstance(choices, list) or not choices:
        return compact(text, sources)
    message = _field(choices[0], "message")
    content = _field(message, "content")
    images = _field(message, "images")
    seen = set()
    body = text

    def insert(part):
        url = _image_url(part)
        if not url or url in seen or url in body:
            return ""
        if len(sources) >= MAX_IMAGES:
            return "〔配图已省略〕"
        seen.add(url)
        ref = reference(url, sources)
        return f"\n\n![]({ref})\n\n"

    if isinstance(content, list):
        parts = [p for p in content if _field(p, "type") in ("text", "image_url", "image")]

        def plain(p):
            value = _field(p, "text")
            return value if _field(p, "type") == "text" and isinstance(value, str) else ""

        # Other plugins may have filtered or rewritten the provider's answer.
        original = "".join(map(plain, parts)).strip()
        if any(_field(p, "type") != "text" for p in parts) and (
            original == text.strip() or (not original and text.strip() == str(content))
        ):
            body = original
            text = "".join(
                plain(p) if _field(p, "type") == "text" else insert(p) for p in parts
            ).strip() or "〔图片不可用〕"
    if isinstance(images, list):
        text += "".join(insert(p) for p in images[:MAX_IMAGES])
    return compact(text, sources)


def _public_socket(addr_info):
    # Check the actual connection address, including redirects and numeric hosts.
    family, kind, proto, _, address = addr_info
    ip = ipaddress.ip_address(address[0])
    if (
        not ip.is_global or ip.is_multicast or ip.is_reserved
        or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))
        or address[1] != 443
    ):
        raise OSError("Non-public image destination")
    return socket.socket(family, kind, proto)


async def download(src: str) -> bytes:
    import aiohttp
    from yarl import URL

    url = URL(src)
    connector = aiohttp.TCPConnector(socket_factory=_public_socket)
    async with aiohttp.ClientSession(
        connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
        auto_decompress=False, headers={"Accept-Encoding": "identity"},
        timeout=aiohttp.ClientTimeout(total=6, connect=3),
    ) as client:
        for _ in range(3):
            if (
                url.scheme != "https" or not url.host or url.port != 443
                or url.raw_user is not None or url.raw_password is not None
                or "%" in url.raw_host or len(str(url)) > 8192
            ):
                raise ValueError("Invalid image URL")
            async with client.get(url, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = url.join(URL(response.headers["Location"]))
                    continue
                if response.status != 200 or (response.content_length or 0) > MAX_BYTES:
                    raise ValueError("Image unavailable")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise ValueError("Image too large")
                    data.extend(chunk)
                return bytes(data)
    raise ValueError("Too many redirects")


def open_picture(data: bytes):
    from PIL import Image

    if len(data) > MAX_BYTES:
        raise ValueError("Image too large")
    im = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF"))
    if im.width * im.height > MAX_PIXELS or max(im.size) > 16384:
        im.close()
        raise ValueError("Image dimensions too large")
    return im


def _normalize(data: bytes | str) -> str:
    from PIL import Image, ImageOps

    if isinstance(data, str):
        if len(data) > 4 * ((MAX_BYTES + 2) // 3) + 64 or not _DATA.fullmatch(data):
            raise ValueError("Invalid inline image")
        data = base64.b64decode(data.split(",", 1)[1], validate=True)
    with open_picture(data) as im:
        im.thumbnail((1200, 1600))
        frame = ImageOps.exif_transpose(im).convert("RGBA")
        canvas = Image.new("RGB", frame.size, "white")
        canvas.paste(frame, mask=frame.getchannel("A"))
        out = io.BytesIO()
        canvas.save(out, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


async def resolve(urls: list[str], sources: dict[str, str]) -> list[str | None]:
    async def load(ref):
        try:
            src = sources.get(ref, ref)
            if src.startswith("https://"):
                async with asyncio.timeout(7):
                    src = await download(src)
            elif not src.startswith("data:image/"):
                raise ValueError("Unsupported image reference")
            return await asyncio.to_thread(_normalize, src)
        except Exception as exc:
            logger.warning("Qbot 配图不可用，保留图注（%s）。", type(exc).__name__)
            return None

    return await asyncio.gather(*(load(url) for url in urls[:MAX_IMAGES]))
