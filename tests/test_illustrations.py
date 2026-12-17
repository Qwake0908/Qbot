"""Synthetic model responses, network boundaries and image normalization."""

import base64
import importlib.util
import io
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from qbot.qq import illustrations as art
from qbot.qq.policy import needs_card, preview


class IllustrationTest(unittest.TestCase):
    def test_provider_parts_in_order_and_no_unfiltered_text(self):
        url = "https://example.org/asset.png?private=one"
        message = {
            "content": [
                {"type": "text", "text": "甲"},
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "text", "text": "乙"},
            ],
            "images": [{"image_url": {"url": url}}, {"b64_json": "YQ=="}],
        }
        raw = SimpleNamespace(choices=[SimpleNamespace(message=message)])
        sources = {}
        text = art.model_text("甲乙", raw, sources)
        self.assertEqual(list(sources.values()), [url, "data:image/png;base64,YQ=="])
        self.assertEqual(text.count("![]("), 2)
        self.assertNotIn("private", text)
        self.assertNotIn("YQ==", text)
        self.assertLess(text.index("甲"), text.index("![]"))
        self.assertLess(text.index("![]"), text.index("乙"))
        self.assertNotIn("qbot-image", preview(text))
        del message["images"]
        self.assertEqual(art.model_text("过滤后", raw, {}), "过滤后")

    def test_image_only_response_and_standalone_data(self):
        src = "data:image/png;base64,YQ=="
        content = [{"type": "image_url", "image_url": {"url": src}}]
        raw = {"choices": [{"message": {"content": content}}]}
        for text, completion in ((src, None), (str(content), raw)):
            sources = {}
            output = art.model_text(text, completion, sources)
            self.assertEqual(list(sources.values()), [src])
            self.assertEqual(output, f"![]({next(iter(sources))})")

    def test_short_images_and_code(self):
        if not importlib.util.find_spec("markdown_it"):
            self.skipTest("Requires Markdown")
        text = "![介绍](https://example.org/static/asset.png)"
        self.assertTrue(needs_card(text))
        self.assertFalse(needs_card("示例 " + chr(96) + text + chr(96)))
        self.assertFalse(needs_card("~~~markdown\n" + text + "\n~~~"))
        self.assertFalse(needs_card("[普通链接](https://example.org/photo.jpg)"))

    def test_network_guard_checks_resolved_ip_and_port(self):
        for host in ("::", "::1", "127.0.0.1", "10.0.0.1", "169.254.169.254",
                     "100.64.0.1", "fd00::1", "224.0.0.1", "::ffff:127.0.0.1"):
            with self.subTest(host=host), self.assertRaises(OSError):
                art._public_socket((socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, 443)))
        with self.assertRaises(OSError):
            art._public_socket((socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 22)))

    def test_compact_before_text_limit(self):
        sources = {}
        text = art.compact("前![图](data:image/png;base64," + "YQ" * 20000 + ")后", sources)
        self.assertLess(len(text), 100)
        self.assertIn(next(iter(sources)), text)
        self.assertTrue(text.endswith("后"))


@unittest.skipUnless(
    all(importlib.util.find_spec(m) for m in ("aiohttp", "PIL", "markdown_it")),
    "Requires AstrBot image dependencies",
)
class AssetTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_invalid_and_unavailable(self):
        for url in ("file:///tmp/private", "http://example.org/a", "https://user@site.test",
                    "https://example.org:8000/path"):
            with self.assertRaises(ValueError):
                await art._download(url)
        urls = ["file:///tmp/a", "qbot-image:other", "data:image/png;base64,YQ=="]
        with patch.object(art, "_download", new_callable=AsyncMock) as get:
            self.assertEqual(await art.resolve(urls, {}), [None] * 3)
            get.assert_not_awaited()

    async def test_normalize_and_limit(self):
        from PIL import Image

        stream = io.BytesIO()
        Image.new("RGBA", (1800, 600), (0, 255, 0, 0)).save(stream, "PNG")
        data = stream.getvalue()
        with patch.object(art, "_download", return_value=data) as get:
            images = await art.resolve(["https://example.org/asset"] * 6, {})
            self.assertEqual(get.await_count, art.MAX_IMAGES)
        with Image.open(io.BytesIO(base64.b64decode(images[0].split(",")[1]))) as im:
            self.assertEqual(im.size, (1200, 400))
            self.assertEqual(im.getpixel((0, 0)), (255, 255, 255))
        with patch.object(art, "MAX_BYTES", 8), self.assertRaises(ValueError):
            art._normalize(data)
        with patch.object(art, "MAX_PIXELS", 100), self.assertRaises(ValueError):
            art._normalize(data)

    async def test_redirect_is_validated_before_second_request(self):
        from unittest.mock import MagicMock

        response = SimpleNamespace(status=302, headers={"Location": "http://localhost/"})
        with patch("aiohttp.ClientSession.get", new_callable=MagicMock) as get:
            get.return_value.__aenter__.return_value = response
            with self.assertRaises(ValueError):
                await art._download("https://example.org/image")
            get.assert_called_once()
