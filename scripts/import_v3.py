"""将角色卡规范化为 V3 并增量导入私有库。默认预览，--apply 才安装。"""

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(REPO))

from qbot.roles.access import Rule, valid_name  # noqa: E402
from qbot.roles.persona import _directory, read_access, resolve_role  # noqa: E402
from qbot.tavern.cards import FILENAME, SPEC, CardError, parse_card  # noqa: E402
from qbot.tavern.library import copy_assets  # noqa: E402
from scripts.card_input import FORMATS, read_input  # noqa: E402
from scripts.install_roles import digest, snapshot, staged_library  # noqa: E402
from scripts.project_input import project  # noqa: E402


def _input(arg: str) -> tuple[str, Path]:
    name, sep, filename = arg.partition("=")
    path = Path(filename if sep else arg)
    role_id = name if sep else path.stem.removesuffix(".v3").removesuffix(".v2")
    if not valid_name(role_id) or path.suffix.lower() not in FORMATS:
        raise CardError("需要受支持的 [角色标识=]卡片文件，标识须为小写英文字母开头的安全名称")
    if role_id == "assistant" or (REPO / "roles" / role_id).exists():
        raise CardError("标识与内置角色冲突，请另选标识")
    return role_id, path


def _scope(rule: Rule | None) -> str:
    """Preview effective access without revealing account or group identifiers."""
    if not rule or not rule.enabled:
        return "未启用"
    platforms = "、".join(sorted(rule.platforms))
    if rule.visibility == "public":
        return f"{platforms} 全部会话"
    if rule.visibility == "private":
        extra = f"及 {len(rule.users)} 个指定私聊" if rule.users else ""
        return f"{platforms} 管理员私聊{extra}"
    return f"{platforms} 指定私聊 {len(rule.users)} 个、群 {len(rule.groups)} 个"


def _import_one(stage: Path, role_id: str, path: Path, replace: bool, *, keep=False) -> bool:
    raw, source = read_input(path, role_id)
    card = parse_card(raw, advanced=True)
    target = stage / "roles" / role_id
    dest = target / FILENAME
    with _directory(stage) as folder:
        rules = read_access(folder)
    scope = _scope(rules.get(role_id))
    if target.exists():
        if keep and (not dest.is_file() or (not replace and dest.read_bytes() != raw)):
            print(f"冲突 {role_id} · 保留本地")
            return False
        if not dest.is_file():
            raise CardError("与 Markdown 角色同名，请另选标识")
        changed = dest.read_bytes() != raw
        if changed and not replace:
            raise CardError("已有同名 V3 角色，更新原卡请使用 --replace，另存请指定不同标识")
        action = "更新" if changed else "相同"
    else:
        target.mkdir(parents=True)
        (target / "role.toml").write_text(
            f'id = "{role_id}"\nformat = "{SPEC}"\n\n[tools]\nenable = []\n',
            encoding="utf-8",
        )
        action = "新增"
        if role_id not in rules:
            scope = "QQ、Telegram 管理员私聊"
            with (stage / "access.toml").open("a", encoding="utf-8") as access:
                access.write(
                    f'\n[roles.{role_id}]\nenabled = true\nvisibility = "private"\n'
                    'platforms = ["qq", "telegram"]\n'
                )
    dest.write_bytes(raw)
    # Go through the same schema, policy and file checks as the live loader.
    resolve_role(stage.parent, role_id)
    examples = card.examples.count("<START>") or int(bool(card.examples))
    print(
        f"{action} {role_id} · {source} · {scope} · 开场 {len(card.greetings)} · "
        f"示例段 {examples} · 世界书 {len(card.entries)} · "
        f"次级条件 {sum(bool(row.secondary) for row in card.entries)} · "
        f"持续 {sum(bool(row.sticky) for row in card.entries)}"
    )
    for warning in card.warnings:
        print(f"  提示 {warning}")
    return True


def import_cards(
    data: Path, inputs: list[str], *, apply=False, replace=False, tavern: Path | None = None
):
    if not inputs and not tavern:
        raise CardError("请提供角色卡或 --tavern 资料目录")
    if data.resolve().is_relative_to(REPO) or data.is_symlink():
        raise CardError("插件数据目录必须位于仓库外，且不能是符号链接")
    existing = data / "library"
    with staged_library(data, apply) as stage:
        if existing.exists():
            snapshot(existing, stage, include_assets=tavern is None)
        elif (data / "active.toml").exists():
            raise CardError("请先将旧版 active.toml 的人设迁移到角色库")
        seen = set()
        for arg in inputs:
            role_id, path = _input(arg)
            if role_id in seen:
                raise CardError("同一批次含重复角色标识")
            seen.add(role_id)
            try:
                _import_one(stage, role_id, path, replace)
            except CardError as exc:
                raise CardError(f"{role_id} · {exc}") from None
        if tavern:
            v3 = {p.parent.name for p in (stage / "roles").glob("*/" + FILENAME)}
            if not v3:
                raise CardError("没有可挂载资料的 V3 角色")
            with _directory(tavern) as folder:
                copy_assets(folder, stage / "tavern", v3)
            for role_id in sorted(v3):
                profile = resolve_role(stage.parent, role_id).profile
                print(
                    f"资料 {role_id} · 预设 {len(profile.presets)} · 独立世界书 {len(profile.books)} · "
                    f"写作素材 {len(profile.materials)} · 文档 {len(profile.documents)} · "
                    f"待核对的内置知识库引用 {len(profile.native)}"
                )
        resolve_role(stage.parent)


def import_project(data: Path, archive: Path, *, apply=False, replace_ids=(), aliases=()):
    if data.resolve().is_relative_to(REPO) or data.is_symlink():
        raise CardError("插件数据目录必须位于仓库外")
    with project(data, archive) as (sources, assets):
        mapping = {}
        for pair in aliases:
            old, _, new = pair.partition("=")
            if old not in sources or old in mapping or not valid_name(new):
                raise CardError("另存参数应为 包内标识=新标识")
            mapping[old] = new
        if set(replace_ids) - sources.keys() or set(replace_ids) & mapping.keys():
            raise CardError("请核对项目覆盖与另存的标识")
        with staged_library(data, apply) as stage:
            existing = data / "library"
            if existing.exists():
                snapshot(existing, stage)
            elif (data / "active.toml").exists():
                raise CardError("请先迁移旧版资料")
            seen = set()
            skipped = False
            for old, path in sorted(sources.items()):
                role_id, _ = _input(f"{mapping.get(old, old)}={path}")
                if role_id in seen:
                    raise CardError("项目内存在重复的目标标识")
                seen.add(role_id)
                if not _import_one(stage, role_id, path, old in replace_ids, keep=True):
                    skipped = True
            if assets:
                checked = stage.parent / "checked"
                try:
                    with _directory(assets) as folder:
                        copy_assets(folder, checked, set(sources))
                except FileNotFoundError:
                    raise CardError("缺失外部依赖，请补全项目声明的文件") from None
                target = stage / "tavern"
                unrelated = {p.parent.name for p in (stage / "roles").glob("*/" + FILENAME)} - seen
                if target.exists() and digest(target) == digest(checked):
                    print("相同 · 酒馆资料")
                elif skipped or mapping or target.exists() or unrelated:
                    print("冲突 · 保留本地资料。请在受信目录合并后单独使用 --tavern")
                else:
                    checked.rename(target)
                    print("新增 · 酒馆资料")
            for role_id in seen:
                resolve_role(stage.parent, role_id)
            resolve_role(stage.parent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin_data", type=Path, help="现有的插件数据目录")
    parser.add_argument("cards", nargs="*", metavar="[id=]file", help="、".join(sorted(FORMATS)))
    parser.add_argument(
        "--tavern", type=Path, help="用本地受信的资料目录整体替换酒馆配置与挂载资料"
    )
    parser.add_argument("--project", type=Path, help="本地 Qbot 资料 ZIP，冲突时保留原库")
    parser.add_argument(
        "--project-replace", action="append", default=[], metavar="id", help="覆盖项目中的指定卡"
    )
    parser.add_argument(
        "--project-as", action="append", default=[], metavar="id=new", help="另存指定卡"
    )
    parser.add_argument("--apply", action="store_true", help="安装已验证的整批角色")
    parser.add_argument("--replace", action="store_true", help="允许更新同名 V3 卡，保留权限和对话")
    args = parser.parse_args()
    try:
        if args.project:
            if args.tavern or args.cards or args.replace:
                raise CardError("项目请单独导入，覆盖需逐项使用 --project-replace")
            import_project(
                args.plugin_data,
                args.project,
                apply=args.apply,
                replace_ids=args.project_replace,
                aliases=args.project_as,
            )
        else:
            if args.project_replace or args.project_as:
                raise CardError("缺少 --project")
            import_cards(
                args.plugin_data,
                args.cards,
                apply=args.apply,
                replace=args.replace,
                tavern=args.tavern,
            )
    except CardError as exc:
        sys.exit(f"未导入。{exc}")
    except (OSError, ValueError, RecursionError, AttributeError):
        sys.exit("未导入。请检查卡片文件、链接、目录权限和现有角色库的完整性。")
