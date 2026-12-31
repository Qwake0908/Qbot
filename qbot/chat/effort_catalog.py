"""Read reasoning options from the configured Magpie gateway, per credential."""

import asyncio
import hashlib
import json
import logging
import ssl
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Magpie accepts these tokens after a colon. The catalog chooses the subset.
SUFFIXES = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_REFRESH = 300
_MISS_REFRESH = 15
_RETRY = 30
_MAX_AGE = 3600
_MAX_BYTES = 2 * 1024 * 1024


def _parse(payload: object) -> dict[str, tuple[str, ...]]:
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invalid Magpie model list")
    models = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        levels = row.get("reasoning_levels")
        if not isinstance(levels, list):
            levels = row.get("supported_reasoning_levels")
        allowed = set()
        if row.get("reasoning") is not False and isinstance(levels, list):
            for item in levels:
                value = item.get("effort") if isinstance(item, dict) else item
                if isinstance(value, str):
                    allowed.add(value.strip().lower())
        models[row["id"]] = tuple(level for level in SUFFIXES if level in allowed)
    return models


async def _download(
    url: str, headers: dict[str, str], proxy: str | None
) -> dict[str, tuple[str, ...]]:
    import httpx

    # Never follow redirects or send the gateway key through an ambient proxy.
    tls = await asyncio.to_thread(ssl.create_default_context)
    async with httpx.AsyncClient(
        proxy=proxy, verify=tls, trust_env=False, follow_redirects=False,
    ) as client:
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code in (401, 403):
                raise PermissionError("Magpie access denied")
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _MAX_BYTES:
                    raise ValueError("Magpie model list too large")
                body.extend(chunk)
    return _parse(json.loads(body))


@dataclass
class _Snapshot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    models: dict[str, tuple[str, ...]] | None = None
    updated: float = 0
    retry_at: float = 0

    def due(self, name: str, now: float) -> bool:
        if now < self.retry_at:
            return False
        if self.models is None:
            return True
        # A newly imported model need not wait for the ordinary refresh.
        ttl = _REFRESH if name in self.models else _MISS_REFRESH
        return now - self.updated >= ttl


class EffortCatalog:
    def __init__(self) -> None:
        self._sources: dict[bytes, _Snapshot] = {}

    async def levels(self, provider, name: str) -> tuple[str, ...] | None:
        """Return None for unavailable metadata and () for no adjustable effort."""
        config = provider.provider_config
        if config.get("provider_source_id") != "magpie":
            return ()
        if ":" in name and name.rsplit(":", 1)[1].lower() in SUFFIXES:
            return ()
        base = config.get("api_base")
        if not isinstance(base, str):
            return None
        try:
            parts = urlsplit(base)
        except ValueError:
            return None
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            return None
        url = base.rstrip("/") + "/models"
        proxy = config.get("proxy") or None
        headers = dict(getattr(provider, "request_headers", None) or {})
        key = provider.get_current_key()
        if key and not any(h.lower() == "authorization" for h in headers):
            headers["Authorization"] = "Bearer " + key

        # A rotated or more restricted key must not inherit another key's list.
        identity = repr((url, proxy, sorted(headers.items()))).encode()
        scope = hashlib.sha256(identity).digest()
        if scope not in self._sources:
            if len(self._sources) >= 8:
                self._sources.pop(next(iter(self._sources)))
            self._sources[scope] = _Snapshot()
        entry = self._sources[scope]
        async with entry.lock:
            if entry.due(name, monotonic()):
                try:
                    async with asyncio.timeout(3):
                        models = await _download(url, headers, proxy)
                except Exception as exc:
                    if isinstance(exc, PermissionError):
                        entry.models = None
                    entry.retry_at = monotonic() + _RETRY
                    logger.warning("Qbot 读取 Magpie 思考档位失败（%s）。", type(exc).__name__)
                else:
                    entry.models = models
                    entry.updated = monotonic()
                    entry.retry_at = 0
            if entry.models is None or monotonic() - entry.updated >= _MAX_AGE:
                return None
            return entry.models.get(name, ())
