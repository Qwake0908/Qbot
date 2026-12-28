"""Pick verified original images from AnySearch's resource.image MCP results."""

import asyncio
import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..qq.illustrations import MAX_IMAGES, download, open_picture

logger = logging.getLogger(__name__)
ORIGINALS = "qbot_verified_pictures"


def _write_file(data_bytes: bytes, suffix: str) -> str:
    from astrbot.api.star import StarTools

    # The native tool accepts local attachments under AstrBot's temporary data directory.
    data = StarTools.get_data_dir("astrbot_plugin_qbot").parents[1]
    temp = data / "temp"
    temp.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=temp, prefix="qbot-", suffix=suffix, delete=False
    ) as f:
        try:
            f.write(data_bytes)
            f.flush()
        except BaseException:
            Path(f.name).unlink(missing_ok=True)
            raise
        return f.name


async def temporary_file(event, data: bytes, suffix: str = ".png") -> str:
    write = asyncio.create_task(asyncio.to_thread(_write_file, data, suffix))
    try:
        path = await asyncio.shield(write)
    except asyncio.CancelledError:
        Path(await write).unlink(missing_ok=True)
        raise
    event.track_temporary_local_file(path)
    return path


@dataclass(frozen=True)
class Picture:
    info: dict
    suffix: str
    data: bytes


def _candidates(text):
    # In discover mode URL can be the image itself. In asset mode it is
    # usually a credit page, followed by the actual image and its license.
    seen = set()
    for section in re.split(r"(?m)^###\s+\d+\.\s+", text[:65536])[1:]:
        title, _, body = section.partition("\n")
        link = re.search(r"(?m)^-\s+\*\*URL\*\*:\s+(https://\S+)", body)
        image = re.search(r"(?m)^-\s+(https://\S+)([^\n]*)", body)
        if not image and not link:
            continue
        url = (image or link)[1]
        if len(url) > 8192 or url in seen:
            continue
        seen.add(url)
        # Pexels stock links point at the full camera file. Use its uncropped
        # CDN rendition for mobile delivery, keeping the original credit page.
        if url.startswith("https://images.pexels.com/photos/") and "?" not in url:
            url += "?auto=compress&cs=tinysrgb&w=1600"
        info = {"url": url, "title": title.strip()[:150]}
        if link and link[1] != url and len(link[1]) <= 8192:
            info["source"] = link[1]
        if image and (credit := image[2].split(" Dimensions:")[0].strip()):
            info["credit"] = credit[:240]
        yield info
        if len(seen) >= 10:
            break


def _check(data, info):
    with open_picture(data) as image:
        width, height = image.size
        if min(width, height) < 64 or max(width, height) < 300:
            return None
        suffix = "." + image.format.lower()
        # Decode rather than trusting the extension or search engine's dimensions.
        image.draft("RGB", (320, 320))
        image.load()
    return Picture(dict(info, width=width, height=height), suffix, data)


async def find_pictures(text: str, count: int = MAX_IMAGES, *, web=None) -> list[Picture]:
    slots = asyncio.Semaphore(4)

    async def validate(info):
        try:
            async with slots:
                data = await download(info["url"], web)
                return await asyncio.to_thread(_check, data, info)
        except Exception as exc:
            logger.debug("Qbot 搜图跳过不可用候选（%s）。", type(exc).__name__)
            return None

    tasks = [asyncio.create_task(validate(item)) for item in _candidates(text)]
    if not tasks:
        return []
    selected, seen = [], set()
    try:
        # Take the first healthy results in search order, retaining partial hits.
        pending = set(tasks)
        deadline = asyncio.get_running_loop().time() + (15 if web and web.proxy else 8)
        while pending:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            _, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            ready = {t.result().data for t in tasks if t.done() and t.result()}
            if len(ready) >= count:
                break
        for task in tasks:
            if task.done() and (item := task.result()) and item.data not in seen:
                selected.append(item)
                seen.add(item.data)
                if len(selected) >= count:
                    break
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return selected
