"""Every container uses a newly generated synthetic role payload."""

import base64
import io
import json
import struct
import tempfile
import unittest
import zipfile
import zlib
from contextlib import redirect_stdout
from pathlib import Path

from qbot.roles.persona import resolve_role
from qbot.tavern.cards import MAX_BYTES, CardError, parse_card
from scripts.card_input import read_input
from scripts.import_v3 import import_cards


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(*chunks):
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + b"".join(chunks)
        + chunk(b"IDAT", zlib.compress(b"\0" * 4))
        + chunk(b"IEND", b"")
    )


def charx(files):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return payload.getvalue()


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw = json.dumps(
            {
                "spec": "chara_card_v3",
                "spec_version": "3.0",
                "data": {"name": "渡船", "description": "船夫"},
            }
        ).encode()
        self.v2 = self.raw.replace(b"_v3", b"_v2").replace(b"3.0", b"2.0")
        self.old = chunk(b"tEXt", b"chara\0" + base64.b64encode(self.v2))
        self.current = chunk(b"tEXt", b"ccv3\0" + base64.b64encode(self.raw))

    def read(self, suffix, data):
        path = self.base / ("ferry." + suffix)
        path.write_bytes(data)
        return read_input(path, "ferry")

    def test_png_text_variants_prefer_v3_regardless_of_order(self):
        self.assertEqual(self.read("PNG", png(self.old))[1], "PNG V2")
        for chunks in [
            [self.old, self.current],
            [self.current, self.old],
            [chunk(b"zTXt", b"ccv3\0\0" + zlib.compress(base64.b64encode(self.raw)))],
            [chunk(b"iTXt", b"ccv3\0\1\0zh\0\0" + zlib.compress(self.raw))],
            [chunk(b"iTXt", b"ccv3\0\0\0\0\0" + self.raw)],
        ]:
            self.assertEqual(self.read("apng", png(*chunks)), (self.raw, "APNG V3"))

    def test_bad_crc_duplicates_and_zip_bombs_are_rejected(self):
        for data in [
            png(self.current)[:-1],
            png(self.current)[:-1] + b"x",
            png(),
            png(self.old, self.old),
            png(self.old, chunk(b"tEXt", b"ccv3\0!")),
            png(chunk(b"zTXt", b"ccv3\0\0" + zlib.compress(b"x" * (MAX_BYTES * 3)))),
        ]:
            with self.assertRaises(CardError):
                self.read("png", data)
        link = zipfile.ZipInfo("assets/link")
        link.external_attr = 0o120777 << 16
        for name, content in [
            ("../bad", b"x"),
            ("bad//x", b"x"),
            (link, b"outside"),
            ("CARD.JSON", b"x"),
            ("big", b"0" * MAX_BYTES),
        ]:
            with self.assertRaises(CardError):
                self.read("charx", charx([("card.json", self.raw), (name, content)]))

    def test_charx_never_extracts_assets(self):
        data = charx([("card.json", self.raw), ("assets/image.png", b"not opened")])
        self.assertEqual(self.read("charx", data), (self.raw, "CHARX V3"))
        self.assertFalse((self.base / "assets").exists())

    def test_optional_picture_exif(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("图片适配器需要 Pillow")
        for fmt in ("JPEG", "WEBP"):
            with self.subTest(fmt=fmt), io.BytesIO() as buff:
                exif = Image.Exif()
                exif[270] = base64.b64encode(self.raw).decode()
                Image.new("RGB", (2, 2)).save(buff, fmt, exif=exif)
                self.assertEqual(self.read(fmt, buff.getvalue())[0], self.raw)

    def test_legacy_cards_and_text(self):
        for fmt, text, name in [
            ("json", '{"char_name":"渡船","char_persona":"甲","char_greeting":"乙"}', "渡船"),
            ("json", '{"data":{"name":"渡船","firstMessage":"甲"}}', "渡船"),
            ("txt", "名称：渡船\n设定：甲\n开场：乙", "渡船"),
            ("md", "单独的设定文本", "ferry"),
            ("wpp", '[Character("渡船"){Voice("甲")}]', "渡船"),
            ("yaml", "---\nname: 渡船\ndescription: |\n  甲\n  乙", "渡船"),
        ]:
            result = parse_card(self.read(fmt, text.encode())[0])
            self.assertEqual(result.name, name)
            self.assertTrue(result.description or result.greetings)
        for fmt, raw in [
            ("json", self.v2.replace(b"2.0", b"3.0")),
            ("json", self.v2.replace(b"_v2", b"_v5")),
            ("json", b'{"name":"x"}'),
            ("yaml", b"name: x\ndescription: !!python/object:bad"),
            ("txt", b"\xff"),
        ]:
            with self.assertRaises(CardError):
                self.read(fmt, raw)

    def test_mixed_batch_is_atomic_and_preserves_default_permissions(self):
        log = self.enterContext(redirect_stdout(io.StringIO()))
        data = self.base / "data"
        data.mkdir()
        inputs = []
        for filename, payload in [
            ("ferry.v2.json", self.v2),
            ("dock.png", png(self.current)),
            ("pier.charx", b"bad"),
        ]:
            path = self.base / filename
            path.write_bytes(payload)
            inputs.append(str(path))
        with self.assertRaises(CardError):
            import_cards(data, inputs, apply=True)
        self.assertFalse((data / "library").exists())
        import_cards(data, inputs[:-1], apply=True)
        for role in ("ferry", "dock"):
            persona = resolve_role(data, role)
            self.assertEqual(persona.tavern.name, "渡船")
            self.assertEqual(persona.enable, ())
        self.assertNotIn("船夫", log.getvalue())
        self.assertIn("PNG V3", log.getvalue())
