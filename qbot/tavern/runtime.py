"""Bridge a single validated native turn to the portable card runtime."""

import asyncio
from collections import OrderedDict
from dataclasses import replace
from weakref import WeakKeyDictionary

from ..roles.conversations import _receipt, speaker, story_scope
from ..roles.persona import resolve_role
from .book_vectors import score_books
from .cards import MAX_BYTES, native_fields
from .conditions import valid_variable
from .diagnostics import Trace, lint
from .jobs import Jobs
from .journal import Journal, digest
from .memory import StoryError
from .options import effective
from .prompt import compose, retrieve
from .reflection import collect, direction
from .retrieval import materials, memories, rank
from .stories import StorySession, history_of, label, number
from .worldbook import visible_messages


async def _native_card(context, event, card, persona_id, trace):
    if not persona_id:
        return card
    if event.get_extra("_trace_persona_id") == persona_id:
        trace.warnings.append("原生人格已由宿主注入，跳过重复设置。")
        return card
    async with asyncio.timeout(5):
        native = await context.persona_manager.get_persona(persona_id)
    if native.persona_id != persona_id:
        raise PermissionError
    fields = native_fields(
        {
            "persona_id": native.persona_id,
            "system_prompt": native.system_prompt,
            "begin_dialogs": native.begin_dialogs,
        }
    )
    text = fields["description"]
    if (
        not isinstance(text, str)
        or not text.strip()
        or "\0" in text
        or len((text + fields["mes_example"]).encode()) > MAX_BYTES
    ):
        raise ValueError("Invalid native persona")
    return replace(
        card,
        description="\n\n".join(filter(None, (card.description, text.strip()))),
        examples="\n".join(filter(None, (card.examples, fields["mes_example"]))),
    )


class Tavern:
    def __init__(self, plugin):
        self.plugin = plugin
        self.traces = OrderedDict()
        self.pending = WeakKeyDictionary()
        self.plans = WeakKeyDictionary()
        self.jobs = Jobs()

    async def before_history(self, event, role):
        if not role or not role.tavern or getattr(event, "source", None) is not None:
            return
        cid = self.plugin.chats.prepared(event)
        scope = story_scope(event, role, cid)
        store = Journal(self.plugin.data_dir)
        data = await asyncio.to_thread(store.read, scope)
        if data.has_timeline():
            conv = await self.plugin.context.conversations.get_conversation(
                event.unified_msg_origin, cid
            )
            if not conv or conv.user_id != event.unified_msg_origin or conv.cid != cid:
                raise PermissionError
            if not history_of(conv):
                data.reset_context()
                await asyncio.to_thread(store.commit, scope, data)
                self.traces.pop(scope.story, None)
        streaming = data.options.get("streaming")
        if type(streaming) is bool:
            event.set_extra("enable_streaming", streaming)
        profile = effective(role.profile, data.options)
        if profile.auto_compact:
            if profile.budgets.summary < 64:
                event.set_extra("_qbot_compaction", "摘要预算低于 64，已跳过自动整理。")
                return
            session = await StorySession(self.plugin, event, role, command=False).open()
            result = await session.compress(automatic=True)
            if result:
                event.set_extra("_qbot_compaction", result.partition("，保留最近")[0])

    async def prepare(self, event, role, req):
        self.pending.pop(event, None)
        plugin = self.plugin
        conversation = req.conversation
        cid = conversation.cid
        scope = story_scope(event, role, cid)
        store = Journal(plugin.data_dir)
        audience = plugin.permissions.audience(event)
        trace = Trace(role=role.role_id, group=bool(event.get_group_id()))
        if scope.story in self.traces:
            trace.book_timers = self.traces[scope.story].book_timers.copy()
        notice = event.get_extra("_qbot_compaction")
        if notice:
            trace.warnings.append(notice)
        data = await asyncio.to_thread(store.read, scope)
        profile = effective(role.profile, data.options)
        prompt = req.prompt or ""
        history = history_of(conversation)
        signature = (
            role,
            scope,
            data.revision,
            prompt,
            conversation.history,
            speaker(event),
            event.get_extra("_trace_persona_id"),
        )

        async def authorize():
            current = await asyncio.to_thread(
                resolve_role,
                plugin.data_dir,
                await plugin.roles.selected(event),
                audience=audience,
                strict=True,
            )
            if (
                current != role
                or audience != plugin.permissions.audience(event)
                or scope != story_scope(event, role, cid)
                or not await plugin.chats.matches(event, role, conversation)
                or not await plugin.chats.current(event, role, cid)
                or (await asyncio.to_thread(store.read, scope)).revision != data.revision
            ):
                raise PermissionError
            plugin._check_provider(current)

        # A retry of the same turn may reuse its auxiliary results, never its authorization.
        previous = self.plans.pop(event, None)
        if previous and previous[0] == signature:
            await authorize()
            plan = previous[1]
        else:
            plan = await self._build(
                event, role, profile, data, history, prompt, scope, trace, authorize
            )
            await authorize()
        self.plans[event] = signature, plan
        plan.apply(req)
        self.traces[scope.story] = plan.trace
        self.traces.move_to_end(scope.story)
        if len(self.traces) > 128:
            self.traces.popitem(last=False)
        if profile.memory in ("review", "auto") and getattr(event, "source", None) is None:
            self.pending[event] = (role, scope, cid, len(visible_messages(history)))
        return plan.prompt

    async def _build(self, event, role, profile, data, history, prompt, scope, trace, authorize):
        plugin = self.plugin
        if profile.native_persona:
            await authorize()
        card = await _native_card(plugin.context, event, role.tavern, profile.native_persona, trace)
        query_cache = {}
        hits = await retrieve(
            plugin.context,
            plugin.data_dir,
            role.role_id,
            scope,
            profile,
            data,
            prompt,
            trace,
            authorize=authorize,
            write_lock=plugin.roles.lock(event),
            query_cache=query_cache,
        )
        hits["世界书"] = await score_books(
            plugin,
            role,
            profile,
            data,
            history,
            prompt,
            trace,
            authorize,
            plugin.roles.lock(event),
            query_cache=query_cache,
        )
        if profile.decision_provider and prompt:
            await authorize()
            try:
                hits["focus"] = await direction(plugin.context, profile.decision_provider, prompt)
            except Exception:
                trace.warnings.append("叙述决策不可用，按原预设继续。")
        return await asyncio.to_thread(
            compose, card, profile, data, history, prompt, speaker(event), trace, hits
        )

    async def finish(self, event, run_context, response):
        self.plans.pop(event, None)
        record = self.pending.pop(event, None)
        if (
            not record
            or run_context.run_end_reason != "completed"
            or run_context.run_error
            or not response
            or getattr(response, "role", "") == "err"
            or not getattr(response, "completion_text", "").strip()
        ):
            return
        role, scope, cid, old_size = record
        try:
            async with self.plugin.roles.lock(event):
                if not await self.plugin.chats.current(event, role, cid):
                    return
                s = await StorySession(self.plugin, event, role, command=False).open()
                if s.scope != scope or len(visible_messages(s.history)) <= old_size:
                    return
                profile = effective(role.profile, s.data.options)
                if profile.memory not in ("review", "auto"):
                    return
                before = s.data.reflected
            # Never hold the conversation lock while waiting for an extraction model.
            # The optimistic commit checks both the native history and the note revision.
            _, method = await collect(
                profile, s.data, s.history, self.plugin.context, authorize=s.authorize
            )
            async with self.plugin.roles.lock(event):
                if method.startswith("提炼模型不可用") and scope.story in self.traces:
                    self.traces[scope.story].warnings.append(method)
                if s.data.reflected != before:
                    receipt = _receipt(event)
                    s.receipt = digest("reflection", cid, receipt) if receipt else ""
                    await s.commit()
        except Exception as exc:
            self.plugin.logger.warning("Qbot 未完成本轮记忆提炼（%s）。", type(exc).__name__)

    async def simulate(self, s, args):
        variables = {}
        while args and args[0].startswith("[") and args[0].endswith("]"):
            name, sep, value = args.pop(0)[1:-1].partition("=")
            if not sep or not valid_variable(name, value) or len(variables) >= 64:
                raise StoryError("模拟变量格式为 [名称=值]。")
            variables[name] = value
        prompt = " ".join(args)
        if not 1 <= len(prompt) <= 2048:
            raise StoryError("请提供 1 至 2048 个字符的模拟输入。")
        profile = effective(s.role.profile, s.data.options)
        trace = Trace(simulation=True, role=s.role.role_id, group=bool(s.event.get_group_id()))
        scores = await score_books(
            self.plugin, s.role, profile, s.data, s.history, prompt, trace, s.authorize, None
        )
        if profile.native_persona:
            trace.warnings.append("模拟跳过原生人格查询。")
        hits = await retrieve(
            self.plugin.context,
            self.plugin.data_dir,
            s.role.role_id,
            s.scope,
            profile,
            s.data,
            prompt,
            trace,
        )
        hits["世界书"] = scores
        await asyncio.to_thread(
            compose,
            s.role.tavern,
            profile,
            s.data,
            s.history,
            prompt,
            speaker(s.event),
            trace,
            hits,
            variables,
        )
        return trace

    async def tools(self, s, section, args):
        profile = effective(s.role.profile, s.data.options)
        if section == "记忆" and args[:1] == ["提炼"]:
            if profile.memory == "off":
                raise StoryError("记忆已关闭。")
            count = number(args[1], 100) if len(args) == 2 else 8
            added, method = await collect(
                profile,
                s.data,
                s.history,
                self.plugin.context,
                count=count,
                manual=True,
                authorize=s.authorize,
            )
            if not method:
                return ["未找到可提炼的完整对话。"]
            await s.commit()
            return [f"{method} · 新增 {added} 条。"]
        if not self.plugin.permissions.can_manage_tavern(s.event, admin=True):
            raise PermissionError
        s.admin_required = True
        if section in ("任务", "重建"):
            return await self.jobs.command(s, ["重建"] if section == "重建" else args)
        if section == "诊断":
            trace = self.traces.get(s.scope.story)
            if not trace:
                return ["本局暂时没有注入记录。"]
            return trace.lines(args[0] if args else "")
        if section == "模拟":
            detail = (
                args.pop(0)
                if args and args[0] in ("世界书", "素材", "记忆", "文档", "示例", "明细")
                else ""
            )
            trace = await self.simulate(s, args)
            return trace.lines(detail) if detail else trace.lines() + trace.lines("明细")
        if section == "体检":
            return await asyncio.to_thread(lint, s.role.tavern, profile)
        if section in ("文档", "素材") and args[:1] == ["搜索"]:
            return await self.search(s, profile, section, args[1:])
        if section == "检索":
            return await self.search(s, profile, None, args)
        if section == "评估":
            if len(args) < 2:
                raise StoryError("请用 /酒馆评估 存档名 检索文本。")
            before = await asyncio.to_thread(s.store.load, s.scope, label(args[0]))
            query = " ".join(args[1:])[:1024]
            results = []
            for data in (before.data, s.data):
                hits = await asyncio.to_thread(rank, memories(profile, data), query)
                results.append([x.item for x in hits[:6]])
            old, new = results

            def ids(items):
                return "、".join("#" + x.key for x in items) or "无"

            return [
                "本地词面与时间检索 · 前 6 条",
                "存档 " + ids(old),
                "当前 " + ids(new),
                "新增或修改 " + ids(x for x in new if x not in old),
                "离开结果 " + ids(x for x in old if x not in new),
            ]
        raise StoryError("未知操作。请用 /酒馆 查看帮助。")

    async def search(self, s, profile, section, args):
        query = " ".join(args)
        if not 1 <= len(query) <= 1024:
            raise StoryError("请提供 1 至 1024 个字符的检索文本。")
        trace = Trace()
        if section == "素材":
            rows = {"素材": (await asyncio.to_thread(materials, profile, query))[0]}
        else:
            rows = await retrieve(
                self.plugin.context,
                self.plugin.data_dir,
                s.role.role_id,
                s.scope,
                profile,
                s.data,
                query,
                trace,
                authorize=s.authorize,
                only=section,
                budgeted=False,
            )
        await s.authorize()
        if not self.plugin.permissions.can_manage_tavern(s.event, admin=True):
            raise PermissionError
        result = list(trace.warnings)
        for kind, hits in rows.items():
            result.append(f"{kind} · 命中 {len(hits)}")
            for hit in hits[:5]:
                line = f"{hit.item.key} · {hit.reason}"
                if not s.event.get_group_id():
                    line += " " + " ".join(hit.item.text.split())[:108]
                result.append(line)
        return result
