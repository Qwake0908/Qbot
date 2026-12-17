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
        self.assertEqual(preview(r"$\sqrt{2}$"), r"$\sqrt{2}$")
        for text in ["字" * 16000, "# 标题\n" + "较长的句子。" * 40, "  " * 150]:
            self.assertIn("节选", preview(text))
            self.assertLessEqual(len(preview(text, prefix="前" * 120)), 80)


@unittest.skipUnless(
    all(importlib.util.find_spec(name) for name in ("playwright", "PIL", "markdown_it")),
    "Requires local QQ card renderer dependencies",
)
class CardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from qbot.qq.card import CardRenderer
        from playwright.async_api import Page

        self.renderer = CardRenderer()
        self.addAsyncCleanup(self.renderer.close)
        self.frames = []
        self.requests = []
        original = Page.screenshot

        async def record(page, *args, **kwargs):
            self.frames.append(await page.evaluate("""() => ({
                footer: document.querySelector("footer").textContent,
                label: document.querySelector("aside").textContent,
                theme: document.body.className,
                background: getComputedStyle(document.body).backgroundColor,
                indents: [...document.querySelectorAll("article > p, article > ul > li")]
                    .map(node => getComputedStyle(node).textIndent),
                subheadingPadding: document.querySelector("article > h2")
                    && getComputedStyle(document.querySelector("article > h2")).paddingLeft,
                bottomVisible: document.querySelector("article").lastElementChild
                    .getBoundingClientRect().bottom <= document.querySelector("main")
                    .getBoundingClientRect().bottom + 1,
                fontSize: getComputedStyle(document.body).fontSize,
                lineHeight: getComputedStyle(document.body).lineHeight,
                padding: getComputedStyle(document.body).paddingLeft,
                math: document.querySelectorAll(".tex .katex").length,
                display: document.querySelectorAll(".katex-display").length,
                failures: [...document.querySelectorAll(".literal")].map(t => t.textContent),
                body: document.querySelector("article").innerText,
                photos: [...document.images].map(i => [
                    i.src.startsWith("data:image/jpeg;base64,"), i.naturalWidth,
                    i.clientWidth, i.clientHeight
                ]),
                urls: document.querySelectorAll("img,script,iframe,a,object").length,
                highlight: !!document.querySelector("pre .kn"),
                intact: [...document.querySelectorAll(".tex")].every(
                    t => t.scrollWidth <= t.clientWidth + 2
                )
            })"""))
            return await original(page, *args, **kwargs)

        self.enterContext(patch.object(Page, "screenshot", record))

    async def test_mixed_layout_keeps_order_caption_math_and_failure(self):
        from PIL import Image
        from qbot.qq import illustrations

        data = BytesIO()
        Image.new("RGB", (640, 320), "green").save(data, "PNG")
        url = "https://example.org/photo.png"
        text = (
            "段落一\n\n![图注 <示例>](" + url + ")\n\n段落二 $x^2$\n\n"
            "![缺图](https://example.org/missing)\n\n![](" + url + ")\n\n段落三"
        )
        with patch.object(illustrations, "_download",
                          side_effect=[data.getvalue(), TimeoutError()]) as fetch:
            (png,) = await self.renderer.render(text, sources={})
            self.assertEqual(fetch.await_count, 2)
        self.assertTrue(png.startswith(b"\x89PNG"))
        frame = self.frames[-1]
        self.assertEqual(frame["math"], 1)
        self.assertEqual(frame["photos"], [[True, 640, 900, 450]] * 2)
        body = frame["body"]
        self.assertIn("〔图片不可用〕", body)
        self.assertLess(body.index("段落一"), body.index("图注 <示例>"))
        self.assertLess(body.index("图注 <示例>"), body.index("段落二"))
        self.assertLess(body.index("缺图"), body.index("段落三"))
        self.assertNotIn("https:", body)

    async def test_fixed_markdown_is_offline(self):
        from PIL import Image
        from qbot.qq.card import WIDTH
        from qbot.qq.markup import render_markdown

        markdown = """# 公园新闻
> 本周开放 **两场** 活动

## 参观须知

两场活动均从东园入口出发。请提前十分钟到达集合点，遇雨请查看当天的活动公告。

1. [公告](https://example.org/info)
2. ![说明图](https://example.org/never-fetch.jpg)

|地点|时间|
|---|---|
|东园|周五|

~~~text
print('中文')
~~~
"""
        html = render_markdown(markdown)
        for tag in ("h1", "blockquote", "h2", "ol", "table", "pre", "code"):
            self.assertIn(f"<{tag}>", html)
        self.assertEqual(html.count("<tr>"), 2)
        self.assertEqual(html.count("<li>"), 2)
        self.assertIn("<strong>两场</strong>", html)
        self.assertIn(" (example.org)", html)
        self.assertIn("说明图", html)
        self.assertNotIn("https:", html)
        self.assertNotIn("<img", html)
        browser = await self.renderer._connect()
        original = browser.new_page

        async def watch_requests(**kwargs):
            page = await original(**kwargs)
            page.on("request", self.requests.append)
            return page

        self.enterContext(patch.object(browser, "new_page", watch_requests))
        with patch("socket.socket.connect", side_effect=AssertionError("Network access")):
            (page,) = await self.renderer.render(markdown, True)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.frames[0]["label"], "新闻简报")
        with Image.open(BytesIO(page)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, WIDTH)
            self.assertGreater(image.height, WIDTH)
            image.verify()

    async def test_long_text_wrap_and_page_bounds(self):
        from PIL import Image
        from qbot.qq.card import MAX_HEIGHT, WIDTH

        text = "# 说明\n\n" + ("较长内容，按段落阅读。" * 70 + "\n\n") * 4
        pages = await self.renderer.render(text)
        self.assertGreater(len(pages), 1)
        for i, raw in enumerate(pages, 1):
            self.assertIn(f"{i}  /  {len(pages)}", self.frames[i - 1]["footer"])
            with Image.open(BytesIO(raw)) as page:
                self.assertEqual(page.width, WIDTH)
                self.assertLessEqual(page.height, MAX_HEIGHT)
                page.verify()

    async def test_page_limit_flags_partial_content(self):
        from qbot.qq import card
        with patch.object(card, "MAX_PAGES", 1), patch.object(card, "MAX_HEIGHT", 1200):
            self.assertEqual(len(await self.renderer.render("很长" * 1000)), 1)
        self.assertIn("仅展示部分", self.frames[0]["footer"])
        with patch.object(card, "MAX_CHARS", 20):
            await self.renderer.render("中" * 21)
        self.assertIn("仅展示部分", self.frames[-1]["footer"])

    async def test_flush_paragraphs_and_list_items_in_all_themes(self):
        from qbot.qq.card import THEMES

        text = "## 读书笔记\n\n第一段。\n\n第二段。\n\n- 第一项\n- 第二项"
        for theme in THEMES:
            with self.subTest(theme=theme):
                await self.renderer.render(text, theme=theme)
                frame = self.frames[-1]
                self.assertEqual(frame["indents"], ["0px"] * 4)
                if theme == "公文版":
                    self.assertEqual(frame["subheadingPadding"], "0px")

    async def test_offline_math_code_and_themes_in_isolated_contexts(self):
        from qbot.qq.card import THEMES

        text = r"""# 验算
已知 $x^2$ 与 \(y\)，未知命令 $\notAnEquation$。
$$\frac{1}{2}$$
\[\begin{pmatrix}1&0\\0&1\end{pmatrix}\]

~~~python
from math import pi
~~~

<script>throw 1</script> ![外链](https://example.invalid/x)
"""
        browser = await self.renderer._connect()
        for theme in THEMES:
            with self.subTest(theme=theme):
                (png,) = await self.renderer.render(text, theme=theme)
                self.assertTrue(png.startswith(b"\x89PNG"))
                frame = self.frames[-1]
                self.assertEqual(frame["theme"], theme)
                if theme == "公文版":
                    self.assertEqual(frame["background"], "rgb(250, 246, 231)")
                expected = {
                    "白瓷蓝": ("40px", "58px", "44px"),
                    "朱墨笺": ("40px", "60.4px", "50px"),
                    "松间手记": ("40px", "59.6px", "49px"),
                    "公文版": ("44px", "63.36px", "54px"),
                }
                self.assertTrue(frame["bottomVisible"])
                self.assertEqual(
                    (frame["fontSize"], frame["lineHeight"], frame["padding"]),
                    expected[theme],
                )
                self.assertEqual(frame["math"], 4)
                self.assertEqual(frame["display"], 2)
                self.assertEqual(frame["failures"], [r"\notAnEquation"])
                self.assertEqual(frame["urls"], 0)
                self.assertTrue(frame["intact"])
                self.assertTrue(frame["highlight"])
                self.assertIs(await self.renderer._connect(), browser)
                self.assertEqual(browser.contexts, [])

    async def test_oversized_equation_stays_on_the_page(self):
        source = "+".join(["x"] * 80)
        (png,) = await self.renderer.render("$$" + source + "$$")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(self.frames[0]["failures"], [source])
        self.assertTrue(self.frames[0]["intact"])

    async def test_missing_browser_can_reconnect_and_rejects_unknown_styles(self):
        with self.assertRaises(ValueError):
            await self.renderer.render("文字", theme='"><img src=x>')
        first = await self.renderer._connect()
        await first.close()
        await self.renderer.render(r"$\sqrt{2}$")
        self.assertIsNot(first, await self.renderer._connect())
        self.assertEqual(self.frames[-1]["math"], 1)
