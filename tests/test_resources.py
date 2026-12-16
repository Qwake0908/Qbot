"""Read synthetic resources through AstrBot's per-request role tool."""

import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class ResourceToolTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        module = importlib.import_module(f"{root.name}.qbot.roles.tools")
        self.tools = module.role_tools
        self.role = module.Persona(
            "Guide", False, resources=("map.md",), source=Path(tmp), role_id="museum"
        )
        self.file = Path(tmp) / "roles/museum/resources/map.md"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("East wing")
        self.reader = self.tools(
            None, Mock(role=self.role, authorize=AsyncMock())
        ).get_tool("qbot_read_resource")

    async def read(self, path="map.md", **options):
        return await self.reader.call(None, path=path, **options)

    async def test_unicode_offsets_and_continuation(self):
        self.assertEqual(await self.read(), "East wing")
        prefix = "汉📚" * 4000
        self.file.write_text(prefix + "展厅出口")
        page = await self.read()
        self.assertTrue(page.startswith(prefix + "\n\n"))
        self.assertNotIn("展厅出口", page)
        self.assertIn("8004", page)
        self.assertIn("offset=8000", page)
        tail = await self.read(offset=8000)
        self.assertTrue(tail.startswith("展厅出口\n\n"))
        self.assertNotIn("续读", tail)
        self.assertEqual(await self.read(limit=16000), prefix + "展厅出口")

    async def test_keyword_starts_at_first_match_after_offset(self):
        self.file.write_text("展厅甲，展厅乙。")
        page = await self.read(offset=1, keyword="展厅", limit=3)
        self.assertTrue(page.startswith("展厅乙\n\n"))
        self.assertIn("offset=4", page)
        self.assertIn("offset=7", page)
        self.assertNotIn("展厅甲", await self.read(keyword="missing"))

    async def test_invalid_ranges_and_unlisted_data_are_rejected(self):
        for options in (
            {"offset": -1},
            {"offset": True},
            {"offset": 14},
            {"offset": "1"},
            {"limit": 0},
            {"limit": 16001},
            {"limit": 1.5},
            {"limit": True},
            {"keyword": ""},
            {"keyword": 3},
            {"keyword": None},
            {"path": "draft.md"},
            {"path": "../map.md"},
        ):
            with self.subTest(options=options):
                self.assertTrue((await self.read(**options)).startswith("error:"))
        (self.file.parent / "alias.md").hardlink_to(self.file)
        self.assertTrue((await self.read()).startswith("error:"))

    def test_reader_requires_resources_and_tool_permission(self):
        for role in (
            replace(self.role, resources=()),
            replace(self.role, enable=()),
            replace(self.role, disable=("qbot_read_resource",)),
        ):
            self.assertIsNone(self.tools(None, Mock(role=role)))
