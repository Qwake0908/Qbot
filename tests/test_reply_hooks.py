"""Exercise the public Qbot reply hooks without contacting QQ or a model."""

import asyncio
import base64
import importlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(importlib.util.find_spec("astrbot"), "Requires AstrBot")
class ReplyHooksTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ASTRBOT_ROOT=tmp))
        root = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(sys, "path", [str(root.parent), *sys.path]))
        self.entry = importlib.import_module(f"{root.name}.main")
        from astrbot.api.star import Context

        self.plugin = self.entry.QbotPlugin(Mock(spec=Context))
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.get_kv_data = AsyncMock(return_value=None)
        self.plugin.data_dir = Path(tmp)
        self.select_role("assistant")

    def select_role(self, name):
        folder = self.plugin.data_dir / name
        folder.mkdir(exist_ok=True)
        (folder / "identity.md").write_text(f"Demo {name}")
        (self.plugin.data_dir / "active.toml").write_text(
            f'id = "{name}"\nmodules = ["identity"]'
        )
        return folder / "settings.toml"

    def event(self, platform, *chain):
        from astrbot.api.event import MessageEventResult, ResultContentType
        from astrbot.api.platform import (
            AstrBotMessage,
            AstrMessageEvent,
            MessageMember,
            MessageType,
            PlatformMetadata,
        )

        msg = AstrBotMessage()
        group = platform == "qq_official_webhook"
        msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        msg.sender = MessageMember(user_id="user", nickname="User")
        msg.group_id = "group" if group else ""
        msg.message = []
        event = AstrMessageEvent(
            "question",
            msg,
            PlatformMetadata(platform, "demo", "test"),
            msg.group_id or "user",
        )
        event.set_extra("enable_streaming", True)
        event.set_extra("enable_reasoning", True)
        if chain:
            event.set_result(
                MessageEventResult(
                    chain=list(chain), result_content_type=ResultContentType.LLM_RESULT
                )
            )
        return event

    async def test_wait_once_per_qq_turn_and_keep_final_answer(self):
        from astrbot.api.message_components import Plain

        ctx = Mock(run_end_reason="completed", run_error=None)
        for platform in ("qq_official", "qq_official_webhook"):
            event = self.event(platform, Plain("正常回答"))
            event.send = AsyncMock()
            await self.plugin.prepare_qq_reply(event)
            with patch("asyncio.sleep", new_callable=AsyncMock) as delay:
                await self.plugin.start_qq_wait(event, ctx)
                await asyncio.wait_for(self.plugin.qq_waiting.pending[event], 1)
                delay.assert_awaited_once_with(180)
                await self.plugin.start_qq_wait(event, ctx)
                await self.plugin.finish_qq_wait(event, ctx, None)
            event.send.assert_awaited_once()
            self.assertIn("请稍候", event.send.await_args.args[0].chain[0].text)
            await self.plugin.format_qq_reply(event)
            self.assertEqual(event.get_result().chain[0].text, "正常回答")
            self.assertFalse(self.plugin.qq_waiting.pending)

    async def test_only_failed_qq_timeout_replaces_raw_error(self):
        from astrbot.api.message_components import Plain

        for reason, error, replace in (
            ("error", "APITimeoutError: Request timed out.", True),
            ("error", "504 Gateway Time-out", True),
            ("cancelled", "TimeoutError", False),
            ("completed", None, False),
            ("error", "Invalid request", False),
        ):
            ctx = Mock(run_end_reason=reason, run_error=error)
            event = self.event("qq_official_webhook", Plain("TimeoutError"))
            event.send = AsyncMock()
            await self.plugin.prepare_qq_reply(event)
            await self.plugin.start_qq_wait(event, ctx)
            await self.plugin.finish_qq_wait(event, ctx, None)
            await self.plugin.format_qq_reply(event)
            event.send.assert_not_awaited()
            text = event.get_result().chain[0].text
            if replace:
                self.assertIn("超时", text)
                self.assertNotIn("TimeoutError", text)
            else:
                self.assertEqual(text, "TimeoutError")

    async def test_native_failure_notices_hide_raw_details_in_both_delivery_modes(self):
        from types import SimpleNamespace
        from astrbot.api.event import MessageEventResult, ResultContentType
        from astrbot.api.provider import ProviderRequest
        from astrbot.core.agent.events import RuntimeErrorInfo, TurnFinished
        from astrbot.core.agent.runtime import TurnResult, TurnStatus
        from astrbot.core.agent_output import present_turn

        for platform, failure, expected in (
            ("qq_official_webhook", "All chat models failed: InternalServerError: 502 EOF", "连接"),
            ("telegram", "Connection reset by peer", "连接"),
            ("qq_official", "APITimeoutError: timed out", "超时"),
            ("telegram", "HTTP 429", "繁忙"),
            ("qq_official", "413 Payload Too Large", "内容过多"),
            ("qq_official_webhook", "AuthenticationError: 401", "管理员"),
            ("telegram", "ValueError", "暂时无法回答"),
        ):
            with self.subTest(platform=platform, failure=failure):
                event = self.event(platform)
                event.send = AsyncMock()
                await self.plugin.prepare_qq_reply(event)
                # Persona selection can reset the field before the request hook.
                event.set_extra("persona_custom_error_message", None)
                await self.plugin.filter_command_context(event, ProviderRequest(prompt="test"))
                raw = failure + " https://gateway.invalid/private?key=hidden"
                ctx = Mock(run_end_reason="error", run_error=raw)
                await self.plugin.start_qq_wait(event, ctx)
                await self.plugin.finish_qq_wait(event, ctx, None)
                result = TurnResult(
                    status=TurnStatus.FAILED, reason="error",
                    error=RuntimeErrorInfo(code="provider_error", message=raw),
                )

                async def events():
                    yield SimpleNamespace(payload=TurnFinished(result=result))

                turn = SimpleNamespace(input=SimpleNamespace(event=event), events=events)
                chains = [chain async for chain in present_turn(
                    turn, streaming=event.get_extra("enable_streaming")
                )]
                self.assertEqual(len(chains), 1)
                text = chains[0].get_plain_text()
                self.assertIn(expected, text)
                self.assertLessEqual(len(text), 50)
                for detail in (failure, "https", "hidden", "gateway.invalid"):
                    self.assertNotIn(detail, text)
                event.set_result(MessageEventResult(
                    chain=chains[0].chain, result_content_type=ResultContentType.LLM_RESULT,
                ))
                await self.plugin.format_qq_reply(event)
                self.assertEqual(event.get_result().get_plain_text(), text)
                self.assertFalse(event.get_result().use_t2i_)
                self.assertEqual(ctx.run_error, raw)
                event.send.assert_not_awaited()

    async def test_only_actual_chat_failures_replace_diagnostics(self):
        from astrbot.api.message_components import Plain

        diagnostic = "LLM 响应错误: All chat models failed: 502 EOF https://gateway.invalid"
        for platform, reason, replace in (
            ("qq_official", "error", True),
            ("qq_official_webhook", "completed", False),
            ("telegram", "cancelled", False),
            ("webchat", "error", False),
        ):
            event = self.event(platform, Plain(diagnostic))
            ctx = Mock(run_end_reason=reason, run_error="502 EOF")
            await self.plugin.finish_qq_wait(event, ctx, None)
            await self.plugin.format_qq_reply(event)
            text = event.get_result().get_plain_text()
            if replace:
                self.assertEqual(text, "模型连接暂时异常，请稍后重试。")
            else:
                self.assertEqual(text, diagnostic)

    async def test_buffered_answer_before_timeout_is_not_a_failure_notice(self):
        from astrbot.api.message_components import Plain

        event = self.event("qq_official", Plain("已完成第一步。"))
        ctx = Mock(run_end_reason="error", run_error="504 Gateway Timeout")
        await self.plugin.finish_qq_wait(event, ctx, None)
        await self.plugin.format_qq_reply(event)
        self.assertEqual(event.get_result().get_plain_text(), "已完成第一步。")
        self.assertIn("超时", event.get_extra("persona_custom_error_message"))

    async def test_history_image_budget_reserves_current_uploads_and_quotes(self):
        from copy import deepcopy
        from astrbot.api.provider import ProviderRequest
        from astrbot.core.agent.message import ImageURLPart, dump_messages, load_messages

        def image(number):
            return {"type": "image_url", "image_url": {"url": f"image-{number}"}}

        text = {"type": "text", "text": "caption"}
        history = [
            {"role": "user", "content": [image(0), text, image(1)]},
            {"role": "assistant", "content": "ack"},
            {"role": "tool", "content": [image(2)], "tool_call_id": "tool-1"},
            {"role": "user", "content": [image(3), image(4), image(5)]},
        ]
        history[0]["content"][0]["_no_save"] = True
        original = deepcopy(history)
        for platform, current, quoted, expected in (
            ("qq_official", 0, 0, [2, 3, 4, 5]),
            ("qq_official_webhook", 1, 0, [3, 4, 5]),
            ("telegram", 1, 2, [5]),
            ("telegram", 4, 0, []),
            ("qq_official", 5, 0, []),
            ("webchat", 0, 0, list(range(6))),
        ):
            with self.subTest(platform=platform, current=current, quoted=quoted):
                event = self.event(platform)
                images = [f"upload-{i}" for i in range(current)]
                extras = [ImageURLPart.model_validate(image(6)), image(7)][:quoted]
                req = ProviderRequest(
                    prompt="test", contexts=history, image_urls=list(images),
                    extra_user_content_parts=list(extras),
                )
                await self.plugin.filter_command_context(event, req)
                selected = [
                    part for m in req.contexts if isinstance(m["content"], list)
                    for part in m["content"] if part["type"] == "image_url"
                ]
                if platform == "webchat":
                    self.assertEqual(req.contexts, original)
                else:
                    self.assertEqual(selected, [image(i) for i in expected])
                    self.assertEqual(req.contexts[0]["content"][0]["text"], "[历史图片已省略]")
                    saved = dump_messages(load_messages(req.contexts))
                    self.assertEqual(len(saved[0]["content"]), 2)
                self.assertEqual(req.contexts[0]["content"][1], text)
                self.assertEqual(req.contexts[2]["tool_call_id"], "tool-1")
                self.assertTrue(req.contexts[2]["content"])
                self.assertEqual(req.image_urls, images)
                self.assertEqual(req.extra_user_content_parts, extras)
                self.assertEqual(len(load_messages(req.contexts)), len(history))
                self.assertEqual(history, original)
                before = deepcopy(req.contexts)
                await self.plugin.filter_command_context(event, req)
                self.assertEqual(req.contexts, before)

    async def test_wait_excludes_streaming_background_and_other_platforms(self):
        for platform, source, stream in (
            ("qq_official", None, True),
            ("qq_official", "cron", False),
            ("qq_official_webhook", "background_task", False),
            ("telegram", None, False),
        ):
            event = self.event(platform)
            event.source = source
            event.set_extra("enable_streaming", stream)
            await self.plugin.start_qq_wait(event, Mock())
            self.assertFalse(self.plugin.qq_waiting.pending)

    async def test_concurrent_qq_waits_cancel_independently_and_on_unload(self):
        ctx = Mock(run_end_reason="cancelled", run_error=None)
        first, second = [self.event("qq_official_webhook") for _ in range(2)]
        for event in (first, second):
            event.send = AsyncMock()
            await self.plugin.prepare_qq_reply(event)
            await self.plugin.start_qq_wait(event, ctx)
        tasks = self.plugin.qq_waiting.pending
        one, two = tasks[first], tasks[second]
        await self.plugin.finish_qq_wait(first, ctx, None)
        self.assertTrue(one.cancelled())
        self.assertFalse(two.done())
        await self.plugin.terminate()
        self.assertTrue(two.cancelled())
        for event in (first, second):
            event.send.assert_not_awaited()

    async def test_qq_waiting_and_request_guidance(self):
        from astrbot.api.provider import ProviderRequest

        for platform in ("qq_official", "qq_official_webhook"):
            with self.subTest(platform=platform):
                event = self.event(platform)
                await self.plugin.prepare_qq_reply(event)
                self.assertIs(event.get_extra("enable_streaming"), False)
                self.assertIs(event.get_extra("enable_reasoning"), False)
                req = ProviderRequest(prompt="question", system_prompt="Existing role")
                await self.plugin.guide_qq_reply(event, req)
                first = req.system_prompt
                self.assertIn("Existing role", first)
                self.assertIn("200", first)
                self.assertIn("markdown", first.lower())
                await self.plugin.guide_qq_reply(event, req)
                self.assertEqual(req.system_prompt, first)
                self.assertEqual(req.prompt, "question")

    async def test_policy_off_leaves_replies_and_tool_messages_alone(self):
        from astrbot.api.message_components import Plain
        from astrbot.api.provider import ProviderRequest
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        for name in ("museum", "assistant"):
            settings = self.select_role(name)
            if name == "assistant":
                settings.write_text("qq_reply_policy = false")
            for platform in ("qq_official", "qq_official_webhook"):
                with self.subTest(role=name, platform=platform):
                    text = "文" * 201
                    event = self.event(platform, Plain(text))
                    req = ProviderRequest(system_prompt="Tools")
                    await self.plugin.prepare_qq_reply(event)
                    await self.plugin.inject_persona(event, req)
                    await self.plugin.guide_qq_reply(event, req)
                    self.assertEqual(
                        req.system_prompt,
                        f"Tools\n\n<qbot_persona>\nDemo {name}\n</qbot_persona>",
                    )
                    self.assertIs(event.get_extra("enable_streaming"), True)
                    self.assertIs(event.get_extra("enable_reasoning"), True)
                    original = event.get_result().use_t2i_
                    await self.plugin.format_qq_reply(event)
                    self.assertIs(event.get_result().use_t2i_, original)
                    (reply,) = event.get_result().chain
                    self.assertEqual(reply.text, text)
                    args = {"messages": [{"type": "plain", "text": text}]}
                    await self.plugin.format_qq_tool(
                        event, SendMessageToUserTool(), args
                    )
                    self.assertEqual(
                        args, {"messages": [{"type": "plain", "text": text}]}
                    )

    async def test_switches_take_effect_on_next_event(self):
        from astrbot.api.message_components import Image, Plain
        from astrbot.api.provider import ProviderRequest

        text = "文" * 201
        first = self.event("qq_official", Plain(text))
        await self.plugin.prepare_qq_reply(first)
        settings = self.select_role("museum")
        second = self.event("qq_official", Plain(text))
        await self.plugin.prepare_qq_reply(second)
        settings.write_text("qq_reply_policy = true")
        third = self.event("qq_official", Plain(text))
        for event, name, enabled in (
            (first, "assistant", True),
            (second, "museum", False),
            (third, "museum", True),
        ):
            req = ProviderRequest()
            await self.plugin.guide_qq_reply(event, req)
            await self.plugin.inject_persona(event, req)
            self.assertIn(f"Demo {name}", req.system_prompt)
            self.assertEqual(self.entry.GUIDE in req.system_prompt, enabled)
            self.assertIs(event.get_extra("enable_streaming"), not enabled)
            await self.plugin.format_qq_reply(event)
            self.assertIsInstance(
                event.get_result().chain[0], Image if enabled else Plain
            )

    async def test_invalid_settings_do_not_suppress_role_or_expose_contents(self):
        from astrbot.api.provider import ProviderRequest

        self.plugin.logger = Mock()
        settings = self.select_role("assistant")
        settings.write_text('qq_reply_policy = "secret"')
        event = self.event("qq_official")
        req = ProviderRequest()
        await self.plugin.prepare_qq_reply(event)
        await self.plugin.guide_qq_reply(event, req)
        await self.plugin.inject_persona(event, req)
        self.assertIn("Demo assistant", req.system_prompt)
        self.assertNotIn(self.entry.GUIDE, req.system_prompt)
        self.plugin.logger.warning.assert_called_once()
        self.assertNotIn("secret", str(self.plugin.logger.warning.call_args))
        self.assertNotIn(str(settings), str(self.plugin.logger.warning.call_args))

    async def test_no_active_role_uses_bundled_assistant(self):
        from astrbot.api.provider import ProviderRequest

        (self.plugin.data_dir / "active.toml").unlink()
        event = self.event("qq_official")
        req = ProviderRequest(system_prompt="Original")
        await self.plugin.guide_qq_reply(event, req)
        self.assertIn("Original", req.system_prompt)
        self.assertIn(self.entry.GUIDE, req.system_prompt)
        self.assertIs(event.get_extra("enable_streaming"), False)

    async def test_text_boundary_and_mixed_chain(self):
        from PIL import Image as Pillow

        from astrbot.api.message_components import Image, Plain

        short = "文" * 200
        event = self.event("qq_official", Plain(short))
        await self.plugin.format_qq_reply(event)
        (part,) = event.get_result().chain
        self.assertIsInstance(part, Plain)
        self.assertEqual(part.text, short)

        data = io.BytesIO()
        Pillow.new("RGB", (2, 2)).save(data, "PNG")
        original = Image.fromBytes(data.getvalue())
        for platform, parts in (
            ("qq_official", [Plain(short + "字")]),
            ("qq_official", [Plain(r"结果是 $\sqrt{2}$。")]),
            ("qq_official_webhook", [Plain("甲" * 100), Plain("乙" * 101), original]),
        ):
            with self.subTest(platform=platform):
                event = self.event(platform, *parts)
                await self.plugin.format_qq_reply(event)
                chain = event.get_result().chain
                self.assertTrue(all(isinstance(item, Image) for item in chain))
                files = [item.file for item in chain]
                if original in parts:
                    self.assertEqual(files.count(original.file), 1)
                    files.remove(original.file)
                self.assertTrue(files)
                for file in files:
                    self.assertTrue(file.startswith("base64://"))
                    raw = base64.b64decode(
                        file.removeprefix("base64://"), validate=True
                    )
                    with Pillow.open(io.BytesIO(raw)) as page:
                        page.load()
                        self.assertGreater(min(page.size), 2)

    async def test_theme_uses_receiving_chat_and_falls_back_on_failure(self):
        from astrbot.api.message_components import Plain
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        module = importlib.import_module(f"{self.entry.__package__}.qbot.qq.themes")
        replies = self.plugin.qq_replies
        saved = {}
        self.plugin.put_kv_data = AsyncMock(side_effect=saved.__setitem__)
        self.plugin.get_kv_data.side_effect = saved.get
        group = self.event("qq_official_webhook", Plain("长" * 201))
        group.role = "admin"
        group.message_str = "长图样式 松间手记"
        group.session.session_id = "user_group"
        render = replies.renderer.render = AsyncMock(return_value=[b"image"])
        result = await self.plugin.card_theme_command(group)
        self.assertIn("固定为松间手记", result.chain[0].text)
        await self.plugin.format_qq_reply(group)
        self.assertEqual(render.await_args.args[-1], "松间手记")
        event = self.event("qq_official", Plain("短"))
        await self.plugin.format_qq_reply(event)
        self.assertEqual(render.await_count, 1)
        with patch(f"{self.entry.__package__}.qbot.qq.replies.temporary_file",
                   new_callable=AsyncMock, return_value="/tmp/demo.png"):
            for target, expected in (
                ("test:GroupMessage:group", "松间手记"),
                ("test:GroupMessage:other", "朱墨笺"),
                ("test:FriendMessage:group", "朱墨笺"),
            ):
                args = {"session": target, "messages": [{"type": "plain", "text": "长" * 201}]}
                await self.plugin.format_qq_tool(event, SendMessageToUserTool(), args)
                self.assertEqual(render.await_args.args[-1], expected)
                self.assertEqual(args["messages"][0]["type"], "image")
        saved[next(iter(saved))] = "paper"
        self.assertEqual(await replies.themes.effective(module.destination(group)), "朱墨笺")
        self.plugin.get_kv_data.side_effect = OSError("offline")
        self.assertEqual(await replies.themes.effective(module.destination(group)), "朱墨笺")

    async def test_model_images_are_scoped_and_embedded_once(self):
        from PIL import Image as Pillow
        from astrbot.api.message_components import Image, Plain
        from astrbot.api.provider import LLMResponse

        data = io.BytesIO()
        Pillow.new("RGB", (320, 180), "red").save(data, "PNG")
        encoded = base64.b64encode(data.getvalue()).decode()
        for mode in ("provider", "markdown", "chain"):
            with self.subTest(mode=mode):
                event = self.event("qq_official", Plain("前文后文"))
                response = LLMResponse(role="assistant", result_chain=event.get_result())
                if mode == "provider":
                    response.raw_completion = {"choices": [{"message": {"content": [
                        {"type": "text", "text": "前文"},
                        {"type": "image", "b64_json": encoded},
                        {"type": "text", "text": "后文"},
                    ]}}]}
                elif mode == "markdown":
                    response.completion_text = f"前文![红色](data:image/png;base64,{encoded})后文"
                else:
                    response.result_chain.chain = [
                        Plain("前文"), Image.fromBytes(data.getvalue()), Plain("后文")
                    ]
                await self.plugin.collect_qq_images(event, response)
                self.assertNotIn(encoded, response.completion_text)
                await self.plugin.format_qq_reply(event)
                (image,) = event.get_result().chain
                self.assertIsInstance(image, Image)
                with Pillow.open(io.BytesIO(base64.b64decode(image.file[9:]))) as page:
                    red, green, blue = page.convert("RGB").getpixel((500, 400))
                    self.assertGreater(red, 230)
                    self.assertLess(max(green, blue), 20)
                self.assertNotIn(event, self.plugin.qq_replies._sources)

    async def test_cached_gallery_sends_original_files_without_rendering(self):
        from astrbot.api.message_components import Image, Plain

        prefix = self.entry.__package__
        pictures = importlib.import_module(f"{prefix}.qbot.chat.pictures")
        urls = ["https://example.org/one.jpg", "https://example.org/two.png"]
        gallery = "\n\n".join(f"![图]({url})" for url in urls)
        event = self.event("qq_official_webhook", Plain(gallery))
        self.addCleanup(event.cleanup_temporary_local_files)
        paths = {url: await pictures.temporary_file(event, b"test") for url in urls}
        event.set_extra(pictures.ORIGINALS, paths)
        with patch.object(self.plugin.qq_replies.renderer, "render") as render:
            await self.plugin.format_qq_reply(event)
        render.assert_not_awaited()
        chain = event.get_result().chain
        self.assertEqual(len(chain), 2)
        for part, path in zip(chain, paths.values(), strict=True):
            self.assertIsInstance(part, Image)
            self.assertIn(path, part.file)
        article = self.event("qq_official_webhook", Plain("# 文章\n\n" + gallery))
        article.set_extra(pictures.ORIGINALS, paths)
        with patch.object(self.plugin.qq_replies.renderer, "render", return_value=[b"png"]) as render:
            await self.plugin.format_qq_reply(article)
        render.assert_awaited_once()

    async def test_tool_mixed_image_and_standalone_attachment(self):
        from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool

        event = self.event("qq_official")
        self.addCleanup(event.cleanup_temporary_local_files)
        image = {"type": "image", "url": "https://example.org/test.jpg"}
        tool = SendMessageToUserTool()
        single = {"messages": [image]}
        await self.plugin.format_qq_tool(event, tool, single)
        self.assertEqual(single["messages"], [image])
        messages = [
            {"type": "plain", "text": "前文"}, image,
            {"type": "plain", "text": "后文"}, {"type": "image", "url": "https://example.org/b.jpg"},
        ]
        args = {"messages": messages.copy()}
        with patch.object(self.plugin.qq_replies.renderer, "render") as render:
            await self.plugin.format_qq_tool(event, tool, args)
        render.assert_not_awaited()
        self.assertEqual(args["messages"], messages)

        # Only an explicit Markdown illustration belongs inside the article.
        image = {"type": "image", "url": "data:image/png;base64,YQ=="}
        args = {"messages": [
            {"type": "plain", "text": f"前文![]({image['url']})后文"},
        ]}
        with patch.object(self.plugin.qq_replies.renderer, "render", return_value=[b"png"]) as render:
            await self.plugin.format_qq_tool(event, tool, args)
        self.assertEqual(list(render.await_args.kwargs["sources"].values()), [image["url"]])
        self.assertIn("![]", render.await_args.args[0])
        self.assertEqual(len(args["messages"]), 1)
        self.assertTrue(Path(args["messages"][0]["path"]).is_file())

        args = {"messages": [{"type": "plain", "text": "长" * 201}, *messages[1:]]}
        with patch.object(self.plugin.qq_replies.renderer, "render", return_value=[b"png"]) as render:
            await self.plugin.format_qq_tool(event, tool, args)
        self.assertEqual(args["messages"][1:], [messages[1], messages[3]])
        self.assertNotIn("![]", render.await_args.args[0])
        self.assertEqual(render.await_args.kwargs["sources"], {})

    async def test_render_failure_returns_short_message(self):
        from astrbot.api.message_components import Plain

        event = self.event("qq_official", Plain("长" * 201))
        target = f"{self.entry.__package__}.qbot.qq.card.CardRenderer.render"
        with patch(target, side_effect=RuntimeError("internal-error")) as render:
            await self.plugin.format_qq_reply(event)
        render.assert_called()
        (reply,) = event.get_result().chain
        self.assertIsInstance(reply, Plain)
        self.assertTrue(0 < len(reply.text.strip()) <= 200)
        self.assertNotIn("internal-error", reply.text)

    async def test_non_qq_unchanged(self):
        from astrbot.api.message_components import Plain
        from astrbot.api.provider import ProviderRequest

        event = self.event("telegram", Plain("文" * 201))
        req = ProviderRequest(prompt="question", system_prompt="Existing role")
        await self.plugin.prepare_qq_reply(event)
        await self.plugin.guide_qq_reply(event, req)
        await self.plugin.format_qq_reply(event)
        self.assertIs(event.get_extra("enable_streaming"), True)
        self.assertIs(event.get_extra("enable_reasoning"), True)
        self.assertEqual(req.system_prompt, "Existing role")
        (reply,) = event.get_result().chain
        self.assertEqual(reply.text, "文" * 201)

    async def test_digest_and_prefixed_answer(self):
        from astrbot.api.message_components import Image, Plain

        for text in ["# 今日新闻\n## 本地\n开馆。\n## 科技\n发射。", "答" * 199]:
            event = self.event("qq_official", Plain(text))
            self.plugin.context.get_config.return_value = {
                "platform_settings": {"reply_prefix": "助手 "}
            }
            await self.plugin.format_qq_reply(event)
            self.assertIsInstance(event.get_result().chain[0], Image)
            self.assertIs(event.get_result().use_t2i_, False)

    async def test_proactive_tool_reaches_qq_as_local_image(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.platform import Platform
        from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )
        from astrbot.core.platform.sources.qqofficial import (
            qqofficial_platform_adapter as ws,
        )
        from astrbot.core.star.star import star_map
        from astrbot.core.star.star_handler import star_handlers_registry

        event = self.event("qq_official_webhook")
        event.source = "cron"
        target = event.unified_msg_origin
        context = self.plugin.context
        context.get_config.return_value = {
            "provider_settings": {"computer_use_runtime": "none"}
        }
        wrapper = AgentContextWrapper(context=AstrAgentContext(context, event))
        tool = SendMessageToUserTool()
        messages = [
            {"type": "plain", "text": "甲" * 100},
            {"type": "plain", "text": "乙" * 101},
        ]
        args = {"messages": messages, "session": target}
        handler = next(
            h
            for h in star_handlers_registry.get_handlers_by_module_name(
                self.entry.__name__
            )
            if h.handler_name == "format_qq_tool"
        )
        metadata = SimpleNamespace(
            activated=True,
            reserved=False,
            plugin_id="qbot",
            name="Qbot",
            display_name="Qbot",
        )
        self.addCleanup(event.cleanup_temporary_local_files)
        with (
            patch.dict(star_map, {self.entry.__name__: metadata}),
            patch.object(handler, "handler", self.plugin.format_qq_tool),
        ):
            await MainAgentHooks().on_tool_start(wrapper, tool, args)
        (part,) = args["messages"]
        self.assertEqual(part["type"], "image")
        path = Path(part["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(args["session"], target)
        self.assertEqual(len(messages), 2)
        context.send_message = AsyncMock(return_value=True)
        result = await tool.call(wrapper, **args)
        self.assertIn("Message sent", result)
        session, chain = context.send_message.await_args.args
        self.assertEqual(str(session), target)
        config = {
            "id": "test",
            "appid": "123",
            "secret": "test-only",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        }
        with (
            patch.object(ws, "botClient", return_value=Mock()),
            patch.object(Platform, "send_by_session", new_callable=AsyncMock),
        ):
            import asyncio

            adapter = ws.QQOfficialPlatformAdapter(config, {}, asyncio.Queue())
            adapter.remember_session_scene(session.session_id, "group")
            upload = adapter.client.api._http.request = AsyncMock(
                return_value={"file_uuid": "fake", "file_info": "fake"}
            )
            post = adapter.client.api.post_group_message = AsyncMock(
                return_value={"id": "fake"}
            )
            await adapter.send_by_session(session, chain)
            upload.assert_awaited_once()
            data = upload.await_args.kwargs["json"]["file_data"]
            self.assertEqual(base64.b64decode(data), path.read_bytes())
            post.assert_awaited_once()
            self.assertEqual(post.await_args.kwargs["msg_type"], 7)
            self.assertFalse(post.await_args.kwargs.get("content"))

            upload.reset_mock()
            post.reset_mock()
            args = {"messages": [part, part.copy(), part.copy()]}
            await self.plugin.format_qq_tool(event, tool, args)
            self.assertIn("Message sent", await tool.call(wrapper, **args))
            _, gallery = context.send_message.await_args.args
            await adapter.send_by_session(session, gallery)
            self.assertEqual(upload.await_count, 3)
            self.assertEqual(post.await_count, 3)
        event.cleanup_temporary_local_files()
        self.assertFalse(path.exists())

    async def test_proactive_caption_fallback_and_isolation(self):
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        tool = SendMessageToUserTool()
        file = {
            "type": "file",
            "url": "https://example.invalid/table",
            "text": "长" * 140,
        }
        args = {"messages": [{"type": "plain", "text": "长" * 61}, file]}
        await self.plugin.format_qq_tool(self.event("telegram"), tool, args)
        self.assertEqual(args["messages"][1], file)
        event = self.event("qq_official")
        with patch(
            f"{self.entry.__package__}.qbot.qq.card.CardRenderer.render",
            side_effect=ValueError("secret"),
        ):
            await self.plugin.format_qq_tool(event, tool, args)
        summary, attachment = args["messages"]
        self.assertIn("节选", summary["text"])
        self.assertLessEqual(len(summary["text"]), 200)
        self.assertNotIn("secret", summary["text"])
        self.assertEqual(attachment, {"type": "file", "url": file["url"]})
        other = {
            "messages": [{"type": "plain", "text": "文" * 201}],
            "session": "other:FriendMessage:user",
        }
        self.plugin.context.get_platform_inst.return_value.meta.return_value.name = (
            "telegram"
        )
        await self.plugin.format_qq_tool(event, tool, other)
        self.assertEqual(other["messages"][0]["type"], "plain")

    async def test_channel_requires_local_file_and_cleanup(self):
        from types import SimpleNamespace

        from astrbot.api.message_components import Plain
        from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
            QQOfficialMessageEvent,
        )

        event = self.event("qq_official", Plain("长" * 222))
        event.message_obj.raw_message = SimpleNamespace(channel_id="demo")
        self.addCleanup(event.cleanup_temporary_local_files)
        await self.plugin.format_qq_reply(event)
        text, _, path, *_ = await QQOfficialMessageEvent._parse_to_qqofficial(
            event.get_result()
        )
        self.assertFalse(text)
        self.assertTrue(path and Path(path).is_file())
        event.cleanup_temporary_local_files()
        self.assertFalse(Path(path).exists())

    async def test_tool_counts_plain_components_like_the_native_sender(self):
        from astrbot.core.astr_agent_runtime.tools.message_tools import (
            SendMessageToUserTool,
        )

        event = self.event("qq_official")
        self.addCleanup(event.cleanup_temporary_local_files)
        tool = SendMessageToUserTool()
        args = {
            "messages": [
                {"type": "plain", "text": "文" * 200},
                {"type": "plain", "text": 0},
            ]
        }
        await self.plugin.format_qq_tool(event, tool, args)
        self.assertEqual(args["messages"][0]["type"], "image")

    async def test_command_text_bypasses_both_qq_renderers(self):
        from astrbot.api.message_components import Plain

        context = self.plugin.context
        provider = Mock()
        provider.get_model.return_value = "codex/gpt-6.3-astra"
        provider.provider_config = {"provider_source_id": "magpie"}
        context.get_all_providers.return_value = [provider] * 15
        context.get_using_provider_async = AsyncMock(return_value=provider)
        render = self.plugin.qq_replies.renderer.render = AsyncMock(return_value=[b"image"])
        for platform in ("qq_official", "qq_official_webhook"):
            event = self.event(platform)
            event.role = "admin"
            event.message_str = "/model"
            result = await self.plugin.model_command(event)
            menu = result.get_plain_text()
            self.assertGreater(len(menu), 200)
            self.assertIn("15. GPT-6.3 Astra（订阅）", menu)
            event.set_result(result)
            await self.plugin.format_qq_reply(event)
            self.assertEqual(event.get_result().get_plain_text(), menu)
            self.assertIs(event.get_result().use_t2i_, False)

            native = self.event(platform)
            native.message_str = "/provider"
            native.set_extra("handlers_parsed_params", {"provider": {}})
            native.set_result(native.plain_result(menu).use_t2i(True))
            await self.plugin.format_qq_reply(native)
            (part,) = native.get_result().chain
            self.assertIsInstance(part, Plain)
            self.assertEqual(part.text, menu)
            self.assertIs(native.get_result().use_t2i_, False)
        render.assert_not_awaited()

    async def test_advanced_user_page_stays_copyable(self):
        from astrbot.api.message_components import Plain

        event = self.event("qq_official")
        event.role = "admin"
        self.plugin.config["advanced_users"] = [f"test:{i:032X}" for i in range(6)]
        for page in (1, 2):
            event.message_str = f"高级用户列表 {page}"
            event.set_result(await self.plugin.list_advanced_users(event))
            await self.plugin.format_qq_reply(event)
            (part,) = event.get_result().chain
            self.assertIsInstance(part, Plain)
            self.assertLessEqual(len(part.text), 200)
            self.assertIn(f"{(page - 1) * 5:032X}", part.text)

    async def _routed_tool(self, event):
        from astrbot.api import ToolSet
        from astrbot.api.agents import AgentContextWrapper, AstrAgentContext
        from astrbot.api.provider import ProviderRequest
        from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool

        self.addCleanup(event.cleanup_temporary_local_files)
        ctx = self.plugin.context
        ctx.get_config.return_value = {"provider_settings": {"computer_use_runtime": "none"}}
        ctx.send_message = AsyncMock(return_value=True)
        self.plugin.web.proxy = "socks5://127.0.0.1:1080"
        self.plugin.web.fetch = AsyncMock()
        native = SendMessageToUserTool()
        shared = ToolSet(tools=[native])
        req = ProviderRequest(func_tool=shared)
        await self.plugin.filter_command_context(event, req)
        tool = req.func_tool.get_tool(native.name)
        self.assertIs(shared.get_tool(native.name), native)
        self.assertIsInstance(tool, self.entry.DeliveryTool)
        await self.plugin.filter_command_context(event, req)
        self.assertIs(req.func_tool.get_tool(native.name), tool)
        return tool, AgentContextWrapper(context=AstrAgentContext(ctx, event))

    def _photo(self):
        from PIL import Image

        stream = io.BytesIO()
        Image.new("RGB", (500, 250), "blue").save(stream, "PNG")
        return stream.getvalue()

    async def test_delivery_stages_media_once_and_skips_only_unavailable_items(self):
        from types import SimpleNamespace

        event = self.event("qq_official_webhook")
        tool, wrapper = await self._routed_tool(event)
        working = "https://example.org/good"
        forgotten = "https://example.org/bad"
        sample = self._photo()
        both = asyncio.Event()

        async def get(url, limit):
            if url == working:
                await asyncio.wait_for(both.wait(), 1)
                return SimpleNamespace(data=sample)
            both.set()
            raise ConnectionResetError

        self.plugin.web.fetch.side_effect = get
        args = {"messages": [
            {"type": "plain", "text": "长说明" * 100},
            {"type": "image", "url": working},
            {"type": "image", "url": forgotten},
        ]}
        with patch.object(self.plugin.qq_replies, "_render", return_value=[sample]) as render:
            await self.plugin.format_qq_tool(event, tool, args)
            render.assert_not_awaited()
            value = await tool.call(wrapper, **args)
            render.assert_awaited_once()
        self.assertIn("Message sent", value)
        self.assertIn("跳过", value)
        self.assertEqual(len(args["messages"]), 3)
        self.assertEqual(self.plugin.web.fetch.await_count, 2)
        send = self.plugin.context.send_message
        send.assert_awaited_once()
        parts = send.await_args.args[1].chain
        self.assertEqual(len(parts), 2)
        for part in parts:
            self.assertFalse(part.url)
            self.assertEqual(Path(part.path).read_bytes(), sample)
        event.cleanup_temporary_local_files()
        self.assertFalse(any(Path(part.path).exists() for part in parts))

    async def test_delivery_unauthorized_or_all_failed_never_sends_caption(self):
        event = self.event("qq_official_webhook")
        tool, wrapper = await self._routed_tool(event)
        parts = [
            {"type": "plain", "text": "长说明" * 100},
            {"type": "image", "url": "https://example.org/image"},
        ]
        self.assertIn("error:", await tool.call(
            wrapper, session="test:FriendMessage:other", messages=parts
        ))
        self.plugin.web.fetch.assert_not_awaited()
        self.plugin.web.fetch.side_effect = TimeoutError()
        with patch.object(self.plugin.qq_replies, "_render") as render:
            value = await tool.call(wrapper, messages=parts)
            self.assertIn("未发送", value)
            render.assert_not_awaited()
        self.plugin.web.fetch.assert_awaited_once()
        self.plugin.context.send_message.assert_not_awaited()

    async def test_telegram_file_record_video_and_cached_image_are_local(self):
        from types import SimpleNamespace

        event = self.event("telegram")
        tool, wrapper = await self._routed_tool(event)
        cached = "https://example.org/photo"
        photos = importlib.import_module(f"{self.entry.__package__}.qbot.chat.pictures")
        path = await photos.temporary_file(event, self._photo())
        event.set_extra(photos.ORIGINALS, {cached: path})

        async def get(url, limit):
            return SimpleNamespace(url=url, data=b"sample", content_type="application/octet-stream")

        self.plugin.web.fetch.side_effect = get
        plain = {"type": "plain", "text": "x" * 250}
        parts = [plain, {"type": "image", "url": cached}]
        for kind, name in (("file", "demo.pdf"), ("record", "voice.mp3"), ("video", "movie.mp4")):
            parts.append({"type": kind, "url": f"https://example.org/{name}?auth=hidden"})
        self.assertIn("Message sent", await tool.call(wrapper, messages=parts))
        self.assertEqual(self.plugin.web.fetch.await_count, 3)
        chain = self.plugin.context.send_message.await_args.args[1].chain
        self.assertEqual(chain[0].text, plain["text"])
        self.assertEqual(chain[1].path, path)
        self.assertTrue(chain[2].name.endswith("demo.pdf"))
        self.assertNotIn("auth", chain[2].name)
        for file in (chain[2].file_, chain[3].path, chain[4].path):
            self.assertEqual(Path(file).read_bytes(), b"sample")

    async def test_model_url_components_are_staged_on_qq_and_telegram(self):
        from types import SimpleNamespace

        from astrbot.api.message_components import File, Image

        self.plugin.web.proxy = "socks5://127.0.0.1:1080"
        self.plugin.web.fetch = AsyncMock(return_value=SimpleNamespace(
            url="https://example.org/test.png", content_type="image/png", data=self._photo()
        ))
        for platform in ("qq_official", "telegram"):
            event = self.event(
                platform, Image.fromURL("https://example.org/p.png"),
                File(name="test.png", url="https://example.org/test.png")
            )
            self.addCleanup(event.cleanup_temporary_local_files)
            await self.plugin.format_qq_reply(event)
            picture, file = event.get_result().chain
            self.assertTrue(Path(picture.path).is_file())
            self.assertEqual(file.name, "test.png")
            self.assertTrue(Path(file.file_).is_file())
