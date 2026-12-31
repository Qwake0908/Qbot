"""Magpie discovery uses synthetic credentials, a fake clock and no live network."""

import asyncio
import importlib.util
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from qbot.chat import effort_catalog as catalog

MODEL = "example/new-model"
SECRET = "test-key"


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {"provider_source_id": "magpie", "api_base": "https://unit.invalid/v1"}
        self.provider = SimpleNamespace(
            provider_config=self.config, get_current_key=Mock(return_value=SECRET),
            request_headers={"User-Agent": "fixture"},
        )
        self.clock = self.enterContext(patch.object(catalog, "monotonic", return_value=0))
        self.cache = catalog.EffortCatalog()

    def test_accepts_both_formats_and_only_gateway_suffixes(self):
        rows = [
            {"id": "plain", "reasoning_levels": ["MAX", "low", "high", "low", None]},
            {"id": "objects", "supported_reasoning_levels": [
                {"effort": "none"}, {"effort": "minimal"}, {"effort": "medium"},
                {"effort": "xhigh"}, {"effort": "high:other"}, {}, 9,
            ]},
            {"id": "off", "reasoning": False, "reasoning_levels": ["max"]},
            {"id": "missing", "reasoning": True},
            {"id": "bad", "reasoning_levels": "high"},
            {"id": "unknown", "reasoning_levels": ["default", "other", "high\n:low"]},
            None, {}, {"id": 1},
        ]
        self.assertEqual(catalog._parse({"data": rows}), {
            "plain": ("low", "high", "max"),
            "objects": ("none", "minimal", "medium", "xhigh"),
            "off": (), "missing": (), "bad": (), "unknown": (),
        })
        for bad in ([], {"data": "wrong"}, {"error": "unavailable"}):
            with self.assertRaises(ValueError):
                catalog._parse(bad)

    async def test_filters_other_sources_and_explicit_suffixes_before_any_lookup(self):
        with patch.object(catalog, "_download") as get:
            self.config["provider_source_id"] = "other"
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ())
            self.config["provider_source_id"] = "magpie"
            self.assertEqual(await self.cache.levels(self.provider, MODEL + ":high"), ())
            for bad in (
                "", None, 99, "file:///test", "https://[broken",
                "https://abc@example.org/v1", "https://host/?key=x",
            ):
                self.config["api_base"] = bad
                self.assertIsNone(await self.cache.levels(self.provider, MODEL))
            get.assert_not_awaited()
            self.provider.get_current_key.assert_not_called()

    async def test_concurrent_sessions_share_one_fetch_per_gateway_and_key(self):
        async def fetch(*args):
            await asyncio.sleep(0)
            return {MODEL: ("high",), "example/other:7b": ("low",)}

        with patch.object(catalog, "_download", side_effect=fetch) as get:
            options = await asyncio.gather(*(
                self.cache.levels(self.provider, name)
                for name in [MODEL, "example/other:7b"] * 10
            ))
            self.assertEqual(options, [("high",), ("low",)] * 10)
            get.assert_awaited_once()
            self.provider.get_current_key.return_value = "different"
            await self.cache.levels(self.provider, MODEL)
            self.config["api_base"] = "https://two.invalid/v1"
            await self.cache.levels(self.provider, MODEL)
            self.provider.request_headers["X-Tenant"] = "demo"
            await self.cache.levels(self.provider, MODEL)
            self.assertEqual(get.await_count, 4)
            self.assertNotIn(SECRET, repr(self.cache._sources))

    async def test_new_model_refresh_and_authoritative_removal(self):
        with patch.object(catalog, "_download", side_effect=[
            {MODEL: ("low", "high")}, {"new": ("medium",)}, {"new": ()},
        ]) as get:
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("low", "high"))
            self.assertEqual(await self.cache.levels(self.provider, "new"), ())
            self.clock.return_value += catalog._MISS_REFRESH
            self.assertEqual(await self.cache.levels(self.provider, "new"), ("medium",))
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ())
            self.clock.return_value += catalog._REFRESH
            self.assertEqual(await self.cache.levels(self.provider, "new"), ())
            self.assertEqual(get.await_count, 3)

    async def test_outage_backs_off_with_bounded_stale_data_and_safe_logging(self):
        with self.assertLogs(catalog.logger, "WARNING") as logs, patch.object(
            catalog, "_download", side_effect=[
                {MODEL: ("high",)}, TimeoutError(SECRET), OSError(SECRET), {MODEL: ("low",)},
            ],
        ) as get:
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("high",))
            self.clock.return_value += catalog._REFRESH
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("high",))
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("high",))
            self.assertEqual(get.await_count, 2)
            self.clock.return_value = catalog._MAX_AGE
            self.assertIsNone(await self.cache.levels(self.provider, MODEL))
            self.clock.return_value += catalog._RETRY
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("low",))
        self.assertNotIn(SECRET, str(logs.output))

    async def test_auth_failure_discards_stale_catalog_and_cancellation_propagates(self):
        with self.assertLogs(catalog.logger, "WARNING"), patch.object(
            catalog, "_download", side_effect=[
                asyncio.CancelledError(), {MODEL: ("high",)}, PermissionError(),
            ],
        ):
            with self.assertRaises(asyncio.CancelledError):
                await self.cache.levels(self.provider, MODEL)
            self.assertEqual(await self.cache.levels(self.provider, MODEL), ("high",))
            self.clock.return_value += catalog._REFRESH
            self.assertIsNone(await self.cache.levels(self.provider, MODEL))
            self.assertIsNone(await self.cache.levels(self.provider, MODEL))

    @unittest.skipUnless(importlib.util.find_spec("httpx"), "Requires httpx")
    async def test_never_forwards_credentials_on_redirect_and_limits_body_size(self):
        import httpx

        for response in (
            httpx.Response(302, headers={"Location": "https://other.invalid/"}),
            httpx.Response(200, content=b" " * (catalog._MAX_BYTES + 1)),
            httpx.Response(403),
        ):
            with self.subTest(status=response.status_code), self.assertLogs(
                catalog.logger, "WARNING"
            ) as logs, patch(
                "httpx.AsyncHTTPTransport.handle_async_request", return_value=response,
            ) as get:
                self.assertIsNone(await self.cache.levels(self.provider, MODEL))
                get.assert_awaited_once()
                self.assertNotIn(SECRET, str(logs.output))
            self.clock.return_value += catalog._RETRY
