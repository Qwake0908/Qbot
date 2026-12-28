"""Synthetic MCP responses and per-request tool selection, without live services."""

import asyncio
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from qbot.chat import pictures
from qbot.roles.persona import Persona, ZHIHU


def result(url, page=None):
    return (
        f"### 1. 海边\n- **URL**: {page or url}\n"
        f"- {url} Author: Example License: CC0 Dimensions: 9000x6000\n"
    )


def png(size=(480, 320), color="blue"):
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", size, color).save(stream, "PNG")
    return stream.getvalue()


class SearchTest(unittest.TestCase):
    def test_direct_and_hub_role_rules_are_equivalent(self):
        direct, hub = "mcp__zhihu__hot_list", ZHIHU + "hot_list"
        for spelling in (direct, hub):
            for name in (direct, hub):
                self.assertTrue(Persona("demo", False, enable=(spelling,)).allows_tool(name))
                self.assertFalse(Persona("demo", False, disable=(spelling,)).allows_tool(name))
                self.assertFalse(Persona("demo", False, enable=(name,), disable=(spelling,)).allows_tool(name))

    def test_extract_only_result_links_and_keep_credits(self):
        page = "https://example.org/detail"
        url = "https://images.pexels.com/photos/123/demo.jpg"
        content = "https://other.test/private\n" + result(url, page) * 2
        items = list(pictures._candidates(content))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], page)
        self.assertEqual(items[0]["credit"], "Author: Example License: CC0")
        self.assertTrue(items[0]["url"].endswith("w=1600"))
        self.assertEqual(list(pictures._candidates(result("file:///private"))), [])
        self.assertEqual(list(pictures._candidates(result("http://example.org/pic"))), [])


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Requires Pillow")
class VerifyTest(unittest.IsolatedAsyncioTestCase):
    async def test_filter_repeated_tiny_broken_and_nonimage_results(self):
        payloads = [png(), png(), png((16, 16)), b"<html>no</html>", png()[:80], png(color="red")]
        text = "".join(result(f"https://example.org/{i}") for i in range(len(payloads)))

        async def get(url, web):
            return payloads[int(url[-1])]

        with patch.object(pictures, "download", get):
            matches = await pictures.find_pictures(text, 2)
        self.assertEqual({p.data for p in matches}, {payloads[0], payloads[-1]})
        for p in matches:
            self.assertEqual(p.info["width"], 480)
            self.assertEqual(p.suffix, ".png")

    async def test_cancel_outstanding_downloads_when_enough_results_arrive(self):
        finished = asyncio.Event()

        async def get(url, web):
            if url.endswith("slow"):
                try:
                    await asyncio.Event().wait()
                finally:
                    finished.set()
            return png()

        text = result("https://example.org/slow") + result("https://example.org/ok")
        with patch.object(pictures, "download", get):
            matches = await asyncio.wait_for(pictures.find_pictures(text, 1), 2)
        self.assertTrue(finished.is_set())
        self.assertEqual(matches[0].info["url"], "https://example.org/ok")


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class MagpieToolsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.mag = importlib.import_module(f"{root.name}.qbot.chat.magpie")
        self.pics = importlib.import_module(f"{root.name}.qbot.chat.pictures")
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.event import AstrMessageEvent
        from astrbot.api.star import Context

        self.extra = {}
        self.paths = []
        self.event = Mock(spec=AstrMessageEvent)
        self.event.get_extra.side_effect = self.extra.get
        self.event.set_extra.side_effect = self.extra.__setitem__
        self.event.track_temporary_local_file.side_effect = self.paths.append
        self.ctx = AgentContextWrapper(context=AstrAgentContext(Mock(spec=Context), self.event))

    def tool(self, name):
        tool = self.mag.FunctionTool(
            name=name, description="native",
            parameters={"type": "object", "properties": {"images": {"type": "boolean"}}},
        )
        tool.call = AsyncMock(return_value="native response")
        tool.check_permission = AsyncMock(return_value=None)
        return tool

    def request(self, tools):
        req = SimpleNamespace(func_tool=self.mag.ToolSet(tools=tools))
        self.mag.adapt_magpie(req)
        return req.func_tool

    async def test_run_code_grants_are_checked_before_each_call(self):
        m = self.mag
        code = self.tool(m.CODE)
        probes = [self.tool(n) for n in sorted(m.HUB)]
        tools = self.request([code, *probes, self.tool("mcp__magpie_hub__unexpected")])
        self.assertIsNone(tools.get_tool("mcp__magpie_hub__unexpected"))
        registry = self.ctx.context.context.get_llm_tool_manager.return_value
        registry.get_full_tool_set.return_value = m.ToolSet(tools=[code, *probes])
        repeated = self.request(list(tools))
        run = repeated.get_tool(m.CODE)
        self.assertEqual(await run.call(self.ctx, code="return 42"), "native response")
        for tool in probes:
            tool.check_permission.return_value = "denied"
            self.assertIn("error:", await run.call(self.ctx, code="return 42"))
            tool.check_permission.return_value = None
            tool.active = False
            self.assertIn("error:", await run.call(self.ctx, code="return 42"))
            self.assertIsNone(self.request([code, *probes]).get_tool(m.CODE))
            tool.active = True
        registry.get_full_tool_set.return_value = m.ToolSet(
            tools=[code, *probes, self.tool("mcp__magpie_hub__unexpected")]
        )
        self.assertIn("error:", await run.call(self.ctx, code="return 42"))
        code.call.assert_awaited_once()
        self.assertIsNone(self.request([code]))

    async def test_generation_preserves_pending_id_but_omits_temporary_links(self):
        from mcp.types import CallToolResult, ImageContent, TextContent

        m = self.mag
        generate, result_tool = self.tool(m.GENERATE), self.tool(m.RESULT)
        tools = self.request([generate, result_tool])
        pending = CallToolResult(content=[TextContent(type="text", text="pending example")])
        generate.call.return_value = pending
        self.assertIs(await tools.get_tool(m.GENERATE).call(self.ctx, prompt="test"), pending)
        binary = ImageContent(type="image", data="YQ==", mimeType="image/png")
        reply = CallToolResult(
            content=[TextContent(type="text", text="https://example.org/temporary"), binary],
            structuredContent={"url": "https://example.org/temporary"},
        )
        result_tool.call.return_value = reply
        output = await tools.get_tool(m.RESULT).call(self.ctx, id="example")
        self.assertEqual(output.content, [binary])
        self.assertIsNone(output.structuredContent)
        self.assertEqual(len(reply.content), 2)
        generate.call.assert_awaited_once()
        result_tool.call.assert_awaited_once_with(self.ctx, id="example")

    async def test_web_scope_and_search_errors_preserve_native_authorization(self):
        m = self.mag
        web, image = self.tool(m.SEARCH), self.tool(m.IMAGES)
        scoped = self.request([web, image])
        self.assertIn("images", web.parameters["properties"])
        self.assertNotIn("images", scoped.get_tool(m.SEARCH).parameters["properties"])
        await scoped.get_tool(m.SEARCH).call(self.ctx, query="demo", images=True)
        web.call.assert_awaited_once_with(self.ctx, query="demo")
        tool = scoped.get_tool(m.IMAGES)
        for params in ({"mode": "other"}, {"count": False}, {"count": 5}):
            self.assertIn("error:", await tool.call(self.ctx, query="demo", **params))
        image.call.assert_not_awaited()
        image.call.return_value = "error: denied"
        self.assertEqual(await tool.call(self.ctx, query="demo"), "error: denied")
        error = SimpleNamespace(isError=True)
        image.call.return_value = error
        self.assertIs(await tool.call(self.ctx, query="demo"), error)

    async def test_parallel_searches_retain_both_originals(self):
        from mcp.types import CallToolResult, TextContent

        m = self.mag
        urls = ["https://example.org/a.png", "https://example.org/b.png"]
        native = self.tool(m.IMAGES)
        native.call.side_effect = [
            CallToolResult(content=[TextContent(type="text", text=result(url))]) for url in urls
        ]
        tool = self.request([native]).get_tool(native.name)
        with patch.object(self.pics, "download", return_value=png()):
            await asyncio.gather(tool.call(self.ctx, query="a"), tool.call(self.ctx, query="b"))
        self.assertEqual(set(self.extra[m.ORIGINALS]), set(urls))
        self.assertEqual(set(self.extra[m.ORIGINALS].values()), set(self.paths))

    async def test_native_execute_images_use_decoded_file_only_in_same_event(self):
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
        from mcp.types import CallToolResult, TextContent

        m = self.mag
        native = self.tool(m.IMAGES)
        url = "https://example.org/sea.png"
        native.call.return_value = CallToolResult(content=[TextContent(type="text", text=result(url))])
        tool = self.request([native]).get_tool(native.name)
        data = png()
        with patch.object(self.pics, "download", return_value=data):
            output, = [r async for r in FunctionToolExecutor.execute(
                tool, self.ctx, query="海边", count=1, mode="asset",
            )]
        native.call.assert_awaited_once_with(
            self.ctx, query="海边", domain="resource", sub_domain="resource.image",
            sub_domain_params={"type": "asset"}, max_results=5,
        )
        text = output.content[0].text
        self.assertEqual(json.loads(text)["images"][0]["url"], url)
        path, = self.paths
        self.assertNotIn(path, text)
        self.assertEqual(Path(path).read_bytes(), data)
        args = {"messages": [{"type": "image", "url": url}]}
        m.use_originals(SimpleNamespace(get_extra={}.get), args)
        self.assertIn("url", args["messages"][0])
        m.use_originals(self.event, args)
        self.assertEqual(args["messages"], [{"type": "image", "path": path}])
        with patch.object(self.pics, "download", side_effect=OSError):
            self.assertIn("未核验", await tool.call(self.ctx, query="海边"))

    async def test_page_fallback_preserves_permissions_and_native_outcomes(self):
        from mcp.types import CallToolResult, TextContent

        m = self.mag
        fetch = self.tool(m.FETCH)
        req = SimpleNamespace(func_tool=m.ToolSet(tools=[fetch]))
        self.assertIs(self.request([fetch]).get_tool(m.FETCH), fetch)
        web = SimpleNamespace(proxy="enabled", fetch=AsyncMock())
        m.adapt_magpie(req, web)
        tool = req.func_tool.get_tool(m.FETCH)
        url = "https://example.org/page"

        def result(detail, error=True):
            msg = TextContent(type="text", text=f"couldn't fetch {url}: {detail}")
            return CallToolResult(content=[msg], isError=error)

        for answer in (
            "error: denied", result("connection reset by peer", False),
            result("the site answered 404 Not Found: timeout"),
            result("the site answered 403 Forbidden"), result("the site answered 429"),
            result("it is at a private address"), result("it is image/png, not a page of text"),
        ):
            fetch.call.return_value = answer
            self.assertIs(await tool.call(self.ctx, url=url), answer)
        fetch.call.return_value = result("it took longer than 30s")
        fetch.check_permission.return_value = "denied"
        self.assertEqual(await tool.call(self.ctx, url=url), "denied")
        web.fetch.assert_not_awaited()
        fetch.check_permission.return_value = None
        web.fetch.return_value = SimpleNamespace(
            url=url, content_type="text/html", data=b"<h1>title</h1><p>example</p>"
        )
        for detail in (
            'Get "https://example.org/page": read tcp: read: connection reset by peer',
            "it took longer than 30s", "the site answered 503 Service Unavailable",
            "dial tcp: lookup example.org: no such host",
        ):
            fetch.call.return_value = result(detail)
            part = await tool.call(self.ctx, url=url, offset=6, max_chars=2)
            self.assertIn("Via: Qbot proxy\n\nex", part)
            self.assertIn("offset=8", part)
            web.fetch.assert_awaited_once_with(url, 5 * 1024 * 1024, proxy_only=True)
            web.fetch.reset_mock()
        web.fetch.side_effect = TimeoutError()
        self.assertIs(await tool.call(self.ctx, url=url), fetch.call.return_value)

    async def test_image_search_uses_requested_route_only(self):
        from mcp.types import CallToolResult, TextContent

        m = self.mag
        search = self.tool(m.IMAGES)
        url = "https://example.org/picture"
        search.call.return_value = CallToolResult(
            content=[TextContent(type="text", text=result(url))]
        )
        web = SimpleNamespace(proxy="enabled", fetch=AsyncMock())
        web.fetch.return_value = SimpleNamespace(data=png())
        req = SimpleNamespace(func_tool=m.ToolSet(tools=[search]))
        m.adapt_magpie(req, web)
        tool = req.func_tool.get_tool(m.IMAGES)
        self.assertIsNot(tool, search)
        response = json.loads(await tool.call(self.ctx, query="test"))
        self.assertEqual(response["images"][0]["url"], url)
        web.fetch.assert_awaited_once_with(url, 5 * 1024 * 1024, https_only=True)
        self.assertIn(url, self.extra[self.pics.ORIGINALS])
