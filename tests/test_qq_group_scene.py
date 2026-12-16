"""Verify QQ routing persistence with no AstrBot installation or network."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from qbot.qq.scenes import QQGroupScenes


def make_adapter(appid="100", name="qq_official"):
    return SimpleNamespace(
        appid=appid,
        meta=lambda: SimpleNamespace(name=name),
        client=object(),
        remember_session_scene=Mock(),
    )


def incoming(adapter, group="demo", platform="qq"):
    return SimpleNamespace(
        get_platform_id=lambda: platform,
        get_platform_name=lambda: adapter.meta().name,
        get_group_id=lambda: group,
        message_obj=SimpleNamespace(raw_message=SimpleNamespace(group_openid=group)),
        bot=adapter.client,
    )


class QQGroupScenesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = make_adapter()
        self.platforms = {"qq": self.adapter}
        self.saved = []

        async def write(key, value):
            await asyncio.sleep(0)
            self.saved = value

        self.plugin = SimpleNamespace(
            context=SimpleNamespace(get_platform_inst=self.platforms.get),
            get_kv_data=AsyncMock(side_effect=lambda key, default: self.saved),
            put_kv_data=AsyncMock(side_effect=write),
            logger=Mock(),
        )
        self.scenes = QQGroupScenes(self.plugin, [])

    async def test_concurrent_groups_and_duplicate_delivery(self):
        await asyncio.gather(
            *(self.scenes.observe(incoming(self.adapter, g)) for g in ("a", "b", "a"))
        )
        self.assertEqual(self.saved, ["qq:100:a", "qq:100:b"])
        self.assertEqual(self.plugin.put_kv_data.await_count, 2)
        self.assertEqual(self.plugin.get_kv_data.await_count, 1)

    async def test_no_cross_account_or_platform_restore(self):
        await self.scenes.observe(incoming(self.adapter))
        other = make_adapter("200")
        self.platforms["qq"] = other
        self.platforms["second"] = make_adapter()
        reloaded = QQGroupScenes(self.plugin, [])
        await reloaded.restore()
        other.remember_session_scene.assert_not_called()
        self.platforms["second"].remember_session_scene.assert_not_called()
        await reloaded.observe(incoming(other, "other"))
        self.platforms["qq"] = make_adapter(100)
        await reloaded.restore()
        self.platforms["qq"].remember_session_scene.assert_called_once_with("demo", "group")
        self.assertEqual(self.saved, ["qq:100:demo", "qq:200:other"])

    async def test_reject_ambiguous_or_stale_events(self):
        channel = incoming(self.adapter)
        channel.message_obj.raw_message = SimpleNamespace(channel_id="demo")
        mismatch = incoming(self.adapter)
        mismatch.message_obj.raw_message.group_openid = "another"
        stale = incoming(make_adapter())
        for event in (
            channel,
            mismatch,
            stale,
            incoming(self.adapter, ""),
            incoming(self.adapter, "a:b"),
            incoming(self.adapter, platform="missing"),
            incoming(make_adapter(name="webchat")),
        ):
            await self.scenes.observe(event)
        self.plugin.put_kv_data.assert_not_awaited()

    async def test_exclusion_prunes_only_one_route(self):
        self.saved = ["qq:100:a", "qq:100:b", "qq:101:a"]
        scenes = QQGroupScenes(self.plugin, ["qq:100:a"])
        await scenes.restore()
        await scenes.observe(incoming(self.adapter, "a"))
        self.assertEqual(self.saved, ["qq:100:b", "qq:101:a"])
        self.plugin.put_kv_data.assert_awaited_once()
        self.adapter.remember_session_scene.assert_called_once_with("b", "group")

    async def test_bad_storage_is_not_overwritten_and_recovery_retries(self):
        self.saved = ["qq:100:a", "invalid"]
        await self.scenes.restore()
        await self.scenes.observe(incoming(self.adapter))
        self.adapter.remember_session_scene.assert_not_called()
        self.plugin.put_kv_data.assert_not_awaited()
        self.saved = ["qq:100:a"]
        await self.scenes.restore()
        self.adapter.remember_session_scene.assert_called_once_with("a", "group")

    async def test_failed_write_is_retried_without_logging_payload(self):
        original = self.plugin.put_kv_data.side_effect
        self.plugin.put_kv_data.side_effect = OSError("private data")
        event = incoming(self.adapter, "hidden_group")
        await self.scenes.observe(event)
        self.plugin.put_kv_data.side_effect = original
        await self.scenes.observe(event)
        self.assertEqual(self.saved, ["qq:100:hidden_group"])
        self.plugin.logger.warning.assert_called_once()
        logs = str(self.plugin.logger.warning.call_args)
        self.assertNotIn("private data", logs)
        self.assertNotIn("hidden_group", logs)

    async def test_adapter_failure_is_local(self):
        self.saved = ["disabled:100:a", "other:100:a", "qq:100:b", "old:100:c"]
        self.platforms["other"] = make_adapter(name="webchat")
        self.platforms["old"] = make_adapter()
        del self.platforms["old"].remember_session_scene
        await self.scenes.restore()
        self.platforms["other"].remember_session_scene.assert_not_called()
        self.adapter.remember_session_scene.assert_called_once_with("b", "group")
        self.plugin.logger.warning.assert_called_once()

    async def test_no_write_on_replay_and_retry_on_next_platform_load(self):
        self.saved = ["qq:100:demo"]
        self.plugin.get_kv_data.side_effect = [OSError("sensitive"), self.saved]
        await self.scenes.restore()
        self.adapter.remember_session_scene.assert_not_called()
        await self.scenes.restore()
        self.adapter.remember_session_scene.assert_called_once_with("demo", "group")
        await self.scenes.observe(incoming(self.adapter))
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertNotIn("sensitive", str(self.plugin.logger.warning.call_args))
