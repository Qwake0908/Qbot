"""Single-request Codex Responses relay. The worker never receives the gateway key."""

import asyncio
import hmac
import json
import re
from contextlib import suppress
from http import HTTPStatus

_MAX_HEADERS = 16 * 1024
_MAX_BODY = 8 * 1024 * 1024
_MAX_RESPONSE = 32 * 1024 * 1024
_REQUEST_TIMEOUT = 15
_RESPONSE_TIMEOUT = 600
_IDLE_TIMEOUT = 120
_PATHS = (b"/v1/responses", b"/v1/responses/compact")


class _Rejected(Exception):
    def __init__(self, status):
        self.status = status


async def _headers(reader):
    block = await reader.readuntil(b"\r\n\r\n")
    if len(block) > _MAX_HEADERS:
        raise ValueError
    first, *lines = block[:-4].split(b"\r\n")
    headers = {}
    for line in lines:
        field = re.fullmatch(rb"([a-zA-Z0-9_-]+):([\t -~]*)", line)
        if not field or field[1].lower() in headers:
            raise ValueError
        headers[field[1].lower()] = field[2].strip()
    return first, headers


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _invalid_number(value):
    raise ValueError


async def _request(reader, token, model):
    line, headers = await _headers(reader)
    method, path, version = line.split(b" ")
    if method != b"POST" or path not in _PATHS or version != b"HTTP/1.1":
        raise _Rejected(403)
    if not token or not hmac.compare_digest(
        headers.get(b"authorization", b""), b"Bearer " + token.encode("ascii")
    ):
        raise _Rejected(401)
    if headers.keys() & {
        b"transfer-encoding",
        b"content-encoding",
        b"upgrade",
        b"expect",
        b"trailer",
    }:
        raise ValueError
    if not re.fullmatch(
        rb'application/json(?:\s*;\s*charset=(?:utf-8|"utf-8"))?',
        headers.get(b"content-type", b"application/json").lower(),
    ):
        raise _Rejected(415)
    length = headers.get(b"content-length", b"")
    if not re.fullmatch(rb"[1-9][0-9]{0,9}", length):
        raise ValueError
    if int(length) > _MAX_BODY:
        raise _Rejected(413)
    body = await reader.readexactly(int(length))
    data = json.loads(
        body.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid_number
    )
    if (
        not isinstance(data, dict)
        or not model
        or data.get("model") != model
        or any(k != "model" and k.casefold() == "model" for k in data)
    ):
        raise _Rejected(403)
    accept = b"text/event-stream" if data.get("stream") is True else b"application/json"
    return path, body, accept


async def _stream(reader, writer, length, chunked):
    # De-frame HTTP chunks and stream data to the worker until connection close.
    remaining = _MAX_RESPONSE
    while True:
        if chunked:
            line = await asyncio.wait_for(reader.readuntil(b"\r\n"), _IDLE_TIMEOUT)
            if not re.fullmatch(rb"[A-Fa-f0-9]{1,16}\r\n", line):
                raise ValueError
            length = int(line, 16)
            if length == 0:
                return
        if length is not None and length > remaining:
            raise ValueError
        while length is None or length > 0:
            count = 65536 if length is None else min(65536, length)
            data = await asyncio.wait_for(reader.read(count), _IDLE_TIMEOUT)
            if not data or len(data) > remaining:
                return
            writer.write(data)
            await writer.drain()
            remaining -= len(data)
            if length is not None:
                length -= len(data)
        if not chunked:
            return
        if await asyncio.wait_for(reader.readexactly(2), _IDLE_TIMEOUT) != b"\r\n":
            raise ValueError


async def relay(reader, writer, *, token: str, key: str, model: str, port: int) -> None:
    """Accept one authenticated request, then close both ends without logging content."""
    upstream = None
    error = 400
    try:
        async with asyncio.timeout(_REQUEST_TIMEOUT):
            path, body, accept = await _request(reader, token, model)
        error = 502
        if (
            type(port) is not int
            or not 0 < port < 65536
            or not re.fullmatch(r"[!-~]+", key)
        ):
            raise ValueError
        async with asyncio.timeout(_RESPONSE_TIMEOUT):
            source, upstream = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), 5
            )
            upstream.write(
                b"POST "
                + path
                + b" HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{port}\r\nAuthorization: Bearer {key}\r\n".encode()
                + b"Content-Type: application/json\r\nAccept: "
                + accept
                + f"\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            )
            upstream.write(body)
            await upstream.drain()
            line, headers = await asyncio.wait_for(_headers(source), _IDLE_TIMEOUT)
            status = re.fullmatch(rb"HTTP/1\.[01] ([0-9]{3})(?: [ -~]*)?", line)
            if not status or int(status[1]) != 200:
                code = int(status[1]) if status else 502
                raise _Rejected(code if 400 <= code <= 599 else 502)
            mime = headers.get(b"content-type", accept).split(b";")[0].strip().lower()
            if mime not in (b"application/json", b"text/event-stream"):
                raise ValueError
            framing = headers.get(b"transfer-encoding", b"").lower()
            size = headers.get(b"content-length")
            if framing not in (b"", b"chunked") or b"content-encoding" in headers:
                raise ValueError
            if size is not None and (
                framing or not size.isdigit() or int(size) > _MAX_RESPONSE
            ):
                raise ValueError
            # Never forward redirects, cookies, gateway diagnostics or arbitrary headers.
            writer.write(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: "
                + mime
                + b"\r\n"
            )
            if size is not None:
                writer.write(b"Content-Length: " + size + b"\r\n")
            writer.write(b"\r\n")
            error = None
            await writer.drain()
            await _stream(source, writer, int(size) if size else None, bool(framing))
    except asyncio.CancelledError:
        error = None
        raise
    except _Rejected as exc:
        error = exc.status
    except TimeoutError:
        if error:
            error = 408 if error == 400 else 504
    except (OSError, ValueError, EOFError, asyncio.LimitOverrunError, RecursionError):
        pass
    finally:
        if upstream:
            # No more requests can follow. Discard any unsent bytes on failure.
            upstream.transport.abort()
        if error:
            with suppress(OSError):
                reason = HTTPStatus(error).phrase if error in HTTPStatus else "Error"
                writer.write(
                    f"HTTP/1.1 {error} {reason}\r\n".encode()
                    + b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 2)
        except OSError:
            writer.transport.abort()
