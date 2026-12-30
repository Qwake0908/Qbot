"""Read a data-only Qbot project archive into a disposable, private staging directory."""

import io
import re
import tempfile
import tomllib
import zipfile
from contextlib import contextmanager
from pathlib import Path

from qbot.roles.access import valid_name
from qbot.roles.files import _directory, _read
from qbot.tavern.cards import MAX_BYTES, CardError
from scripts.card_input import FORMATS, safe_items

_ASSET = re.compile(
    r"tavern/(?:settings\.toml|(?:books|materials)/[a-z][a-z0-9_-]{0,63}\.json|"
    r"(?:presets|scenes)/[a-z][a-z0-9_-]{0,63}\.md|"
    r"documents/(?:[a-z][a-z0-9_-]{0,63}/)?[a-z][a-z0-9_-]{0,63}\.(?:md|txt))"
)


def _portable(path, roles):
    settings = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    custom = settings.get("roles", {})
    if not isinstance(custom, dict) or not custom.keys() <= roles:
        raise CardError("项目资料只能指向包内角色")
    for table in (settings.get("defaults", {}), *custom.values()):
        if (
            not isinstance(table, dict)
            or any(k.endswith("_provider") for k in table)
            or table.get("book_match")
            or table.get("native_persona")
            or table.get("card_instructions")
            or table.get("memory", "manual") not in ("off", "manual")
            or table.get("auto_compact")
            or any(
                not isinstance(x, str) or x.startswith("kb:") for x in table.get("documents", [])
            )
        ):
            raise CardError(
                "项目需要本地授权。提供商、内置库、额外指令及自动写入只能在受信配置指定"
            )


def _unpack(raw, root):
    sources = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for item in safe_items(archive):
            if item.is_dir():
                continue
            name = item.filename
            parts = name.split("/")
            if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise CardError("项目压缩方式不支持")
            dest = root / name
            if len(parts) == 2 and parts[0] == "cards" and dest.suffix.lower() in FORMATS:
                role = dest.stem.removesuffix(".v3").removesuffix(".v2")
                if (
                    not valid_name(role)
                    or role in sources
                    or role == "assistant"
                    or len(sources) >= 32
                    or item.file_size > 32 * MAX_BYTES
                ):
                    raise CardError("项目角色标识冲突、非法或数量体积超限")
                sources[role] = dest
            elif not _ASSET.fullmatch(name) or item.file_size > MAX_BYTES:
                raise CardError("项目包含未批准的文件或超限资料")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(item))
    if not sources:
        raise CardError("项目缺少 cards/ 目录中的角色卡")
    assets = root / "tavern"
    if assets.is_dir():
        _portable(assets / "settings.toml", sources.keys())
        return sources, assets
    return sources, None


@contextmanager
def project(data: Path, file: Path):
    with _directory(file.parent) as folder:
        raw = _read(folder, file.name, 64 * MAX_BYTES, binary=True)
    with tempfile.TemporaryDirectory(dir=data) as staging:
        try:
            inputs = _unpack(raw, Path(staging))
        except CardError:
            raise
        except Exception:
            raise CardError("项目内容受损或缺少依赖文件") from None
        yield inputs
