import sys
import unittest
from datetime import date, datetime
from pathlib import Path

import feedparser

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import daily  # noqa: E402

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>测试源</title><link>https://example.com</link><description>test</description>
<item>
  <title>成语积累第 1 期</title>
  <link>https://example.com/a</link>
  <pubDate>Wed, 16 Dec 2026 23:30:00 +0800</pubDate>
  <description><![CDATA[<p>未雨绸缪：比喻事先做好准备。</p>]]></description>
</item>
<item>
  <title>昨日文章 B</title>
  <link>https://example.com/b</link>
  <pubDate>Wed, 16 Dec 2026 09:00:00 +0000</pubDate>
  <description>正文 B</description>
</item>
<item>
  <title>前日文章 C</title>
  <link>https://example.com/c</link>
  <pubDate>Tue, 15 Dec 2026 23:00:00 +0800</pubDate>
  <description>正文 C</description>
</item>
<item>
  <title>次日文章 D</title>
  <link>https://example.com/d</link>
  <pubDate>Wed, 16 Dec 2026 16:30:00 +0000</pubDate>
  <description>正文 D</description>
</item>
<item>
  <title>零点半文章 E</title>
  <link>https://example.com/e</link>
  <pubDate>Tue, 15 Dec 2026 16:30:00 +0000</pubDate>
  <description>正文 E</description>
</item>
<item>
  <title>没时间的文章</title>
  <link>https://example.com/f</link>
  <description>正文 F</description>
</item>
</channel></rss>"""

SRC = {"name": "测试号", "category": "成语", "url": "https://example.com/feed.xml"}

SAMPLE_HTML = """<html><body>
<a href="/n1/2026/1217/c436867-40853070.html">人民锐评：这是昨天的一条评论文章</a>
<a href="/n1/2026/1216/c436867-40853071.html">前天的文章标题也足够长一些</a>
<a href="https://www.news.cn/politics/20261217/abc/c.html">新华网昨天发布的一条时政文章</a>
<a href="/2026/1217/y.html">太短</a>
<a href="javascript:void(0)">无效链接标题足够长了吧</a>
</body></html>"""

SAMPLE_JSON = [
    {"TITLE": "昨日要闻一", "URL": "https://www.gov.cn/yaowen/liebiao/202612/content_1.htm", "DOCRELPUBTIME": "2026-12-17"},
    {"TITLE": "今日要闻二", "URL": "https://www.gov.cn/yaowen/liebiao/202612/content_2.htm", "DOCRELPUBTIME": "2026-12-18"},
    {"TITLE": "昨日要闻三", "URL": "https://www.gov.cn/yaowen/liebiao/202612/content_3.htm", "DOCRELPUBTIME": "2026-12-17 09:30:00"},
]


class DailyTests(unittest.TestCase):
    def test_clean_text(self):
        out = daily.clean_text("<p>未雨绸缪&nbsp;：<b>做好准备</b></p>")
        self.assertNotIn("<", out)
        self.assertIn("未雨绸缪", out)
        self.assertIn("做好准备", out)

    def test_parse_feed_items_filters_yesterday_by_beijing_time(self):
        feed = feedparser.parse(SAMPLE_RSS)
        items = daily.parse_feed_items(feed, SRC, date(2026, 12, 16), snippet_chars=50)
        self.assertEqual([i.title for i in items], ["成语积累第 1 期", "昨日文章 B", "零点半文章 E"])
        self.assertEqual(items[0].category, "成语")
        self.assertEqual(items[0].source, "测试号")
        self.assertIn("未雨绸缪", items[0].snippet)
        self.assertEqual(items[1].link, "https://example.com/b")

    def test_build_context_respects_limit(self):
        ts = datetime(2026, 12, 16, 12, 0, tzinfo=daily.TZ)
        items = [daily.Item("号", "时政", f"标题{n}", "", ts, "内容" * 50) for n in range(10)]
        ctx = daily.build_context(items, max_chars=120)
        self.assertLessEqual(len(ctx), 122)
        self.assertIn("时政要闻", ctx)

    def test_fallback_has_sections(self):
        ts = datetime(2026, 12, 16, 12, 0, tzinfo=daily.TZ)
        items = [daily.Item("半月谈", "时政", "时政标题", "https://e/1", ts, "片段")]
        text = daily.render_fallback(items)
        self.assertIn("**时政要闻**", text)
        self.assertIn("时政标题（半月谈）", text)
        self.assertEqual(daily.render_fallback([]), "昨日暂无更新。")

    def test_serverchan_url(self):
        self.assertEqual(
            daily.serverchan_url("sctp12345tABC"),
            "https://12345.push.ft07.com/send/sctp12345tABC.send",
        )
        self.assertEqual(daily.serverchan_url("SCTxxxx"), "https://sctapi.ftqq.com/SCTxxxx.send")
        with self.assertRaises(ValueError):
            daily.serverchan_url("sctpBAD")

    def test_strip_fence(self):
        self.assertEqual(daily.strip_fence("```markdown\n**时政要闻**\n1. x\n```"), "**时政要闻**\n1. x")

    def test_url_date(self):
        self.assertEqual(daily.url_date("https://www.news.cn/politics/20261216/abc/c.html"), date(2026, 12, 16))
        self.assertEqual(daily.url_date("http://opinion.people.com.cn/n1/2026/1217/c436867-40853070.html"), date(2026, 12, 17))
        self.assertEqual(daily.url_date("http://www.banyuetan.org/yw/detail/20261217/x.html"), date(2026, 12, 17))
        self.assertEqual(daily.url_date("https://www.qstheory.cn/20261215/abc/c.html"), date(2026, 12, 15))
        self.assertIsNone(daily.url_date("https://example.com/no-date/"))

    def test_discover_html_links(self):
        got = daily.discover_html_links(SAMPLE_HTML, "http://opinion.people.com.cn/", date(2026, 12, 17), 10)
        titles = [t for t, _ in got]
        self.assertEqual(len(got), 2)
        self.assertIn("人民锐评：这是昨天的一条评论文章", titles)
        self.assertIn("新华网昨天发布的一条时政文章", titles)
        self.assertTrue(got[0][1].startswith("http://opinion.people.com.cn/n1/2026/1217/"))

    def test_discover_json_links(self):
        import json

        src = {"title_field": "TITLE", "url_field": "URL", "date_field": "DOCRELPUBTIME"}
        got = daily.discover_json_links(json.dumps(SAMPLE_JSON, ensure_ascii=False), src,
                                        "https://www.gov.cn/", date(2026, 12, 17), 10)
        self.assertEqual([t for t, _ in got], ["昨日要闻一", "昨日要闻三"])

    def test_extract_idioms(self):
        lexicon = {
            "未雨绸缪": "事先做好准备。",
            "防患未然": "在祸患发生前就加以预防。",
            "周而复始": "循环。",
        }
        corpus = [
            ("半月谈", "https://example.com/1", "面对复杂形势，我们要未雨绸缪、防患未然。也要未雨绸缪，提前准备。"),
            ("人民网", "https://example.com/2", "工作要周而复始地推进。"),
        ]
        ts = datetime(2026, 12, 17, 12, 0, tzinfo=daily.TZ)
        items = daily.extract_idioms(corpus, lexicon, 2, 150, ts)
        self.assertEqual([i.title for i in items], ["未雨绸缪", "防患未然"])
        self.assertIn("事先做好准备", items[0].snippet)
        self.assertIn("例句", items[0].snippet)
        self.assertEqual(items[0].category, "成语")


if __name__ == "__main__":
    unittest.main()
