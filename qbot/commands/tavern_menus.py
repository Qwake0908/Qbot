"""Read-only tavern command tables. Story content and write receipts stay plain."""

from dataclasses import dataclass

from ..menus import TEXT_LIMIT, Group, Menu, Row
from ..tavern.options import GAMEPLAY, MEMORY, MOUNTS, SELECTORS, effective, mounts


@dataclass(frozen=True)
class Page:
    text: str
    lines: list[str]
    start: int
    number: int
    total: int


def _title(session):
    return f"{session.role.display_name or session.role.role_id} · {session.names[session.cid]}"


def _guide(title, context, groups, tip):
    # Keep the same command names and permission filters in both representations.
    lines = ["  ".join(row.usage for row in group.rows) for group in groups if group.rows]
    text = title + "\n" + "\n".join(lines)
    if len(text) > TEXT_LIMIT:
        text = text.replace("  /", " /")
    return Menu(title, context, groups, text, tip)


def tavern_guide(admin, session=None):
    profile = effective(session.role.profile, session.data.options) if session else None
    role = [Row("/角色列表", "可用角色与开场"), Row("/切换角色", "切换角色", "标识 [开场编号]")]
    story = [Row("/剧情", "查看或切换剧情"), Row("/剧情 帮助", "分支、回退与存档")]
    if not session or session.role.profile.memory != "off":
        story.append(Row("/记忆 帮助", "查询、编辑与提炼"))
        if not profile or profile.memory != "off":
            story.append(Row("/记住", "添加并置顶记忆", "内容"))
    writing = []
    for label, key in SELECTORS.items():
        if not profile or getattr(profile, key + "s"):
            current = (getattr(profile, key) or "关闭") if profile else f"查看或切换{label}"
            writing.append(Row("/" + label, current, "[编号]"))
    writing.append(Row("/玩法", profile.mode if profile else "预览或应用玩法"))
    resources = []
    for label, key in MOUNTS.items():
        if not profile:
            resources.append(Row("/" + label, f"查看或调整{label}"))
        elif names := mounts(session.role.profile, key):
            count = f"已启用 {len(mounts(profile, key))}/{len(names)}"
            if key == "books":
                count += " · " + profile.book_mode_label
            resources.append(Row("/" + label, count))
    groups = [
        Group("角色", role),
        Group("剧情", story),
        Group("写作", writing),
        Group("资料", resources),
        Group("本局", [Row("/酒馆详情", "查看当前配置"), Row("/酒馆流式", "流式回复偏好", "[开/关]")]),
    ]
    if admin:
        groups.append(Group("管理", [
            Row("/酒馆诊断", "查看本轮命中情况", "[模块]"),
            Row("/酒馆模拟", "预演提示词注入", "输入"),
            Row("/酒馆体检", "检查角色卡"),
            Row("/酒馆检索", "检索本局资料", "关键词"),
            Row("/酒馆任务", "查看后台任务"),
        ]))
    return _guide(
        "酒馆指令", _title(session) if session else "请先切换酒馆角色",
        groups, "长列表末尾加 第2页　·　文字版 /酒馆 文字",
    )


def story_guide(session):
    story = [
        Row("/剧情", "查看剧情列表"),
        Row("/剧情 新建", "开始新剧情", "名称 [开场]"),
        Row("/剧情 命名", "修改本局名称", "名称"),
        Row("/剧情 切换", "恢复指定剧情", "编号或名称"),
        Row("/剧情 对比", "对比剧情进度", "编号或名称"),
    ]
    if not session.event.get_group_id():
        story.append(Row("/剧情 回放", "最近的对话", "[条数]"))
    tools = [Row("/剧情 变量", "查看或设置变量", "[名称 值]")]
    if session.role.profile.memory != "off":
        tools.append(Row("/剧情 台账", "按类别查看记忆"))
    tools.append(Row("/剧情 整理", "压缩对话历史"))
    return _guide("剧情指令", _title(session), [
        Group("剧情", story),
        Group("分支", [
            Row("/剧情 分支", "另开支线", "名称 [轮数]"),
            Row("/剧情 回退", "保留原局并回退", "[轮数]"),
            Row("/剧情 撤销", "返回上次剧情"),
        ]),
        Group("存档", [
            Row("/剧情 存档", "保存当前进度", "名称"),
            Row("/剧情 存档列表", "查看存档"),
            Row("/剧情 读档", "从存档继续", "名称"),
            Row("/剧情 删除存档", "永久删除存档", "名称 确认"),
        ]),
        Group("本局", tools),
    ], "名称限 1 至 24 个字，不能全为数字。返回 /酒馆")


def memory_guide(session):
    profile = effective(session.role.profile, session.data.options)
    mode = next(k for k, v in MEMORY.items() if v == profile.memory)
    return _guide("记忆指令", f"{mode} · {len(session.data.active_notes())} 条有效记忆", [
        Group("查询", [
            Row("/记忆", "有效记忆列表"),
            Row("/记忆 核心", "已置顶的记忆"),
            Row("/记忆 候选", "等待审核的记忆"),
            Row("/记忆 搜索", "按关键词查找", "词"),
            Row("/记忆 历史", "查看修订记录", "[编号]"),
            Row("/记忆 知识页", "按主题归类"),
        ]),
        Group("写入", [
            Row("/记住", "添加并置顶", "[类型] 内容"),
            Row("/记忆 确认", "接受候选项", "编号"),
            Row("/记忆 更正", "保留修订历史", "编号 内容"),
            Row("/记忆 置顶", "优先提供给模型", "编号"),
            Row("/记忆 取消置顶", "恢复普通优先级", "编号"),
        ]),
        Group("管理", [
            Row("/记忆 归档", "停止使用", "编号"),
            Row("/记忆 恢复", "重新启用", "编号"),
            Row("/记忆 过期", "标记为过期", "编号"),
            Row("/记忆 删除", "删除该条及修订", "编号"),
            Row("/记忆 模式", "关闭/手动/审核/自动", "[模式]"),
            Row("/记忆 提炼", "提取最近的记忆", "[轮数]"),
        ]),
    ], "类型可用事实、经历、关系、计划、目标、线索、场景、推测。")


def is_table(section, args):
    """A trailing 文字 is a format request only on these exact read forms."""
    if section in SELECTORS or section in ("帮助", "详情", "体检", "玩法"):
        return not args
    if section in MOUNTS:
        return not args or args == ["列表"]
    if section == "剧情":
        return not args or args in (["列表"], ["帮助"], ["存档列表"])
    if section == "记忆":
        return not args or args in (["列表"], ["帮助"])
    if section == "诊断":
        return not args or len(args) == 1 and args[0] in (
            "世界书", "素材", "文档", "记忆", "示例", "明细"
        )
    return False


def _choices(s, section, indexes):
    active = effective(s.role.profile, s.data.options)
    command = "/" + section
    if section in SELECTORS:
        key = SELECTORS[section]
        names = list(dict(getattr(s.role.profile, key + "s")))
        selected = getattr(active, key)
        options = [
            Row(f"{command} {n}", names[n-1], state="当前" if names[n-1] == selected else "")
            for n in indexes if n > 0
        ]
        actions = [Row(f"{command} 关闭", f"停用本局{section}")]
        status = _title(s) if any(row.state for row in options) else "当前 " + (selected or "关闭")
    else:
        key = MOUNTS[section]
        names = mounts(s.role.profile, key)
        enabled = set(mounts(active, key))
        options = [
            Row(
                f"{n}. {names[n-1]}", "已启用" if names[n-1] in enabled else "已停用",
                "卡内世界书" if key == "books" and names[n-1] == "card" else "",
            )
            for n in indexes if n > 0
        ]
        actions = [
            Row(f"{command} 开", "启用指定项", "编号"),
            Row(f"{command} 关", "停用指定项", "编号"),
        ]
        status = f"已启用 {len(enabled)}/{len(names)}"
        if key == "books":
            status += " · " + active.book_mode_label
            if s.plugin.permissions.can_manage_tavern(s.event, admin=True):
                actions.append(Row("/酒馆诊断 世界书", "查看上轮命中原因"))
    if not names:
        return [Group("", [Row("/酒馆", f"当前角色暂无可选{section}")])], status
    actions.append(Row(f"{command} 默认", "恢复角色默认值"))
    return [Group("列表", options), Group("操作", actions)], status


def _story_list(s, indexes):
    names = list(s.names.items())
    rows = [
        Row(f"/剧情 切换 {n}", title, state="当前" if cid == s.cid else "")
        for n, (cid, title) in enumerate(names, 1) if n - 1 in indexes
    ]
    return [
        Group("剧情", rows),
        Group("操作", [
            Row("/剧情 新建", "另开剧情", "名称 [开场]"),
            Row("/剧情 分支", "从本局分出支线", "名称 [轮数]"),
            Row("/剧情 存档", "保存进度", "名称"),
            Row("/剧情 存档列表", "查看已有存档"),
            Row("/剧情 帮助", "全部剧情指令"),
        ]),
    ]


_GAMEPLAY_HELP = {
    "轻量陪聊": "简短自然的对话",
    "长篇冒险": "延续目标和线索",
    "群聊推理": "区分发言与线索",
    "电影群像": "交替聚焦人物",
    "默认": "恢复角色设置",
}


def table(s, section, args, page: Page):
    lines = page.lines
    subtitle = _title(s)
    title = section
    indexes = range(page.start, page.start + len(lines))
    tip = "返回 /酒馆"
    if section in (*SELECTORS, *MOUNTS):
        groups, subtitle = _choices(s, section, indexes)
        if section in MOUNTS and any(indexes):
            tip = "省略编号会操作全部项目。返回 /酒馆"
    elif section == "剧情":
        if args == ["存档列表"]:
            title = "存档列表"
            rows = []
            for line in lines:
                name, _, stamp = line.partition(" · ")
                rows.append(Row("/剧情 读档 " + name, stamp))
            groups = [Group("", rows), Group("", [Row("/剧情 存档", "保存当前进度", "名称")])]
            tip = "读档会创建新剧情，原剧情保留。返回 /剧情"
        else:
            title = "剧情列表"
            groups = _story_list(s, indexes)
    elif section == "玩法":
        mode = effective(s.role.profile, s.data.options).mode
        groups = [
            Group("预览", [
                Row(f"/玩法 预览 {name}", _GAMEPLAY_HELP.get(name, name), state="当前" if mode == name else "")
                for name in GAMEPLAY
            ]),
            Group("应用", [Row("/玩法 应用", "应用全部选项", "玩法名")]),
        ]
        tip = "只改一项时，在玩法名后加 示例、稳定前缀 或 自动整理"
    else:
        if len(lines) <= 1 and page.total == 1:
            return page.text
        title = "酒馆" + section
        if section == "诊断" and args:
            title = args[0] + "诊断"
        rows = []
        for line in lines or ["暂无记录。"]:
            key, _, value = line.partition(" ")
            rows.append(Row(key, value.removeprefix("· ")))
        groups = [Group("", rows)]
        if section == "诊断" and not args:
            tip = "按模块查看明细，如 /酒馆诊断 世界书"
    if page.total > 1:
        subtitle += f" · {page.number}/{page.total}"
        number = page.number + 1 if page.number < page.total else page.number - 1
        name = "酒馆" + section if section in ("详情", "体检", "诊断") else section
        command = " ".join([name, *args])
        tip = f"翻页 /{command} 第{number}页　·　返回 /酒馆"
    return Menu(title, subtitle, groups, page.text, tip)
