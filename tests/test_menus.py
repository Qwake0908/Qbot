"""Exercise typed menus through isolated AstrBot sessions and local Chromium."""

import base64
import importlib
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_tavern_sessions import TavernFixture

from qbot.browser import Browser
from qbot.menus import Group, Menu, Row
from qbot.menus.render import MAX_HEIGHT, WIDTH, document, render


class TableTest(unittest.IsolatedAsyncioTestCase):
    def test_all_user_fields_are_escaped(self):
        value = '</td><img src="https://invalid.test/"><script>1</script>'
        row = Row(value, value, value, value)
        html = document(Menu(value, value, [Group(value, [row])], "fallback", value))
        self.assertEqual(html.count("&lt;img"), 8)
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("url(", html)

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "Requires local Chromium")
    async def test_bounded_offline_png_and_isolated_contexts(self):
        browser = Browser()
        self.addAsyncCleanup(browser.close)
        rows = [Row("/选择 " + "a" * 64, "测试" * 16, state="当前")]
        menu = Menu("列表", "示例", [Group("操作", rows)], "text")
        engine = await browser._connect()
        png = await render(browser, menu)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(int.from_bytes(png[16:20], "big"), 1080)
        self.assertLessEqual(int.from_bytes(png[20:24], "big"), 1080 * MAX_HEIGHT / WIDTH)
        with self.assertRaises(ValueError):
            await render(browser, Menu("大", "", [Group("", rows * 60)], "plain"))
        headings = [Row("候选/命中/注入", ""), Row("文档", "2/1/1")]
        async with browser.page(WIDTH, 100) as page:
            await page.set_content(document(Menu("诊断", "", [Group("", headings)], "text")))
            title = await page.locator("td").first.bounding_box()
            field = await page.locator("td").nth(1).bounding_box()
            self.assertGreater(title["width"], WIDTH * 0.9)
            self.assertLess(field["width"], WIDTH * 0.3)
            self.assertLess(title["height"], 40)
        self.assertEqual(engine.contexts, [])


class MenuFixture(TavernFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from astrbot.api.star import StarTools

        self.plugin.logger = Mock()
        folder = self.root / "data" / "plugin_data" / "test"
        folder.mkdir(parents=True)
        self.enterContext(patch.object(StarTools, "get_data_dir", return_value=folder))

    async def run_command(self, command, **options):
        event = self.event(command, **options)
        self.addCleanup(event.cleanup_temporary_local_files)
        handler = {
            "帮助": self.plugin.show_help,
            "qhelp": self.plugin.show_help,
            "状态": self.plugin.show_status,
            "角色列表": self.plugin.list_roles,
        }.get(command.split()[0], self.plugin.tavern_command)
        result = await handler(event)
        event.set_result(result)
        self.assertTrue(event.call_llm)
        self.assertFalse(result.use_t2i_)
        return event


class MenuTest(MenuFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        module = importlib.import_module(self.main.__package__ + ".qbot.menus.delivery")
        self.render = self.enterContext(patch.object(module, "render", return_value=b"png"))

    async def image(self, command, **options):
        from astrbot.api.message_components import Image

        event = await self.run_command(command, **options)
        result = event.get_result()
        self.assertLessEqual(len(result.get_plain_text()), 200)
        await self.plugin.mark_command_reply(event)
        await self.plugin.format_qq_reply(event)
        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], Image, str(self.plugin.logger.mock_calls))
        path = Path(result.chain[0].path)
        self.assertEqual(path.read_bytes(), b"png")
        event.cleanup_temporary_local_files()
        self.assertFalse(path.exists())
        return self.render.await_args.args[1]

    async def plain(self, command, **options):
        event = await self.run_command(command, **options)
        count = self.render.await_count
        await self.plugin.mark_command_reply(event)
        self.assertEqual(count, self.render.await_count)
        return event.get_result().get_plain_text()

    async def test_permission_and_platform_specific_commands_share_one_table(self):
        for platform in ("qq_official", "qq_official_webhook", "telegram", "discord", "custom"):
            with self.subTest(platform=platform):
                view = await self.image("帮助", platform=platform)
                html = document(view)
                self.assertIn("/酒馆", html)
                self.assertIn("/角色列表", html)
                self.assertEqual("/长图样式" in html, platform.startswith("qq_official"))
                self.assertEqual("/codex" in html, platform.startswith("qq_official"))
                self.assertEqual(view.text, await self.plain("帮助 文字", platform=platform))
        restricted = document(await self.image("qhelp", group="team", admin=False))
        for name in ("/酒馆", "/切换角色", "/model", "/clear", "/添加高级用户"):
            self.assertNotIn(name, restricted)
        self.assertIn("无法核验", await self.plain("帮助", uid=""))
        self.assertIn("权限", await self.plain("酒馆", admin=False))

    async def test_instance_and_adapter_overrides_and_command_filter_are_independent(self):
        self.plugin.config.update(menu_text_platforms=["one", "telegram"], exclude_commands_from_context=False)
        self.assertIn("/状态", await self.plain("帮助"))
        self.assertIn("/状态", await self.plain("帮助", platform="telegram", instance="two"))
        await self.image("帮助", platform="custom", instance="two")
        await self.image("状态", instance="two")
        self.plugin.config["menu_text_platforms"] = ["*"]
        self.assertIn("/角色列表", await self.plain("酒馆", instance="two"))

    async def test_provenance_render_failure_and_authorization_change(self):
        from astrbot.api.message_components import Plain

        event = await self.run_command("帮助")
        original = event.get_result().get_plain_text()
        event.set_result(event.plain_result(original))
        await self.plugin.mark_command_reply(event)
        self.render.assert_not_called()
        event = await self.run_command("帮助")
        event.get_result().chain.append(Plain("other"))
        await self.plugin.mark_command_reply(event)
        self.render.assert_not_called()
        event = await self.run_command("帮助")
        self.render.side_effect = TimeoutError("private details")
        await self.plugin.mark_command_reply(event)
        self.assertEqual(event.get_result().get_plain_text(), original)
        self.assertNotIn("private details", str(self.plugin.logger.mock_calls))
        await self.plugin.mark_command_reply(event)
        self.render.assert_awaited_once()
        event = await self.run_command("帮助")
        def revoke(*_):
            event.role = "member"
            return b"png"

        self.render.side_effect = revoke
        await self.plugin.mark_command_reply(event)
        self.assertIn("重新查询", event.get_result().get_plain_text())
        self.assertNotIn("/codex", event.get_result().get_plain_text())

    async def test_role_visibility_and_story_are_rechecked_after_render(self):
        await self.switch("ferry")
        role = await self.run_command("角色列表")
        overview = await self.run_command("酒馆")
        table = await self.run_command("世界书")
        await self.command("剧情 新建 第二局")
        await self.plugin.mark_command_reply(table)
        self.assertIn("重新查询", table.get_result().get_plain_text())
        self.access.write_text("[roles.ferry]\nenabled=false")
        for event in (role, overview):
            await self.plugin.mark_command_reply(event)
            value = event.get_result().get_plain_text()
            self.assertIn("重新查询", value)
            self.assertNotIn("ferry", value)

    async def test_generic_adapter_uses_its_own_card_grants(self):
        other = dict(platform="custom", instance="two")
        self.assertNotIn("ferry", document(await self.image("角色列表", **other)))
        self.access.write_text('[roles.ferry]\nenabled=true\nplatforms=["custom"]\nvisibility="private"')
        self.assertIn("/切换角色 ferry", document(await self.image("角色列表", **other)))
        self.assertNotIn("ferry", document(await self.image("角色列表", **{**other, "admin": False})))
        await self.switch("ferry", **other)
        self.assertIn("/世界书", document(await self.image("酒馆", **other)))
        self.assertNotIn("ferry", document(await self.image("角色列表")))

    async def test_story_tables_never_consume_content_or_repeat_a_write(self):
        await self.switch("ferry")
        self.assertIn("已命名", await self.plain("剧情 命名 文字"))
        for cmd in (
            "酒馆", "酒馆 帮助", "剧情", "剧情 帮助", "剧情 存档列表", "预设", "玩法",
            "世界书", "文档", "素材", "场景", "风格", "记忆", "记忆 帮助", "酒馆详情",
        ):
            with self.subTest(command=cmd):
                menu = await self.image(cmd)
                self.assertEqual(await self.plain(cmd + " 文字"), menu.text)
        self.assertIn("已记住", await self.plain("记住 事实 桥头 文字"))
        self.assertIn("桥头 文字", await self.plain("记忆"))
        self.assertEqual("本局世界书已启用 0/1。", await self.plain("世界书 关 1"))
        self.assertIn("已停用", document(await self.image("世界书")))
        self.assertIn("共 1 页", await self.plain("预设 第2页"))

    async def test_advanced_help_and_group_story_commands(self):
        self.plugin.config["advanced_users"] = ["one:123"]
        self.access.write_text(
            '[roles.train]\nenabled=true\nplatforms=["qq"]\nvisibility="restricted"\n'
            'users=["one:123"]\ngroups=["one:room"]'
        )
        await self.switch("train", admin=False)
        private = document(await self.image("酒馆", admin=False))
        self.assertIn("/剧情", private)
        self.assertNotIn("/酒馆诊断", private)
        self.assertNotIn("/酒馆诊断", document(await self.image("世界书", admin=False)))
        self.assertIn("/剧情 回放", document(await self.image("剧情 帮助", admin=False)))
        await self.switch("train", group="room")
        self.assertNotIn("/剧情 回放", document(await self.image("剧情 帮助", group="room")))
        self.assertIn("仅管理员", await self.plain("酒馆", group="room", admin=False))


    async def test_compact_list_fits_ten_visible_roles_and_keeps_switch_ids(self):
        roles = self.main.roles
        module = importlib.import_module(self.main.__package__ + ".qbot.roles.persona")
        choices = [
            module.RoleChoice(f"role{i}", f"旅人{i}", 4, f"role{i}（旅人{i}） · 4 个开场")
            for i in range(10)
        ]
        with (
            patch.object(roles, "role_choices", return_value=choices),
            patch.object(roles, "visible_roles", return_value=[x.label for x in choices]),
        ):
            menu = await self.image("角色列表")
            self.assertEqual(len(menu.groups[0].rows), 10)
            self.assertEqual(menu.text, await self.plain("角色列表 文字"))
            for item in choices:
                self.assertIn(f"/切换角色 {item.role_id}", document(menu))
                self.assertIn(item.role_id, menu.text)
            self.assertEqual("角色列表共 1 页。", await self.plain("角色列表 2"))

    async def test_list_pages_keep_original_indices_and_writes_keep_literal_names(self):
        await self.switch("ferry")
        for i in range(1, 9):
            await self.plain("剧情 新建 " + "长标题" * 7 + str(i))
        await self.plain("剧情 新建 第2页")
        second = await self.image("剧情 第2页")
        self.assertEqual(second.text, await self.plain("剧情 第2页 文字"))
        self.assertIn("/剧情 切换 10", document(second))
        self.assertIn("第2页", document(second))
        first = await self.image("剧情")
        self.assertIn("/剧情 第2页", first.tip)
        self.assertNotIn("/剧情 切换 10", document(first))


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Requires local Chromium")
class MenuPipelineTest(MenuFixture):
    async def test_one_image_through_registered_handler_and_native_decorate_stage(self):
        from astrbot.api.message_components import Image
        from astrbot.core.config.default import DEFAULT_CONFIG
        from astrbot.core.pipeline.process_stage.stage import (
            ProcessStage,
            StarRequestSubStage,
        )
        from astrbot.core.pipeline.respond.stage import RespondStage
        from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
        from astrbot.core.pipeline.scheduler import PipelineScheduler
        from astrbot.core.star.star import star_map
        from astrbot.core.star.star_handler import star_handlers_registry

        providers = SimpleNamespace(
            get_using_tts_provider_async=AsyncMock(return_value=None),
            get_config=Mock(return_value=DEFAULT_CONFIG),
        )
        context = SimpleNamespace(
            astrbot_config=DEFAULT_CONFIG, plugin_manager=SimpleNamespace(context=providers)
        )
        process = ProcessStage()
        process.ctx = context
        process.star_request_sub_stage = StarRequestSubStage()
        await process.star_request_sub_stage.initialize(context)
        process.agent_sub_stage = Mock()
        process.agent_sub_stage.process.side_effect = AssertionError("Unexpected model request")
        decorate, respond = ResultDecorateStage(), RespondStage()
        await decorate.initialize(context)
        await respond.initialize(context)
        scheduler = PipelineScheduler(context)
        scheduler.stages = [process, decorate, respond]
        metadata = SimpleNamespace(plugin_id="demo", name="demo", display_name="Qbot", activated=True)
        handlers = star_handlers_registry.get_handlers_by_module_name(self.main.__name__)
        self.enterContext(patch.dict(star_map, {self.main.__name__: metadata}, clear=True))
        for handler in handlers:
            self.enterContext(patch.object(handler, "handler", getattr(self.plugin, handler.handler_name)))
        command = next(h for h in handlers if h.handler_name == "show_help")
        event = self.event("帮助", platform="custom")
        self.addCleanup(event.cleanup_temporary_local_files)
        event.set_extra("activated_handlers", [command])
        event.set_extra("handlers_parsed_params", {command.handler_full_name: {}})
        event.send = AsyncMock()
        await scheduler._process_stages(event)
        event.send.assert_awaited_once()
        component, = event.send.await_args.args[0].chain
        self.assertIsInstance(component, Image)
        self.assertEqual(len(self.plugin.command_index.replies), 1)
        process.agent_sub_stage.process.assert_not_called()

    @unittest.skipUnless(
        all(importlib.util.find_spec(name) for name in ("botpy", "telegram", "discord")),
        "Requires AstrBot's QQ, Telegram and Discord adapters",
    )
    async def test_platform_adapters_read_the_same_local_png(self):
        from astrbot.core.platform.sources.discord.discord_platform_event import (
            DiscordPlatformEvent,
        )
        from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
            QQOfficialMessageEvent,
        )
        from astrbot.core.platform.sources.telegram.tg_event import (
            TelegramPlatformEvent,
        )

        event = await self.run_command("帮助", platform="discord")
        await self.plugin.mark_command_reply(event)
        result = event.get_result()
        data = Path(result.chain[0].path).read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG"))
        _, encoded, path, *_ = await QQOfficialMessageEvent._parse_to_qqofficial(result)
        self.assertEqual(base64.b64decode(encoded), data)
        self.assertEqual(Path(path).read_bytes(), data)
        telegram = AsyncMock()
        await TelegramPlatformEvent.send_with_client(telegram, result, "123")
        telegram.send_photo.assert_awaited_once()
        self.assertEqual(Path(telegram.send_photo.await_args.kwargs["photo"]).read_bytes(), data)
        discord = DiscordPlatformEvent("帮助", event.message_obj, event.platform_meta, "123", Mock())
        content, files, *_ = await discord._parse_to_discord(result)
        self.assertFalse(content)
        self.assertEqual(len(files), 1)
        self.addCleanup(files[0].close)
        self.assertEqual(files[0].fp.read(), data)
