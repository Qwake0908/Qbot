"""向 Qbot 的私有角色库增量导入 V3 JSON。默认预览，--apply 才安装。"""

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(REPO))

from qbot.roles.access import Rule, valid_name  # noqa: E402
from qbot.roles.persona import _directory, _read, read_access, resolve_role  # noqa: E402
from qbot.tavern.cards import FILENAME, MAX_BYTES, SPEC, CardError, parse_card  # noqa: E402
from scripts.install_roles import snapshot, staged_library  # noqa: E402


def _input(arg: str) -> tuple[str, Path]:
    name, sep, filename = arg.partition("=")
    path = Path(filename if sep else arg)
    role_id = name if sep else path.stem.removesuffix(".v3")
    if not valid_name(role_id) or path.suffix.lower() != ".json":
        raise CardError("请提供 [角色标识=]卡片.json，标识须为小写英文字母开头的安全名称")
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


def _import_one(stage: Path, role_id: str, path: Path, replace: bool) -> None:
    with _directory(path.parent) as parent:
        raw = _read(parent, path.name, MAX_BYTES)
    card = parse_card(raw)
    target = stage / "roles" / role_id
    dest = target / FILENAME
    with _directory(stage) as folder:
        rules = read_access(folder)
    scope = _scope(rules.get(role_id))
    if target.exists():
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
        f"{action} {role_id} · V3 · {scope} · 开场 {len(card.greetings)} · "
        f"示例段 {examples} · 世界书 {len(card.entries)} · "
        f"次级条件 {sum(bool(row.secondary) for row in card.entries)} · "
        f"持续 {sum(bool(row.sticky) for row in card.entries)}"
    )
    for warning in card.warnings:
        print(f"  提示 {warning}")


def import_cards(data: Path, inputs: list[str], *, apply=False, replace=False):
    if data.resolve().is_relative_to(REPO) or data.is_symlink():
        raise CardError("插件数据目录必须位于仓库外，且不能是符号链接")
    existing = data / "library"
    with staged_library(data, apply) as stage:
        if existing.exists():
            snapshot(existing, stage)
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
        resolve_role(stage.parent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin_data", type=Path, help="现有的插件数据目录")
    parser.add_argument("cards", nargs="+", metavar="[id=]card.json")
    parser.add_argument("--apply", action="store_true", help="安装已验证的整批角色")
    parser.add_argument("--replace", action="store_true", help="允许更新同名 V3 卡，保留权限和对话")
    args = parser.parse_args()
    try:
        import_cards(args.plugin_data, args.cards, apply=args.apply, replace=args.replace)
    except CardError as exc:
        sys.exit(f"未导入。{exc}")
    except (OSError, ValueError, RecursionError, AttributeError):
        sys.exit("未导入。请检查 JSON 文件、链接、目录权限和现有角色库的完整性。")
