import importlib.util
import unittest
from io import BytesIO
from unittest.mock import patch

from qbot.qq.policy import is_news, needs_card, preview


class ReplyPolicyTest(unittest.TestCase):
    def test_unicode_and_prefix_budget(self):
        for length in (0, 99, 100, 101, 199, 200, 201):
            with self.subTest(length=length):
                self.assertEqual(needs_card("问" * length), length > 200)
        self.assertTrue(needs_card("问" * 199 + "\n" + "答"))
        self.assertTrue(needs_card("文" * 199, prefix="助手"))
        self.assertFalse(needs_card("文" * 198, prefix="助手"))

    def test_news_format_not_just_keyword(self):
        self.assertFalse(needs_card("今天没有新消息。", "有新闻吗？"))
        self.assertFalse(needs_card("- 先洗净\n- 再切片", "怎么做？"))
        self.assertTrue(needs_card("1. 公园开放\n2. 展馆闭馆", "今天有什么新闻"))
        self.assertTrue(needs_card("# 早报\n> 重点\n## 交通\n正常"))
        self.assertTrue(is_news("今天的快讯", ""))

    def test_fallback_is_labeled_and_bounded(self):
        for text in ["字" * 16000, "# 标题\n" + "较长的句子。" * 40, "  " * 150]:
            self.assertIn("节选", preview(text))
            self.assertLessEqual(len(preview(text, prefix="前" * 120)), 80)


@unittest.skipUnless(
    importlib.util.find_spec("astrbot"), "Requires AstrBot image dependencies"
)
class CardTest(unittest.TestCase):
    def test_fixed_markdown_is_offline(self):
        from PIL import Image
        from qbot.qq.card import WIDTH, _blocks, render_pages

        markdown = """# 公园新闻
> 本周开放 **两场** 活动

## 参观须知
1. [公告](https://example.org/info)
2. ![说明图](https://example.org/never-fetch.jpg)

|地点|时间|
|---|---|
|东园|周五|

~~~text
print('中文')
~~~
"""
        blocks = list(_blocks(markdown))
        self.assertEqual(
            [b.kind for b in blocks],
            ["title", "quote", "section", "body", "body", "table", "table", "code"],
        )
        self.assertIn(("两场", "bold"), blocks[1].spans)
        self.assertIn((" (example.org)", "source"), blocks[3].spans)
        with patch(
            "socket.socket.connect", side_effect=AssertionError("Network access")
        ):
            (page,) = render_pages(markdown, True)
        with Image.open(BytesIO(page)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, WIDTH)
            self.assertGreater(image.height, WIDTH)
            image.verify()

    def test_long_text_wrap_and_page_bounds(self):
        from PIL import Image
        from qbot.qq.card import MAX_HEIGHT, WIDTH, render_pages

        text = "# 说明\n\n" + ("较长内容，按段落阅读。" * 70 + "\n\n") * 4
        pages = render_pages(text)
        self.assertGreater(len(pages), 1)
        for raw in pages:
            with Image.open(BytesIO(raw)) as page:
                self.assertEqual(page.width, WIDTH)
                self.assertLessEqual(page.height, MAX_HEIGHT)
                page.verify()

    def test_page_limit_flags_partial_content(self):
        from qbot.qq import card as reading_card
        from PIL import ImageDraw

        labels = []
        original = ImageDraw.ImageDraw.text

        def record(self, xy, text, *args, **kwargs):
            labels.append(text)
            return original(self, xy, text, *args, **kwargs)

        with (
            patch.object(reading_card, "MAX_PAGES", 1),
            patch.object(reading_card, "MAX_HEIGHT", 1200),
            patch.object(ImageDraw.ImageDraw, "text", record),
        ):
            self.assertEqual(len(reading_card.render_pages("很长" * 1000)), 1)
        self.assertTrue(any("仅展示部分" in t for t in labels))
