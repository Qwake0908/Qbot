"""Bounded, read-only public HTTP for a single Qbot instance."""

import asyncio
import ipaddress
import json
import logging
import socket
import ssl
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)
_UNICAST_V6 = ipaddress.ip_network("2000::/3")


@dataclass(frozen=True)
class Resource:
    url: str
    content_type: str
    data: bytes


def _public(address: str) -> str:
    ip = ipaddress.ip_address(address)
    if (
        not ip.is_global or ip.is_multicast or ip.is_reserved or "%" in address
        or (ip.version == 6 and (ip not in _UNICAST_V6 or ip.sixtofour or ip.teredo))
    ):
        raise ValueError("Non-public destination")
    return str(ip)


def _url(raw, https_only):
    import httpx

    if not isinstance(raw, str) or len(raw) > 8192 or "\\" in raw or "@" in urlsplit(raw).netloc:
        raise ValueError("Invalid public URL")
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL as exc:
        raise ValueError("Invalid public URL") from exc
    host = url.raw_host.decode("ascii").rstrip(".")
    if (
        url.scheme not in (("https",) if https_only else ("http", "https"))
        or url.port is not None or not host or "%" in host or url.userinfo
        or host.endswith((
            ".localhost", ".local", ".internal", ".arpa", ".onion", ".localdomain", ".lan",
        ))
        or ("." not in host and ":" not in host)
    ):
        raise ValueError("Invalid public destination")
    return url.copy_with(fragment=None)


async def _address(host):
    entries = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    # Reject mixed private/public answers. The transport only sees the pinned IP.
    addresses = [_public(item[4][0]) for item in entries]
    if not addresses:
        raise socket.gaierror("No address")
    return next((ip for ip in addresses if ":" not in ip), addresses[0])


@lru_cache(maxsize=1)
def _tls():
    return ssl.create_default_context()


async def _get(url, address, proxy, limit):
    import httpx

    request = httpx.Request(
        "GET", url.copy_with(host=address),
        headers={"Host": url.netloc, "Accept-Encoding": "identity", "User-Agent": "Qbot/1.0"},
        extensions={"sni_hostname": url.raw_host.decode("ascii")},
    )
    # No credential/cookie jar, environment proxies, implicit redirects or URL logging.
    async with httpx.AsyncHTTPTransport(
        verify=await asyncio.to_thread(_tls), proxy=proxy, trust_env=False,
    ) as transport:
        response = await transport.handle_async_request(request)
        try:
            if response.status_code in (301, 302, 303, 307, 308):
                return url.join(response.headers["location"])
            if response.status_code in (502, 503, 504):
                raise ConnectionError("Upstream gateway unavailable")
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            if (
                int(response.headers.get("content-length", "0")) > limit
                or response.headers.get("content-encoding", "identity").lower() != "identity"
            ):
                raise ValueError("Unsupported or oversized response")
            data = bytearray()
            async for chunk in response.aiter_raw():
                if len(data) + len(chunk) > limit:
                    raise ValueError("Response too large")
                data.extend(chunk)
            return Resource(str(url), response.headers.get("content-type", ""), bytes(data))
        finally:
            await response.aclose()


async def _remote_address(host, proxy):
    import httpx

    # Only on local DNS failure. Send a hostname, never the requested URL.
    query = httpx.URL("https://dns.google/resolve", params={"name": host, "type": "A"})
    reply = await _get(query, "8.8.8.8", proxy, 65536)
    if isinstance(reply, Resource):
        answers = json.loads(reply.data).get("Answer", [])
        addresses = [_public(row["data"]) for row in answers if row.get("type") == 1]
        if addresses:
            return addresses[0]
    raise socket.gaierror("Public DNS unavailable")


class PublicWeb:
    def __init__(self, proxy: str = ""):
        if proxy:
            endpoint = urlsplit(proxy)
            if (
                endpoint.scheme != "socks5" or not endpoint.hostname or not endpoint.port
                or endpoint.username is not None or endpoint.path not in ("", "/")
                or endpoint.query or endpoint.fragment
            ):
                raise ValueError("Expected socks5://IP:port")
            ipaddress.ip_address(endpoint.hostname)
        self.proxy = proxy or None
        self._slots = asyncio.Semaphore(6)

    async def _read(self, url, proxy, limit):
        for _ in range(4):
            host = url.raw_host.decode("ascii")
            try:
                async with asyncio.timeout(2):
                    address = await _address(host)
            except (socket.gaierror, TimeoutError):
                if not proxy:
                    raise
                address = await _remote_address(host, proxy)
            result = await _get(url, address, proxy, limit)
            if isinstance(result, Resource):
                return result
            # Validate each redirect and prevent HTTPS downgrades on either route.
            url = _url(str(result), url.scheme == "https")
        raise ValueError("Too many redirects")

    async def fetch(self, src: str, limit: int, *, https_only=False, proxy_only=False) -> Resource:
        import httpx

        url = _url(src, https_only)
        large = limit > 5 * 1024 * 1024
        async with self._slots:
            if not proxy_only:
                try:
                    deadline = (10 if large else 3) if self.proxy else 6
                    async with asyncio.timeout(deadline):
                        return await self._read(url, None, limit)
                except (OSError, httpx.TransportError) as exc:
                    if not self.proxy:
                        raise
                    logger.debug("Qbot 公网直连失败，尝试备用出口（%s）。", type(exc).__name__)
            if not self.proxy:
                raise ValueError("Fallback disabled")
            async with asyncio.timeout(18 if large else 10):
                return await self._read(url, self.proxy, limit)
