"""Offline integration tests against AstrBot and its QQ adapters."""

import asyncio
import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class AstrBotTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_hook(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, ASTRBOT_ROOT=tmp
        ):
            from astrbot.api.provider import ProviderRequest

            root = Path(__file__).resolve().parents[1]
            with patch.object(sys, "path", [str(root.parent), *sys.path]):
                entry = importlib.import_module(f"{root.name}.main")
            plugin = entry.QbotPlugin(Mock())
            plugin.get_kv_data = AsyncMock(return_value=[])
            await plugin.initialize()
            data = plugin.data_dir
            self.assertTrue(data.is_relative_to(Path(tmp).resolve()))
            empty, event, changed, invalid = Mock(), Mock(), Mock(), Mock()
            req = ProviderRequest(prompt="Hello", system_prompt="Tools")
            initial = ProviderRequest(system_prompt="Tools")
            await plugin.inject_persona(empty, initial)
            self.assertTrue(initial.system_prompt.startswith("Tools"))
            self.assertIn("Qbot", initial.system_prompt)

            (data / "active.toml").write_text(
                'id = "demo"\nmodules = ["identity"]', encoding="utf-8"
            )
            (data / "demo").mkdir()
            module = data / "demo" / "identity.md"
            module.write_text("Museum guide", encoding="utf-8")
            await plugin.inject_persona(event, req)
            await plugin.inject_persona(event, req)
            self.assertEqual(
                req.system_prompt, "Tools\n\n<qbot_persona>\nMuseum guide\n</qbot_persona>"
            )
            self.assertEqual(req.prompt, "Hello")
            self.assertEqual(req.contexts, [])

            module.write_text("Curator", encoding="utf-8")
            next_req = ProviderRequest()
            await plugin.inject_persona(changed, next_req)
            self.assertIn("Curator", next_req.system_prompt)
            self.assertNotIn("Museum guide", next_req.system_prompt)

            module.unlink()
            plugin.logger = Mock()
            failed = ProviderRequest(system_prompt="Retain")
            await plugin.inject_persona(invalid, failed)
            self.assertEqual(failed.system_prompt, "Retain")
            plugin.logger.warning.assert_called_once()
            self.assertNotIn(str(data), str(plugin.logger.warning.call_args))
            for message in (empty, event, changed, invalid):
                self.assertEqual(message.mock_calls, [])

    async def test_qq_group_restore(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, ASTRBOT_ROOT=tmp
        ):
            from astrbot.api.event import MessageChain
            from astrbot.api.platform import (
                AstrBotMessage, MessageSession, MessageType, Platform,
            )
            from astrbot.core.platform.sources.qqofficial import (
                qqofficial_platform_adapter as ws,
            )
            from astrbot.core.platform.sources.qqofficial_webhook import (
                qo_webhook_adapter as webhook,
            )

            root = Path(__file__).resolve().parents[1]
            with patch.object(sys, "path", [str(root.parent), *sys.path]):
                entry = importlib.import_module(f"{root.name}.main")

            config = {
                "id": "demo", "appid": "123", "secret": "test-only",
                "enable_group_c2c": True, "enable_guild_direct_message": False,
            }
            for module, adapter_type in (
                (ws, ws.QQOfficialPlatformAdapter),
                (webhook, webhook.QQOfficialWebhookPlatformAdapter),
            ):
                with self.subTest(adapter=module.__name__), patch.object(
                    module, "botClient", side_effect=lambda **kwargs: Mock()
                ), patch.object(Platform, "send_by_session", new_callable=AsyncMock):
                    context = Mock()
                    first = adapter_type(config, {}, asyncio.Queue())
                    context.get_platform_inst.return_value = first
                    plugin = entry.QbotPlugin(context)
                    plugin.get_kv_data = AsyncMock(return_value=[])
                    plugin.put_kv_data = AsyncMock()
                    await plugin.initialize()
                    msg = AstrBotMessage()
                    msg.message_str = "sample"
                    msg.type = MessageType.GROUP_MESSAGE
                    msg.session_id = msg.group_id = "AB" * 16
                    msg.raw_message = SimpleNamespace(group_openid=msg.group_id)
                    event = first.create_event(msg)
                    await plugin.remember_qq_group(event)
                    plugin.put_kv_data.assert_awaited_once()
                    key, saved = plugin.put_kv_data.await_args.args
                    self.assertEqual(saved, [f"demo:123:{msg.group_id}"])

                    # Plugins load before platforms on startup.
                    context.get_platform_inst.return_value = None
                    restarted = entry.QbotPlugin(context)
                    restarted.get_kv_data = AsyncMock(return_value=saved)
                    await restarted.initialize()
                    restarted.get_kv_data.assert_awaited_once_with(key, [])
                    fresh = adapter_type(config, {}, asyncio.Queue())
                    context.get_platform_inst.return_value = fresh
                    post = AsyncMock(return_value={"id": "synthetic"})
                    fresh.client.api.post_group_message = post
                    session = MessageSession("demo", msg.type, msg.group_id)
                    chain = MessageChain().message("test")
                    await fresh.send_by_session(session, chain)
                    post.assert_not_awaited()
                    await restarted.restore_qq_groups()
                    await fresh.send_by_session(session, chain)
                    post.assert_awaited_once()
                    self.assertEqual(post.await_args.kwargs["group_openid"], msg.group_id)
                    self.assertNotIn("msg_id", post.await_args.kwargs)

                    # A plugin-only reload gets no platform-loaded callback.
                    hot = entry.QbotPlugin(context)
                    hot.get_kv_data = AsyncMock(return_value=saved)
                    with patch.object(fresh, "remember_session_scene") as remember:
                        await hot.initialize()
                        remember.assert_called_once_with(msg.group_id, "group")
