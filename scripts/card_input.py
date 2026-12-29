"""Offline adapters. Only validated JSON ever reaches the running plugin."""

import base64
import binascii
import io
import json
import re
import stat
import zipfile
import zlib
from pathlib import Path

from qbot.roles.files import _directory, _read
from qbot.tavern.cards import MAX_BYTES, SPEC, CardError, json_object, native_fields

_IMAGES = {".png", ".apng", ".webp", ".jpg", ".jpeg"}
_TEXT = {".md", ".txt", ".wpp", ".yaml", ".yml"}
FORMATS = _IMAGES | _TEXT | {".json", ".charx"}
_MAX_CONTAINER = 32 * MAX_BYTES
_MAX_METADATA = 2 * MAX_BYTES


def _require(condition, message="容器数据损坏"):
    if not condition:
        raise CardError(message)


def _inflate(raw):
    stream = zlib.decompressobj()
    data = stream.decompress(raw, _MAX_METADATA + 1)
    _require(
        stream.eof and not stream.unused_data and len(data) <= _MAX_METADATA, "压缩文本超限或损坏"
    )
    return data


def _png(raw: bytes) -> bytes:
    _require(raw.startswith(b"\x89PNG\r\n\x1a\n"), "需要 PNG 文件")
    offset = 8
    chunks = 0
    cards = {}
    while offset + 12 <= len(raw):
        size = int.from_bytes(raw[offset : offset + 4], "big")
        kind = raw[offset + 4 : offset + 8]
        end = offset + 8 + size
        chunks += 1
        _require(end + 4 <= len(raw) and chunks <= 32768)
        _require(
            zlib.crc32(raw[offset + 4 : end]) == int.from_bytes(raw[end : end + 4], "big"),
            "PNG 校验失败",
        )
        data = raw[offset + 8 : end]
        offset = end + 4
        if kind == b"IEND":
            _require(not size and offset == len(raw))
            break
        if kind not in (b"tEXt", b"zTXt", b"iTXt"):
            continue
        key, sep, value = data.partition(b"\0")
        key = key.lower()
        if key not in (b"chara", b"ccv3"):
            continue
        _require(sep and key not in cards and size <= _MAX_METADATA, "PNG 角色字段重复或超限")
        if kind == b"zTXt":
            _require(value[:1] == b"\0")
            value = _inflate(value[1:])
        if kind == b"iTXt":
            _require(value[:2] in (b"\0\0", b"\1\0"))
            compressed = value[0]
            _, _, value = value[2:].split(b"\0", 2)
            if compressed:
                value = _inflate(value)
        cards[key] = value.strip()
    else:
        raise CardError("PNG 缺少结束块")
    _require(cards, "未找到 chara 或 ccv3 角色元数据")
    selected = cards.get(b"ccv3", cards.get(b"chara"))
    return _metadata(selected)


def _metadata(value: bytes) -> bytes:
    value = value.strip(b"\0 \n\t\r")
    if value.startswith(b"{"):
        return value
    try:
        return base64.b64decode(b"".join(value.split()), validate=True)
    except binascii.Error:
        raise CardError("角色元数据不是有效的 Base64") from None


def _photo(raw: bytes) -> bytes:
    # Optional for JPEG/WebP only. Metadata access never renders the image.
    try:
        from PIL import Image
    except ImportError:
        raise CardError("读取 JPEG 或 WebP 元数据需要 Pillow") from None
    with Image.open(io.BytesIO(raw), formats=["WEBP", "JPEG"]) as image:
        exif = image.getexif()
        fields = [
            exif.get_ifd(0x8769).get(37510),
            exif.get(37510),
            exif.get(270),
            image.info.get("comment"),
        ]
        for value in fields:
            if isinstance(value, str):
                value = value.encode()
            if isinstance(value, bytes) and value:
                value = value.removeprefix(b"ASCII\0\0\0")
                if value.startswith(b"UNICODE\0"):
                    value = value[8:].decode("utf-16").encode()
                value = value.removeprefix(b"ccv3\0").removeprefix(b"chara\0")
                _require(len(value) <= _MAX_METADATA, "图片元数据超限")
                return _metadata(value)
    raise CardError("未找到 EXIF 角色元数据")


def safe_items(archive):
    items = archive.infolist()
    _require(
        len(items) <= 512 and sum(i.file_size for i in items) <= _MAX_CONTAINER * 2, "压缩包超限"
    )
    seen = set()
    for item in items:
        name = item.filename
        _require(
            name
            and name == item.orig_filename
            and name.casefold() not in seen
            and not set(name.rstrip("/").split("/")) & {"", ".", ".."}
            and "\\" not in name
            and ":" not in name
            and name.isprintable()
            and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR)
            and not item.flag_bits & 1
            and item.file_size <= 200 * max(1, item.compress_size),
            "压缩包存在不安全或重复的文件",
        )
        seen.add(name.casefold())
    return items


def _charx(raw: bytes) -> bytes:
    # Never extract, import handlers or follow references to bundled/remote assets.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        safe_items(archive)
        _require("card.json" in archive.namelist(), "CHARX 根目录缺少 card.json")
        info = archive.getinfo("card.json")
        _require(
            info.file_size <= MAX_BYTES
            and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
            "CHARX 角色载荷超限或压缩方式不支持",
        )
        return archive.read(info)


_ALIASES = {
    "char_name": "name",
    "char_persona": "description",
    "persona": "description",
    "char_greeting": "first_mes",
    "greeting": "first_mes",
    "firstMessage": "first_mes",
    "world_scenario": "scenario",
    "example_dialogue": "mes_example",
    "exampleDialogue": "mes_example",
    "exampleMessages": "mes_example",
    "alternateGreetings": "alternate_greetings",
    "personalitySummary": "personality",
    "first_message": "first_mes",
    "example_dialogues": "mes_example",
    "sampleChat": "mes_example",
    "sample_chat": "mes_example",
    "firstMes": "first_mes",
    "charName": "name",
    "charGreeting": "first_mes",
    "charPersona": "description",
    "context": "scenario",
    "example_dialog": "mes_example",
}


def _text(raw: bytes, role_id: str, suffix: str) -> tuple[dict, str]:
    body = raw.decode("utf-8-sig").strip()
    _require(body, "缺少角色正文")
    if suffix in (".yaml", ".yml"):
        # Only accept a flat, textual subset. Never resolve tags, anchors or aliases.
        fields = {}
        key = None
        for line in body.splitlines():
            if not line.strip() or line.startswith("#") or line == "---":
                continue
            if line[0].isspace() and key:
                fields[key] += "\n" + line.strip()
                continue
            key, sep, value = line.partition(":")
            value = value.strip()
            _require(
                sep
                and re.fullmatch("[a-zA-Z_]+", key)
                and key not in fields
                and not value.startswith(("!", "*", "&", "[", "{")),
                "仅支持平铺的文本 YAML",
            )
            if value in ("|", ">", "|-", ">-"):
                value = ""
            elif value.startswith('"') and value.endswith('"'):
                value = json.loads(value)
            fields[key] = value.strip("'")
        return fields, "YAML"
    match = re.search(r'(?i)(?:Character|Name)\s*\(\s*["\x27]?([^"\x27)\r\n]{1,64})', body)
    if match:
        return {"name": match[1].strip(), "description": body}, "W++"
    match = re.search(r"(?i)^\[\s*(?:name|character|角色名)\s*[:：]\s*([^;；|\]\n]{1,64})", body)
    if match:
        return {"name": match[1].strip(), "description": body}, "SBF/Boostyle（请核对）"
    sections = {}
    current = None
    for line in body.splitlines():
        header, sep, rest = line.replace("：", ":", 1).partition(":")
        field = {
            "名称": "name",
            "角色名": "name",
            "设定": "description",
            "描述": "description",
            "性格": "personality",
            "场景": "scenario",
            "开场": "first_mes",
            "开场白": "first_mes",
            "示例": "mes_example",
        }.get(header.strip(), header.strip())
        if sep and field in {
            *_ALIASES,
            "name",
            "description",
            "personality",
            "scenario",
            "first_mes",
            "mes_example",
        }:
            current = field
            _require(current not in sections, "文本卡包含重复字段")
            sections[current] = rest.strip()
        elif current:
            sections[current] += "\n" + line
    if "name" in sections or "char_name" in sections:
        return sections, "文本字段"
    return {"name": role_id, "description": body}, "纯文本（请核对）"


def _normalize(doc: dict, raw: bytes | None) -> tuple[bytes, str]:
    spec = doc.get("spec")
    if spec == SPEC:
        _require(raw is not None)
        return raw, "V3"
    if "spec" in doc:
        _require(
            spec in ("chara_card_v2", "chara_card_v1")
            and str(doc.get("spec_version", "")) in (spec[-1], spec[-1] + ".0"),
            "角色卡规格或版本不匹配",
        )
        _require(isinstance(doc.get("data"), dict), "缺少 data")
    if "spec" not in doc and "spec_version" in doc:
        raise CardError("缺少角色卡规格")
    if "spec" not in doc and isinstance(doc.get("character"), dict):
        nested = doc["character"]
        encoded = json.dumps(nested, ensure_ascii=False, allow_nan=False).encode()
        card, fmt = _normalize(nested, encoded)
        return card, "嵌套 " + fmt
    data = doc.get("data", doc)
    _require(isinstance(data, dict), "角色卡 data 格式错误")
    data = dict(data)
    fmt = "V2" if spec == "chara_card_v2" else "V1/兼容 JSON"
    if not spec and ("persona_id" in data or ("prompt" in data and "begin_dialogs" in data)):
        data = native_fields(data)
        fmt = "AstrBot 人格（仅文本和示例）"
    if isinstance(data.get("persona"), dict) and "description" not in data:
        attrs = data["persona"].get("attributes", {})
        _require(isinstance(attrs, dict) and attrs, "人格属性不能为空")
        lines = []
        for key, values in attrs.items():
            values = [values] if isinstance(values, str) else values
            _require(
                isinstance(values, list) and all(isinstance(x, str) for x in values),
                "人格属性应为文本列表",
            )
            lines.append((key + " · " if key != "text" else "") + "、".join(values))
        data["description"] = "\n".join(lines)
        fmt = "Agnai/BYAF 属性"
    elif "char_persona" in data:
        fmt = "Pygmalion"
    for source, field in _ALIASES.items():
        if source in data and field not in data:
            data[field] = data[source]
    _require(
        data.get("name")
        and any(
            data.get(k)
            for k in ("description", "personality", "first_mes", "scenario", "mes_example")
        ),
        "缺少角色名称或设定",
    )
    data.setdefault("alternate_greetings", [])
    data.setdefault("group_only_greetings", [])
    converted = {"spec": SPEC, "spec_version": "3.0", "data": data}
    return json.dumps(converted, ensure_ascii=False, allow_nan=False).encode(), fmt


def read_input(path: Path, role_id: str) -> tuple[bytes, str]:
    suffix = path.suffix.lower()
    binary = suffix in _IMAGES or suffix == ".charx"
    with _directory(path.parent) as parent:
        raw = _read(parent, path.name, _MAX_CONTAINER if binary else MAX_BYTES, binary=binary)
    try:
        if suffix in _TEXT:
            data, fmt = _text(raw, role_id, suffix)
            return _normalize(data, None)[0], fmt
        if suffix == ".charx":
            raw = _charx(raw)
        elif suffix in (".png", ".apng"):
            raw = _png(raw)
        elif suffix in _IMAGES:
            raw = _photo(raw)
        data, fmt = _normalize(json_object(raw), raw)
        return data, (suffix[1:].upper() + " " if binary else "") + fmt
    except CardError:
        raise
    except Exception as exc:
        # Some image libraries include filenames and untrusted metadata in errors.
        raise CardError(f"角色文件无法解析（{type(exc).__name__}）") from None
