"""Exercise per-session Magpie effort with synthetic AstrBot events."""

import importlib
import importlib.util
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

CODEX = "codex/gpt-6.2-sol"
FLASH = "minimax-cn/DeepSeek-Flash"


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class EffortTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.main = importlib.import_module(f"{root.name}.main")
        import httpx
        from astrbot.api.provider import Provider
        from astrbot.api.star import Context

        self.data = Path(tmp)
        self.store = {}
        self.config = {"advanced_users": ["demo:vip"]}
        self.provider = Mock(spec=Provider)
        self.provider.get_model.return_value = CODEX
        self.provider.get_current_key.return_value = "example"
        self.provider.provider_config = {
            "api_base": "https://unit.invalid/prefix/v1/",
            "provider_source_id": "magpie",
            "custom_extra_body": {"web_search_options": {}},
        }
        tiers = ["low", "high", "max"]
        self.rows = [
            {"id": CODEX, "reasoning_levels": ["low", "medium", "high", "xhigh", "max"]},
            {"id": FLASH, "reasoning_levels": tiers},
            {"id": "kimi-code-cn/k3.1-pro", "reasoning_levels": tiers},
            {"id": "kimi-code-cn/k3.2-flash", "reasoning_levels": tiers},
        ]
        self.get = self.enterContext(patch(
            "httpx.AsyncHTTPTransport.handle_async_request",
            side_effect=lambda *_: httpx.Response(200, json={"data": self.rows}),
        ))
        self.context = Mock(spec=Context)
        self.context.get_using_provider_async = AsyncMock(return_value=self.provider)
        self.reload_plugin()

    def reload_plugin(self):
        plugin = self.main.QbotPlugin(self.context, self.config)
        plugin.data_dir = self.data
        plugin._persona = AsyncMock(return_value=None)
        plugin.get_kv_data = AsyncMock(side_effect=self.store.get)
        plugin.put_kv_data = AsyncMock(side_effect=self.store.__setitem__)
        self.plugin = plugin

    def event(self, sender="owner", *, admin=True, group=None, platform="demo"):
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        msg.type = (
            MessageType.GROUP_MESSAGE
            if group is not None
            else MessageType.FRIEND_MESSAGE
        )
        msg.group_id = group or ""
        msg.sender = MessageMember(user_id=sender, nickname="管理员")
        msg.message = []
        event = AstrMessageEvent(
            "effort",
            msg,
            PlatformMetadata("qq_official", "test", platform),
            sender if group is None else group,
        )
        event.role = "admin" if admin else "member"
        return event

    async def command(self, event, value=""):
        event.message_str = f"effort {value}".strip()
        result = await self.plugin.effort_command(event)
        self.assertIsInstance(result, self.main.MessageEventResult)
        self.assertTrue(result.chain[0].text.strip())
        return result.chain[0].text

    async def model(self, event, model=None):
        req = self.main.ProviderRequest(model=model)
        await self.plugin.apply_effort(event, req)
        return req.model

    async def test_default_change_reload_and_reset_do_not_mutate_provider(self):
        original = deepcopy(self.provider.provider_config)
        await self.command(self.event())
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertEqual(await self.model(self.event()), f"{CODEX}:high")
        await self.command(self.event(), "low")
        self.reload_plugin()
        self.assertEqual(await self.model(self.event()), f"{CODEX}:low")
        await self.command(self.event(), "default")
        self.assertEqual(await self.model(self.event()), f"{CODEX}:high")
        self.assertEqual(self.provider.provider_config, original)
        self.assertEqual(self.provider.get_model(), CODEX)
        self.provider.set_model.assert_not_called()

    async def test_advanced_user_can_write_in_private_and_group_until_removed(self):
        private = self.event("vip", admin=False)
        group = self.event("vip", admin=False, group="shared")
        await self.command(private, "low")
        await self.command(group, "medium")
        member = self.event("member", admin=False, group="shared")
        self.assertEqual(await self.model(private), f"{CODEX}:low")
        self.assertEqual(await self.model(member), f"{CODEX}:medium")

        self.config["advanced_users"].clear()
        self.plugin.put_kv_data.reset_mock()
        for event in (private, group):
            await self.command(event, "high")
            await self.command(event, "default")
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertEqual(await self.model(private), f"{CODEX}:low")
        self.assertEqual(await self.model(member), f"{CODEX}:medium")

    async def test_reject_untrusted_or_unprivileged_writes(self):
        revoked = self.event()
        await self.command(revoked, "low")
        revoked.role = "member"
        automatic = self.event()
        automatic.source = "cron"
        forged = self.event()
        forged.set_extra("_api_key_allow_admin_role", False)
        impersonated = self.event("vip", admin=False)
        impersonated.source = "plugin"
        self.plugin.put_kv_data.reset_mock()
        for denied in (
            revoked,
            self.event("member", admin=False),
            self.event("member", admin=False, group="shared"),
            self.event("vip", admin=False, platform="other"),
            self.event("vip", admin=False, platform="other", group="shared"),
            forged,
            impersonated,
            self.event("", group="shared"),
            self.event(platform=""),
            automatic,
        ):
            for value in ("high", "default"):
                await self.command(denied, value)
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertEqual(await self.model(self.event()), f"{CODEX}:low")

    async def test_shared_group_uses_umo_not_sender(self):
        await self.command(self.event(group="shared"), "low")
        member = self.event("member", group="shared", admin=False)
        self.assertEqual(await self.model(member), f"{CODEX}:low")
        for other in (
            self.event(group="another"),
            self.event(group="shared", platform="other"),
            self.event("shared"),
            self.event(),
        ):
            self.assertEqual(await self.model(other), f"{CODEX}:high")
        await self.command(self.event(), "low")
        self.assertEqual(await self.model(self.event("other")), f"{CODEX}:high")
        self.assertEqual(await self.model(self.event(platform="other")), f"{CODEX}:high")

    async def test_flash_rejects_unsupported_level_and_keeps_previous_choice(self):
        self.provider.get_model.return_value = FLASH
        for level in ("low", "high", "max"):
            await self.command(self.event(), level)
            self.assertEqual(await self.model(self.event()), f"{FLASH}:{level}")
        self.plugin.put_kv_data.reset_mock()
        for invalid in ("medium", "xhigh", "unknown", "low high"):
            await self.command(self.event(), invalid)
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertEqual(await self.model(self.event()), f"{FLASH}:max")

    async def test_kimi_levels_apply_to_this_session_and_reset_to_high(self):
        for model in ("kimi-code-cn/k3.1-pro", "kimi-code-cn/k3.2-flash"):
            with self.subTest(model=model):
                self.provider.get_model.return_value = model
                group = self.event("vip", admin=False, group="shared")
                other = self.event("member", admin=False, group="shared")
                info = await self.command(group)
                self.assertIn("high（默认）", info)
                self.assertIn("可选 low / high / max。", info)
                for level in ("low", "high", "max"):
                    await self.command(group, level)
                    self.assertEqual(await self.model(other), f"{model}:{level}")
                self.assertEqual(await self.model(self.event()), f"{model}:high")
                for invalid in ("medium", "xhigh"):
                    self.assertIn("未修改", await self.command(group, invalid))
                self.assertEqual(await self.model(other), f"{model}:max")
                self.assertEqual(await self.model(other, f"{model}:low"), f"{model}:low")
                await self.command(group, "default")
                self.assertEqual(await self.model(other), f"{model}:high")

    async def test_kimi_fallback_does_not_overwrite_another_models_level(self):
        event = self.event()
        await self.command(event, "xhigh")
        self.provider.get_model.return_value = "kimi-code-cn/k3.1-pro"
        self.assertIn("不支持已保存的 xhigh", await self.command(event))
        self.assertEqual(await self.model(event), "kimi-code-cn/k3.1-pro:high")
        self.provider.get_model.return_value = CODEX
        self.assertEqual(await self.model(event), f"{CODEX}:xhigh")

    async def test_new_magpie_model_reads_its_levels_without_a_plugin_update(self):
        future = "test/vendor-future"
        self.provider.get_model.return_value = future
        self.rows.append({
            "id": future,
            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
        })
        self.assertIn("可选 low / high。", await self.command(self.event()))
        await self.command(self.event(), "low")
        self.assertEqual(await self.model(self.event()), f"{future}:low")
        self.assertIn("未修改", await self.command(self.event(), "max"))
        self.get.assert_awaited_once()
        req = self.get.await_args.args[-1]
        self.assertEqual(req.method, "GET")
        self.assertEqual(str(req.url), "https://unit.invalid/prefix/v1/models")
        self.assertEqual(req.headers["Authorization"], "Bearer example")

    async def test_without_high_the_gateway_chooses_until_a_valid_choice_is_made(self):
        self.rows[0]["reasoning_levels"] = ["none", "medium"]
        self.assertIn("由模型决定", await self.command(self.event()))
        self.assertIsNone(await self.model(self.event()))
        await self.command(self.event(), "none")
        self.assertEqual(await self.model(self.event()), f"{CODEX}:none")
        await self.command(self.event(), "默认")
        self.assertIsNone(await self.model(self.event()))
        await self.command(self.event(), "medium")
        self.assertEqual(await self.model(self.event()), f"{CODEX}:medium")

    async def test_unreachable_catalog_keeps_preferences_and_leaves_request_alone(self):
        await self.command(self.event(), "low")
        self.reload_plugin()
        self.get.side_effect = TimeoutError()
        self.assertIn("暂时无法读取", await self.command(self.event(), "max"))
        self.plugin.put_kv_data.assert_not_awaited()
        self.assertIsNone(await self.model(self.event()))
        self.assertEqual(await self.model(self.event(), FLASH), FLASH)
        self.assertEqual(list(self.store.values()), ["low"])

    async def test_same_model_from_another_source_is_untouched(self):
        await self.command(self.event(), "low")
        self.provider.provider_config["provider_source_id"] = "other"
        self.assertIsNone(await self.model(self.event()))
        self.assertEqual(await self.model(self.event(), CODEX), CODEX)

    async def test_role_model_and_temporary_fallback_keep_the_preference(self):
        await self.command(self.event(), "xhigh")
        self.provider.get_model.return_value = FLASH
        self.assertEqual(await self.model(self.event()), f"{FLASH}:high")
        self.assertEqual(await self.model(self.event(), CODEX), f"{CODEX}:xhigh")
        self.assertEqual(await self.model(self.event(), "other"), "other")
        self.assertEqual(await self.model(self.event(), CODEX + ":low"), CODEX + ":low")
        role_provider = Mock(spec=self.main.Provider)
        role_provider.provider_config = self.provider.provider_config
        role_provider.get_current_key.return_value = "example"
        role_provider.get_model.return_value = CODEX
        self.context.get_provider_by_id.return_value = role_provider
        role = Mock(provider="role-provider", model=None)
        self.plugin._persona.return_value = role
        event = self.event()
        result = await self.plugin.effort_command(event)
        self.assertIn(CODEX, result.chain[0].text)
        event.set_extra("selected_provider", role.provider)
        self.assertEqual(await self.model(event), f"{CODEX}:xhigh")
        self.context.get_provider_by_id.assert_called_with(role.provider)

    async def test_unavailable_or_corrupt_storage_uses_high(self):
        self.plugin.get_kv_data = AsyncMock(return_value="invalid")
        self.assertEqual(await self.model(self.event()), f"{CODEX}:high")
        self.plugin.get_kv_data.side_effect = OSError()
        self.assertEqual(await self.model(self.event()), f"{CODEX}:high")

    async def test_revoke_while_waiting_for_magpie_does_not_save(self):
        vip = self.event("vip", admin=False, group="shared")
        respond = self.get.side_effect

        def revoke(*args):
            self.config["advanced_users"].clear()
            return respond(*args)

        self.get.side_effect = revoke
        self.assertIn("权限已变化", await self.command(vip, "low"))
        self.get.assert_awaited_once()
        self.plugin.put_kv_data.assert_not_awaited()

    async def test_revoke_while_resolving_provider(self):
        admin = self.event()

        async def revoke(umo):
            if umo == admin.unified_msg_origin:
                admin.role = "member"
            else:
                self.config["advanced_users"].clear()
            return self.provider

        lookup = self.context.get_using_provider_async
        lookup.side_effect = revoke
        await self.command(admin, "low")
        await self.command(self.event("vip", admin=False, group="shared"), "low")
        self.assertEqual(lookup.await_count, 2)
        self.plugin.put_kv_data.assert_not_awaited()
