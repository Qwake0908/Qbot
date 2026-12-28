"""Public routing tests use in-memory HTTP transports and no live DNS."""

import asyncio
import importlib.util
import socket
import unittest
from unittest.mock import AsyncMock, patch

from qbot.chat import web
from qbot.chat.pages import page_text

PROXY = "socks5://127.0.0.1:1080"
URL = "https://example.org/a"
RESULT = web.Resource(URL, "text/plain", b"ok")
ADDRESS = "8.8.8.8"


class PolicyTest(unittest.TestCase):
    def test_proxy_is_an_operator_configured_endpoint(self):
        self.assertFalse(web.PublicWeb().proxy)
        self.assertEqual(web.PublicWeb(PROXY).proxy, PROXY)
        for bad in (
            "https://example.org", "socks5://example.org:1080", "socks5://127.0.0.1",
            "socks5://user@127.0.0.1:1080", PROXY + "?x", PROXY + "/path",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                web.PublicWeb(bad)

    def test_long_link_expansion_is_bounded_without_losing_body_text(self):
        page = web.Resource(
            "https://example.org/" + "a" * 7000 + "/",
            "text/html", b'<a href="1">A</a>' * 200 + b"<p>tail</p>",
        )
        text = page_text(page, 1100000, 100)
        self.assertIn("none from offset", text)
        self.assertIn("tail", page_text(page, 1000000, 100000))

    def test_text_reader_titles_links_escaping_and_pagination(self):
        html = (
            "<title>A &amp; B</title><script>secret</script><style>secret</style>"
            '<h1>标题</h1><p>正文<a href="/ref">来源</a></p>'
        )
        page = web.Resource(URL, "text/html; charset=utf-8", html.encode())
        first = page_text(page, 0, 3)
        self.assertIn("Title: A & B", first)
        self.assertIn("标题\n", first)
        self.assertNotIn("正文", first)
        self.assertIn("offset=3", first)
        more = page_text(page, 3, 500)
        self.assertIn("正文来源 (https://example.org/ref)", more)
        self.assertNotIn("secret", first + more)
        self.assertNotIn("offset=", more)
        self.assertIn("none from offset 99", page_text(RESULT, 99, 1))
        self.assertIn("中文", page_text(
            web.Resource(URL, "text/plain; charset=gbk", "中文".encode("gbk")), 0, 0
        ))
        with self.assertRaises(ValueError):
            page_text(web.Resource(URL, "image/jpeg", b"binary"), 0, 0)


@unittest.skipUnless(importlib.util.find_spec("httpx"), "Requires AstrBot httpx")
class PublicWebTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import httpx

        self.httpx = httpx
        self.web = web.PublicWeb(PROXY)
        self.resolve = web._address
        self.address = self.enterContext(patch.object(web, "_address", return_value=ADDRESS))

    async def test_direct_success_and_disabled_proxy_do_not_retry(self):
        with patch.object(web, "_get", return_value=RESULT) as get:
            self.assertIs(await self.web.fetch(URL, 100), RESULT)
            self.assertIsNone(get.await_args.args[2])
            get.assert_awaited_once()
        with patch.object(web, "_get", side_effect=TimeoutError) as get:
            with self.assertRaises(TimeoutError):
                await web.PublicWeb().fetch(URL, 100)
            get.assert_awaited_once()

    async def test_transport_errors_trigger_a_single_fallback(self):
        self.enterContext(patch.object(web, "_remote_address", return_value=(ADDRESS, 60)))
        for exc in (TimeoutError(), ConnectionResetError(), self.httpx.ConnectError("reset")):
            with patch.object(web, "_get", side_effect=[exc, RESULT]) as get:
                self.assertIs(await self.web.fetch(URL, 123), RESULT)
                self.assertEqual([a.args[2] for a in get.await_args_list], [None, PROXY])
        with patch.object(web, "_get", side_effect=TimeoutError) as get:
            with self.assertRaises(TimeoutError):
                await self.web.fetch(URL, 123)
            self.assertEqual(get.await_count, 2)
        with patch.object(web, "_get", side_effect=asyncio.CancelledError) as get:
            with self.assertRaises(asyncio.CancelledError):
                await self.web.fetch(URL, 123)
            get.assert_awaited_once()

    async def test_proxy_dns_after_failed_resolution_rechecks_ip(self):
        self.address.side_effect = socket.gaierror()
        public = web.Resource(URL, "application/json", b'{"Answer":[{"type":1,"data":"8.8.8.8"}]}')
        private = web.Resource(URL, "application/json", b'{"Answer":[{"type":1,"data":"10.1.2.3"}]}')
        with patch.object(web, "_get", side_effect=[public, RESULT]) as get:
            await self.web.fetch(URL + "?secret=hidden", 500)
            dns, resource = get.await_args_list
            self.assertEqual(dns.args[0].params["name"], "example.org")
            self.assertNotIn("secret", str(dns.args[0]))
            self.assertEqual(dns.args[2], PROXY)
            self.assertEqual(resource.args[1:3], (ADDRESS, PROXY))
        with patch.object(web, "_get", return_value=private) as get:
            with self.assertRaises(ValueError):
                await self.web.fetch(URL, 100)
            get.assert_awaited_once()

    async def test_redirects_checked_on_both_routes(self):
        self.enterContext(patch.object(web, "_remote_address", return_value=(ADDRESS, 60)))
        for only in (False, True):
            for redirect in (
                "http://example.org/path", "https://internal.local/x", "https://example.org:22/",
                "https://user@site.test/", "ftp://example.org/", "https://[fe80::1%25eth0]/",
            ):
                with patch.object(web, "_get", return_value=self.httpx.URL(redirect)) as get:
                    with self.subTest(redirect=redirect), self.assertRaises(ValueError):
                        await self.web.fetch(URL, 50, proxy_only=only)
                    get.assert_awaited_once()
            with patch.object(web, "_get", return_value=self.httpx.URL(URL)) as get:
                with self.assertRaises(ValueError):
                    await self.web.fetch(URL, 50, proxy_only=only)
                self.assertEqual(get.await_count, 4)

    async def test_private_mixed_and_rebound_names_never_dialed(self):
        loop = asyncio.get_running_loop()
        with (
            patch.object(web, "_address", new=self.resolve),
            patch.object(loop, "getaddrinfo", new_callable=AsyncMock) as dns,
            patch.object(web, "_get") as get,
            patch.object(web, "_remote_address") as remote,
        ):
            def address(ip):
                return (socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 0))

            dns.return_value = [address(ADDRESS), address("10.0.0.1")]
            for proxy_only in (False, True):
                with self.assertRaises(ValueError):
                    await self.web.fetch(URL, 100, proxy_only=proxy_only)
            get.assert_not_awaited()
            dns.side_effect = [[address(ADDRESS)], [address("127.0.0.1")]]
            get.return_value = self.httpx.URL("https://example.org/redirect")
            with self.assertRaises(ValueError):
                await self.web.fetch(URL, 100)
            get.assert_awaited_once()
            remote.assert_not_awaited()

    async def test_pinned_tls_authority_headers_and_size_limits(self):
        calls = []

        async def send(transport, request):
            calls.append(request)
            return self.httpx.Response(200, stream=self.httpx.ByteStream(b"data"))

        with patch.object(self.httpx.AsyncHTTPTransport, "handle_async_request", send):
            self.assertEqual((await self.web.fetch(URL, 4)).data, b"data")
            req, = calls
            self.assertEqual(req.url.host, ADDRESS)
            self.assertEqual(req.extensions["sni_hostname"], "example.org")
            self.assertEqual(req.headers["host"], "example.org")
            self.assertNotIn("authorization", req.headers)
            self.assertNotIn("cookie", req.headers)
            with self.assertRaises(ValueError):
                await self.web.fetch(URL, 3)
            self.assertEqual(len(calls), 2)

    async def test_gateway_failure_retries_but_access_denials_are_final(self):
        self.enterContext(patch.object(web, "_remote_address", return_value=(ADDRESS, 60)))
        for code in (401, 403, 404, 429, 502, 503, 504):
            with (
                patch.object(self.httpx, "AsyncHTTPTransport") as constructor,
                self.subTest(code=code),
            ):
                send = constructor.return_value.__aenter__.return_value.handle_async_request
                send.side_effect = [
                    self.httpx.Response(code),
                    self.httpx.Response(200, stream=self.httpx.ByteStream(b"ok")),
                ]
                if code >= 500:
                    self.assertEqual((await self.web.fetch(URL, 4)).data, b"ok")
                    self.assertEqual(send.await_count, 2)
                    self.assertEqual(constructor.call_args.kwargs["proxy"], PROXY)
                else:
                    with self.assertRaises(ValueError):
                        await self.web.fetch(URL, 4)
                    send.assert_awaited_once()

    async def test_unreachable_public_answer_is_replaced_for_the_whole_gallery(self):
        remote = "1.1.1.1"
        calls = []
        dns = web.Resource(
            URL, "application/json",
            b'{"Answer":[{"type":1,"data":"1.1.1.1","TTL":600}]}',
        )
        in_flight = 0
        all_ready = asyncio.Event()

        async def send(url, address, proxy, limit):
            nonlocal in_flight
            calls.append((url.host, address, proxy))
            if not proxy:
                in_flight += 1
                if in_flight == 3:
                    all_ready.set()
                raise ConnectionResetError
            if url.host == "dns.google":
                await asyncio.wait_for(all_ready.wait(), 1)
                return dns
            return RESULT

        with patch.object(web, "_get", send):
            start = web.time.monotonic()
            await asyncio.gather(*(self.web.fetch(URL + str(i), 300) for i in range(3)))
            self.assertEqual(calls.count(("example.org", ADDRESS, None)), 3)
            self.assertEqual(calls.count(("dns.google", "8.8.8.8", PROXY)), 1)
            self.assertEqual(calls.count(("example.org", remote, PROXY)), 3)
            self.assertLessEqual(self.web._resolved["example.org"][0], web.time.monotonic() + 60)
            self.web._resolved["example.org"] = (start - 1, remote)
            await self.web.fetch(URL, 300, proxy_only=True)
            self.assertEqual(calls.count(("dns.google", "8.8.8.8", PROXY)), 2)

    async def test_dns_network_failure_uses_validated_address_but_never_a_private_answer(self):
        with (
            patch.object(web, "_remote_address", side_effect=TimeoutError),
            patch.object(web, "_get", return_value=RESULT) as get,
        ):
            self.assertIs(await self.web.fetch(URL, 200, proxy_only=True), RESULT)
            self.assertEqual(get.await_args.args[1:3], (ADDRESS, PROXY))
            self.address.side_effect = socket.gaierror()
            with self.assertRaises(TimeoutError):
                await self.web.fetch(URL, 200, proxy_only=True)
            get.assert_awaited_once()
        self.address.side_effect = None
        private = web.Resource(URL, "application/json", b'{"Answer":[{"type":1,"data":"127.0.0.1"}]}')
        with patch.object(web, "_get", return_value=private) as get:
            with self.assertRaises(ValueError):
                await self.web.fetch(URL, 200, proxy_only=True)
            get.assert_awaited_once()

    async def test_literal_bypasses_dns_and_ipv6_only_sites_have_a_fallback(self):
        with (
            patch.object(web, "_remote_address") as lookup,
            patch.object(web, "_get", return_value=RESULT) as get,
        ):
            await self.web.fetch("https://1.1.1.1/", 400, proxy_only=True)
            lookup.assert_not_awaited()
            self.assertEqual(get.await_args.args[1], "1.1.1.1")
        v6 = "2606:4700:4700::1111"
        none = web.Resource(URL, "application/json", b'{"Status":0}')
        ipv6 = web.Resource(
            URL, "application/json",
            b'{"Answer":[{"type":28,"data":"2606:4700:4700::1111","TTL":30}]}',
        )
        with patch.object(web, "_get", side_effect=[none, ipv6, RESULT]) as get:
            self.assertIs(await self.web.fetch(URL, 400, proxy_only=True), RESULT)
            self.assertEqual(get.await_args.args[1], v6)
            self.assertEqual(get.await_args_list[1].args[0].params["type"], "AAAA")
