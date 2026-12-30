"""Authenticated story, preset and memory commands shared by all platforms."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import datetime

from ..menus import TEXT_LIMIT, Menu
from ..roles.store import ConflictError
from ..tavern.memory import (
    LABELS,
    STATUSES,
    StoryError,
    classify,
    forget,
    latest,
    revise,
    similar,
)
from ..tavern.options import MEMORY, MOUNTS, SELECTORS, SWITCHES, configure, effective
from ..tavern.stories import StorySession, history_of, label, number
from ..tavern.vectors import invalidate
from ..tavern.worldbook import visible_messages
from .tavern_menus import Page, is_table, memory_guide, story_guide, table, tavern_guide

_STORY = (
    "列表",
    "新建",
    "命名",
    "切换",
    "分支",
    "回退",
    "存档",
    "存档列表",
    "读档",
    "撤销",
    "回放",
    "对比",
    "变量",
    "整理",
    "删除存档",
    "台账",
)
_TOOLS = ("诊断", "模拟", "体检", "整理", "任务", "重建", "详情", "检索", "评估", "流式")
ALIASES = {
    "剧情",
    "记住",
    "记忆",
    "玩法",
    *SELECTORS,
    *MOUNTS,
    *("剧情" + x for x in _STORY),
    *("酒馆" + x for x in _TOOLS),
}


def _parse(text: str):
    inline = re.fullmatch(r"@记住\s*[:：]\s*(.+)", text.strip(), re.DOTALL)
    if inline:
        return "记住", inline[1].split()
    parts = text.strip().lstrip("/").split()
    if not parts:
        return "帮助", []
    head, args = parts[0], parts[1:]
    if head == "酒馆":
        head, args = (args[0], args[1:]) if args else ("帮助", [])
    elif head.startswith("酒馆"):
        head = head[2:]
    if head.startswith("剧情") and len(head) > 2:
        args = [head[2:], *args]
        head = "剧情"
    if head in _STORY and head != "列表":
        return "剧情", [head, *args]
    return head, args


def _can_page(section, args):
    """A page suffix is literal text in names, notes or any other write."""
    if section in ("剧情", "记忆"):
        if not args:
            return True
        if args[0] in ("核心", "变量"):
            return len(args) == 1
        return args[0] in (
            "列表",
            "存档列表",
            "回放",
            "台账",
            "知识页",
            "候选",
            "历史",
            "搜索",
            "近似",
            "帮助",
        )
    if section in {*SELECTORS, *MOUNTS, "玩法"}:
        return not args or args[0] in ("列表", "搜索", "预览")
    return section in ("帮助", "详情", "诊断", "模拟", "体检", "检索", "评估")


def _page_number(word):
    return word.startswith("第") and word.endswith("页") and word[1:-1].isdecimal()


def _format_args(section, args):
    plain = False
    page = 1
    if args[-1:] == ["文字"]:
        query = args[:-1]
        if query and _page_number(query[-1]):
            query = query[:-1]
        if is_table(section, query):
            args.pop()
            plain = True
    if args and _page_number(args[-1]) and _can_page(section, args[:-1]):
        page = number(args.pop()[1:-1], 99999)
    return plain, page


def _page(lines, page, *, structured=False) -> Page:
    pages = [""]
    for line in lines:
        text = line.strip()
        while text:
            if (
                len(pages[-1]) + min(len(text), 170) + 1 > TEXT_LIMIT - 20
                or structured and pages[-1].count("\n") >= 15
            ):
                pages.append("")
            room = TEXT_LIMIT - 21 - len(pages[-1])
            pages[-1] = (pages[-1] + "\n" + text[:room]).strip()
            text = text[room:]
    if page > len(pages):
        raise StoryError(f"共 {len(pages)} 页。")
    content = pages[page - 1]
    text = (content or "暂无记录。") + (f"\n第{page}/{len(pages)}页" if len(pages) > 1 else "")
    start = sum(p.count("\n") + 1 for p in pages[:page - 1])
    return Page(text, content.splitlines(), start, page, len(pages))


def _args(args, low, high=None):
    if not low <= len(args) <= (high if high is not None else low):
        raise StoryError("参数数量不符，请用 /酒馆 帮助 查看。")


def _note_lines(notes, *, detail=True):
    return [
        f"{n.id}. {n.label}·{STATUSES[n.status]}{'★' if n.pinned else ''} "
        + (n.text if detail else f"第{n.at}条 · {n.source}")
        for n in notes
    ]


async def _memory(s, action, args):
    data, profile = s.data, s.role.profile
    notes = latest(data.notes)
    detail = not s.event.get_group_id()
    if profile.memory == "off":
        raise StoryError("此角色未启用记忆。")
    if action == "模式":
        if args:
            _args(args, 1)
            if args[0] not in MEMORY:
                raise StoryError("可选 关闭、手动、审核、自动。")
            data.options["memory"] = MEMORY[args[0]]
            await s.commit()
        mode = effective(profile, data.options).memory
        return ["本局记忆 · " + next(k for k, v in MEMORY.items() if v == mode)]
    if action == "批量":
        if effective(profile, data.options).memory == "off":
            raise StoryError("本局记忆已关闭。")
        rows = [v.strip() for v in " ".join(args).split("||")]
        if not 1 <= len(rows) <= 50 or not all(rows):
            raise StoryError("用 || 分隔 1 至 50 条记录。")
        count = 0
        for row in rows:
            prefix, sep, text = row.partition(" ")
            kind = LABELS.get(prefix) if sep else None
            if data.remember(kind or classify(row), text if kind else row, s.at):
                count += 1
        await s.commit()
        return [f"已批量添加 {count} 条，跳过重复 {len(rows) - count} 条。"]
    if action in ("记住", "添加") or (action == "核心" and args):
        _args(args, 1, 512)
        if effective(profile, data.options).memory == "off":
            raise StoryError("本局记忆已关闭。")
        kind = LABELS.get(args[0])
        body = " ".join(args[1:] if kind else args).lstrip("：:")
        near = await asyncio.to_thread(similar, notes.values(), body)
        result = data.remember(kind or classify(body), body, s.at, pinned=action != "添加")
        if not result:
            return ["已存在相同记忆，未重复添加。"]
        await s.commit()
        others = [str(n.id) for n in near if n.id != result.id]
        hint = " 近似记录 " + "、".join(others[:5]) if others else ""
        return [
            f"已记住 #{result.id} · {result.label}{' · 已置顶' if result.pinned else ''}。{hint}"
        ]
    if action in ("列表", "核心", "候选", "历史", "搜索", "近似"):
        values = list(reversed(notes.values()))
        if action == "候选":
            values = [n for n in values if n.status == "candidate"]
        elif action == "历史":
            values = list(reversed(data.notes))
            if args:
                _args(args, 1)
                values = [n for n in values if n.id == number(args[0])]
            return [
                f"#{n.id} v{n.version} · {n.source} · 第{n.at}条 · {STATUSES[n.status]}"
                + (" " + n.text if detail else "")
                for n in values
            ]
        elif action == "近似":
            _args(args, 1, 512)
            values = await asyncio.to_thread(similar, values, " ".join(args))
        else:
            values = [n for n in values if n.active and (action != "核心" or n.pinned)]
            if action == "搜索":
                _args(args, 1, 256)
                term = " ".join(args).casefold()
                values = [n for n in values if term in n.text.casefold()]
        return _note_lines(values, detail=detail)
    if action in ("知识页", "台账"):
        rows = []
        for group, kinds in [
            ("当前目标与计划", ("goal", "plan")),
            ("已知事实与关系", ("fact", "relationship")),
            ("经历与地点", ("episode", "scene")),
            ("未解线索与推测", ("clue", "interpretation")),
        ]:
            items = sorted(
                (n for n in notes.values() if n.active and n.kind in kinds), key=lambda n: n.at
            )
            if items:
                rows.append(group)
                rows.extend(
                    f"#{n.id} {n.label} · {n.source}" + (" " + n.text if detail else "")
                    for n in items
                )
        return rows
    if action == "清空":
        if args != ["确认"]:
            raise StoryError("将清除本局全部记忆和修订。独立存档保留。请用 /记忆 清空 确认。")
        data.notes.clear()
        data.reflected = s.at
    elif action == "更正":
        _args(args, 2, 514)
        uid, body = number(args[0]), args[1:]
        kind = LABELS.get(body[0])
        changes = {
            "text": " ".join(body[1:] if kind else body),
            "status": "confirmed",
            "source": "手动",
        }
        if kind:
            changes["kind"] = kind
        revise(data.notes, uid, s.at, **changes)
    elif action in ("确认", "置顶", "取消置顶", "归档", "恢复", "删除", "过期", "替代"):
        _args(args, 1)
        uid = number(args[0])
        if action == "删除":
            forget(data.notes, uid)
        elif action in ("置顶", "取消置顶"):
            revise(data.notes, uid, s.at, pinned=action == "置顶")
        else:
            status = {"归档": "archived", "过期": "expired", "替代": "superseded"}.get(
                action, "confirmed"
            )
            revise(data.notes, uid, s.at, status=status)
    else:
        raise StoryError("请用 /记忆 帮助 查看操作。")
    if action in ("清空", "删除", "更正", "替代", "过期", "归档"):
        await s.authorize()
        await asyncio.to_thread(invalidate, s.plugin.data_dir, s.scope.story)
    await s.commit()
    return [f"本局记忆已{action}。"]


async def _story(s, action, args):
    if action == "列表":
        return [
            f"{i}. {'当前 · ' if cid == s.cid else ''}{title}"
            for i, (cid, title) in enumerate(s.names.items(), 1)
        ]
    if action == "新建":
        _args(args, 1, 2)
        return [await s.new(*args)]
    if action == "命名":
        _args(args, 1)
        return [await s.rename(args[0])]
    if action == "切换":
        _args(args, 1)
        return [await s.change(target=s.find(args[0]))]
    if action == "分支":
        _args(args, 1, 2)
        return [await s.branch(args[0], number(args[1]) if len(args) == 2 else 0)]
    if action == "回退":
        _args(args, 0, 1)
        return [await s.branch("", number(args[0]) if args else 1)]
    if action == "存档":
        _args(args, 1)
        return [await s.save(args[0])]
    if action == "读档":
        _args(args, 1)
        return [await s.restore(args[0])]
    if action == "存档列表":
        rows = await asyncio.to_thread(s.store.saves, s.scope)
        return [
            f"{name} · {datetime.fromtimestamp(stamp).strftime('%m-%d %H:%M')}"
            for name, stamp in rows
        ]
    if action == "删除存档":
        if len(args) != 2 or args[1] != "确认":
            raise StoryError("请用 /剧情 删除存档 名称 确认。")
        await s.authorize()
        await asyncio.to_thread(s.store.delete, s.scope, label(args[0]), s.receipt)
        return ["已删除该存档。"]
    if action == "撤销":
        return [await s.undo()]
    if action == "整理":
        return [await s.compress()]
    if action == "台账":
        return await _memory(s, action, args)
    if action == "变量":
        if not args:
            return [f"{name} = {value}" for name, value in s.data.variables().items()]
        _args(args, 2, 96)
        if args[0] == "删除":
            _args(args, 2)
            s.data.set_variable(s.at, args[1], "")
        else:
            s.data.set_variable(s.at, args[0], " ".join(args[1:]))
        await s.commit()
        return ["已更新本局变量。"]
    if action == "回放":
        if s.event.get_group_id():
            raise StoryError("回放仅在当前私聊可用。")
        _args(args, 0, 1)
        count = number(args[0], 50) if args else 6
        return [
            ("用户" if role == "user" else "角色") + " · " + text
            for role, text in visible_messages(s.history)[-count:]
        ]
    if action == "对比":
        _args(args, 1)
        other = history_of(await s.conversation(s.find(args[0])))
        left, right = visible_messages(s.history), visible_messages(other)
        shared = 0
        for a, b in zip(left, right, strict=False):
            if a != b:
                break
            shared += 1
        return [
            f"相同前缀 {shared} 条。本局另有 {len(left) - shared} 条，对照局另有 {len(right) - shared} 条。"
        ]
    raise StoryError("请用 /剧情 列表、新建、切换、分支、回退、存档、读档、撤销、变量或整理。")


async def _handle(s, section, args):
    if section == "剧情":
        return await _story(s, args[0] if args else "列表", args[1:])
    if section == "记住":
        return await _memory(s, "记住", args)
    if section == "记忆" and args[:1] != ["提炼"]:
        return await _memory(s, args[0] if args else "列表", args[1:])
    if section in {*SELECTORS, *MOUNTS, *SWITCHES, "玩法"} and args[:1] != ["搜索"]:
        rows, changed = configure(s.role.profile, s.data.options, section, args)
        if changed:
            await s.commit()
        return rows
    if section == "流式":
        if args:
            if args == ["默认"]:
                s.data.options.pop("streaming", None)
            elif args in (["开"], ["关"]):
                s.data.options["streaming"] = args == ["开"]
            else:
                raise StoryError("请用 /酒馆流式 开、关或默认。")
            await s.commit()
        value = {True: "开启", False: "关闭", None: "跟随宿主"}[s.data.options.get("streaming")]
        return [f"本局流式偏好 · {value}。实际显示取决于平台和消息策略。"]
    if section == "详情":
        profile = effective(s.role.profile, s.data.options)
        return [
            f"角色 {s.role.role_id}",
            f"剧情 {s.names[s.cid]} · {s.at} 条",
            f"预设 {profile.preset or '关'}",
            f"风格 {profile.style or '关'}",
            f"场景 {profile.scene or '关'}",
            f"玩法 {profile.mode}",
            f"世界书 {int(profile.embedded) + len(profile.books)} · 匹配设置 {profile.book_mode_label}",
            f"写作素材 {len(profile.materials)}",
            f"文档 {len(profile.documents)} · 内置库引用 {len(profile.native)}",
            f"已确认记忆 {len(s.data.active_notes())} · 本局变量 {len(s.data.variables())}",
        ]
    return await s.plugin.tavern.tools(s, section, args)


def _guard(session, menu):
    # The pending reply is keyed by a weak event reference. Do not retain the session.
    plugin, role, cid = session.plugin, session.role, session.cid
    admin = session.admin_required

    async def check(event):
        async with plugin.roles.lock(event):
            current = StorySession(plugin, event, role)
            current.admin_required = admin
            await current.check()
            if not await plugin.chats.current(event, role, cid):
                raise PermissionError

    return replace(menu, check=check)


async def _session_reply(session, section, args, page):
    if args == ["帮助"] and section in ("剧情", "记忆"):
        if page > 1:
            raise StoryError("共 1 页。")
        if section == "记忆" and session.role.profile.memory == "off":
            return "此角色未启用记忆。"
        return story_guide(session) if section == "剧情" else memory_guide(session)

    display = is_table(section, args)
    rows = await _handle(session, section, args)
    if section == "剧情" and args[:1] == ["新建"]:
        return rows[0]
    if display and section == "记忆" and not rows and page == 1:
        return replace(memory_guide(session), text="暂无记录。用 /记忆 帮助 查看操作。")
    output = _page(rows, page, structured=display and section != "记忆")
    # Long entries can span text pages. Only complete records map to option numbers.
    if not display or section == "记忆" or any(len(row) > 170 or "\n" in row for row in rows):
        return output.text
    return table(session, section, args, output)


async def handle_tavern(event, plugin):
    try:
        if not plugin.permissions.can_manage_tavern(event):
            return "群聊仅管理员可管理酒馆，私聊需要高级用户或管理员权限。"
        section, args = _parse(event.get_message_str())
        if section == "文字" and not args:
            section, args = "帮助", ["文字"]
        plain, page = _format_args(section, args)
        async with plugin.roles.lock(event):
            role = await plugin._persona(event)
            if section == "帮助":
                if page > 1:
                    raise StoryError("共 1 页。")
                session = None
                if role and role.tavern:
                    try:
                        session = await StorySession(plugin, event, role).open()
                    except StoryError:
                        # The guide remains available without a bound story.
                        pass
                reply = tavern_guide(plugin.permissions.can_manage_tavern(event, admin=True), session)
            else:
                session = await StorySession(plugin, event, role).open()
                reply = await _session_reply(session, section, args, page)
            if session:
                await session.check()
            if not isinstance(reply, Menu):
                return reply
            if plain:
                return reply.text
            return _guard(session, reply) if session else reply
    except StoryError as exc:
        return str(exc)
    except PermissionError:
        return "会话或权限已变化，请重新确认当前角色。"
    except ConflictError:
        return "剧情已更新，请重新读取后再操作。"
    except Exception as exc:
        plugin.logger.error("Qbot 酒馆指令失败（%s）。", type(exc).__name__)
        return "无法确认酒馆操作结果，请检查当前剧情和本地配置。"
