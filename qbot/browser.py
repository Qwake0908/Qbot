"""One offline Chromium per plugin, with a fresh isolated context per document."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path


class Browser:
    def __init__(self, assets: Path | None = None):
        self._assets = assets
        self._driver = None
        self._browser = None
        self._lock = asyncio.Lock()
        self.slots = asyncio.Semaphore(2)

    async def _connect(self):
        from playwright.async_api import async_playwright

        async with self._lock:
            if self._driver is None:
                self._driver = await async_playwright().start()
            if self._browser is None or not self._browser.is_connected():
                # Fontconfig reads $XDG_DATA_HOME/fonts. Scope it to this browser.
                env = None
                if self._assets and (self._assets / "fonts").is_dir():
                    env = {**os.environ, "XDG_DATA_HOME": str(self._assets.resolve())}
                self._browser = await self._driver.chromium.launch(timeout=10000, env=env)
            return self._browser

    async def close(self):
        async with self._lock:
            try:
                if self._browser is not None:
                    await self._browser.close()
            finally:
                self._browser = None
                if self._driver is not None:
                    await self._driver.stop()
                    self._driver = None

    @asynccontextmanager
    async def page(self, width: int, height: int, *, scale: float = 1, scripts: bool = False):
        browser = await self._connect()
        page = await browser.new_page(
            viewport={"width": width, "height": height},
            device_scale_factor=scale,
            java_script_enabled=scripts,
            offline=True,
            service_workers="block",
            locale="zh-CN",
        )
        try:
            yield page
        finally:
            await page.context.close()
