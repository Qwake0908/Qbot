"""Run the worker relay against a loopback mock. No model or credentials required."""

import asyncio
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from scripts import codex_gateway as gateway


def request(body=b'{"model":"demo"}', path=b"/v1/responses", extra=b""):
    return (
        b"POST " + path + b" HTTP/1.1\r\nHost: worker\r\n"
        b"Authorization: Bearer job-token\r\nContent-Type: application/json\r\n"
        + extra
        + b"Content-Length: "
        + str(len(body)).encode()
        + b"\r\n\r\n"
        + body
    )


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.reply = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        self.tail = b""
        self.resume = asyncio.Event()
        mock = await self.enterAsyncContext(
            await asyncio.start_server(self.upstream, "127.0.0.1", 0)
        )
        self.port = mock.sockets[0].getsockname()[1]
        self.path = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "model.sock"
        )
        handler = partial(
            gateway.relay,
            token="job-token",
            key="gateway-key",
            model="demo",
            port=self.port,
        )
        await self.enterAsyncContext(
            await asyncio.start_unix_server(handler, self.path)
        )

    async def upstream(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            size = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            self.calls.append((head, await reader.readexactly(size)))
            writer.write(self.reply)
            await writer.drain()
            if self.tail:
                await asyncio.wait_for(self.resume.wait(), 3)
                writer.write(self.tail)
                await writer.drain()
        finally:
            writer.close()

    async def exchange(self, data, *, first=None):
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(self.path)
            try:
                writer.write(data)
                writer.write_eof()
                if first:
                    part = await reader.readuntil(first)
                    self.resume.set()
                    return part + await reader.read()
                return await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

    async def test_compact_only_forwards_one_request_with_dedicated_auth(self):
        body = b'{"model":"demo","input":"text"}'
        data = request(
            body, b"/v1/responses/compact", b"Cookie: private\r\nX-Route: other\r\n"
        )
        result = await self.exchange(data + request())
        self.assertTrue(result.endswith(b"\r\n\r\n{}"))
        self.assertIn(b"Connection: close", result)
        self.assertEqual(len(self.calls), 1)
        head, received = self.calls[0]
        self.assertEqual(received, body)
        self.assertTrue(head.startswith(b"POST /v1/responses/compact HTTP/1.1\r\n"))
        self.assertIn(f"Host: 127.0.0.1:{self.port}\r\n".encode(), head)
        self.assertIn(b"Authorization: Bearer gateway-key\r\n", head)
        self.assertIn(b"Connection: close", head)
        for secret in (b"job-token", b"Cookie", b"X-Route", b"worker"):
            self.assertNotIn(secret, head)

    async def test_chunked_sse_flushes_first_event_and_strips_private_headers(self):
        self.reply = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n"
            b"Set-Cookie: gateway-key\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"9\r\ndata: 1\n\n\r\n"
        )
        self.tail = b"9\r\ndata: 2\n\n\r\n0\r\n\r\n"
        result = await self.exchange(
            request(b'{"model":"demo","stream":true}'), first=b"data: 1\n\n"
        )
        self.assertIn(b"Content-Type: text/event-stream", result)
        self.assertNotIn(b"gateway-key", result)
        self.assertNotIn(b"Transfer-Encoding", result)
        self.assertTrue(result.endswith(b"\r\n\r\ndata: 1\n\ndata: 2\n\n"))
        self.assertIn(b"Accept: text/event-stream", self.calls[0][0])

    async def test_rejects_bad_requests_without_connecting(self):
        valid = request()
        invalid = [
            valid.replace(b"POST", b"GET"),
            request(path=b"/v1/models"),
            request(path=b"/v1/responses?model=other"),
            valid.replace(b"job-token", b"bad-token"),
            request(extra=b"authorization: Bearer other\r\n"),
            request(extra=b"Content-Length: 16\r\n"),
            request(extra=b"Transfer-Encoding: chunked\r\n"),
            request(extra=b"X-Header: a\nInjected: b\r\n"),
            request(extra=b"X-Header: a\r\n folded\r\n"),
            request(extra=b"Content-Encoding: gzip\r\n"),
            request(extra=b"X-Header: " + b"a" * 17000 + b"\r\n"),
            valid.replace(b"Length: 16", b"Length: 8388609"),
            valid[:-1],
            request(b"[]"),
            request(b'{"model":2}'),
            request(b'{"model":"other"}'),
            request(b'{"model":"other","model":"demo"}'),
            request(b'{"model":"demo","MODEL":"other"}'),
            request(b'{"model":"demo","x":NaN}'),
        ]
        for n, data in enumerate(invalid):
            with self.subTest(case=n):
                result = await self.exchange(data)
                self.assertTrue(result.startswith(b"HTTP/1.1 4"))
                self.assertTrue(result.endswith(b"\r\n\r\n"))
        self.assertFalse(self.calls)

    async def test_no_redirect_retry_or_error_body(self):
        for status in (b"302", b"429", b"500"):
            self.reply = (
                b"HTTP/1.1 " + status + b" private\r\nLocation: /other\r\n\r\nprivate"
            )
            result = await self.exchange(request())
            self.assertNotIn(b"private", result)
            self.assertNotIn(b"Location:", result)
            self.assertNotIn(b"200 OK", result)
        self.assertEqual(len(self.calls), 3)

    async def test_response_limit(self):
        with patch.object(gateway, "_MAX_RESPONSE", 1):
            result = await self.exchange(request())
        self.assertTrue(result.startswith(b"HTTP/1.1 502"))

    async def test_reader_timeout(self):
        with patch.object(gateway, "_REQUEST_TIMEOUT", 0.05):
            reader, writer = await asyncio.open_unix_connection(self.path)
            try:
                writer.write(b"POST /v1/responses HTTP/1.1\r\n")
                result = await asyncio.wait_for(reader.read(), 2)
                self.assertTrue(result.startswith(b"HTTP/1.1 408"))
                self.assertFalse(self.calls)
            finally:
                writer.close()
                await writer.wait_closed()

    async def test_unframed_stream_ends_with_upstream(self):
        self.reply = (
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: OK\n\n"
        )
        result = await self.exchange(request())
        self.assertTrue(result.endswith(b"\r\n\r\ndata: OK\n\n"))
