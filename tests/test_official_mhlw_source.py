import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import official_mhlw_source as mhlw
import official_news_sources as sources

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 25, 17, 0, tzinfo=JST)
PAGE = "https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r08/2609r/2609r.html"
PDF = "https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r08/2609r/dl/pdf2609r.pdf"
TITLE = "毎月勤労統計調査ー2026（令和８）年９月分結果確報"
# Extraction shape observed from the real 2026-09 report (first page only).
FIRST_PAGE = (
    "注２：今回の調査対象事業所数は33,033事業所、回答事業所数は25,327事業所、回収率は76.7％であった。\n"
    "※２　毎月勤労統計調査に関する情報は、以下のURL（厚生労働省ホームページ）にも掲載しております。\n"
    "毎月勤労統計調査　2026(令和８)年９月分結果確報\n【調査結果の概要】　※１　（）内は前年同月比を示す。\n"
    "１　名目賃金（一人平均）【７ページ　第１表】\n　(1) 就業形態計\n"
    "　　　・現金給与総額〔規模５人以上〕　　　　　　　　　　　　310,651円（4.4％増）\n"
    "2026(令和８)年11月25日\n【照会先】\n政策統括官付参事官付雇用・賃金福祉統計室\n- 1 -\n")


def rdf(items):
    rows = "".join(
        f'<item rdf:about="{url}"><title><![CDATA[{title}]]></title><link>{url}</link>'
        f'<dc:creator>厚生労働省</dc:creator><dc:date>{stamp}</dc:date></item>'
        for url, title, stamp in items)
    return ('<?xml version="1.0" encoding="UTF-8"?><rdf:RDF '
            'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<channel rdf:about="https://www.mhlw.go.jp/"><title>厚生労働省</title>'
            f'<link>https://www.mhlw.go.jp/</link></channel>{rows}</rdf:RDF>').encode()


def page_html(heading="毎月勤労統計調査 2026（令和8）年９月分結果確報", stamp="2026（令和8）年11月25日",
              links=(("概況", "dl/pdf2609r.pdf"),), extra_h1=""):
    items = "".join(f'<li class="ico-pdf"><a target="_blank" href="{href}">{name}</a> [896KB]</li>'
                    for name, href in links)
    return (f'<html><body><div id="mainInner"><p class="topicpath">ホーム</p><h1 id="pageTitle">{heading}</h1>'
            f'{extra_h1}<div id="contents"><p class="al-right">{stamp}</p><p>概況の全体を見たい場合は'
            f'印刷用のPDFファイルをご覧ください。</p><ul>{items}</ul></div></div></body></html>').encode()


class Collector:
    def __init__(self, feed=None, page=None, pdf_body=FIRST_PAGE, pdf_final=None):
        self.files = {
            sources.FEEDS["厚生労働省"]: feed or rdf([(PAGE, TITLE, "2026-11-25T08:30:00+09:00")]),
            PAGE: page or page_html(),
        }
        self.pdf_body, self.pdf_final = pdf_body, pdf_final
        self.requested = []

    def download(self, url, deadline, **kwargs):
        self.requested.append(url)
        if url.endswith(".pdf"):
            return b"%PDF-1.7", self.pdf_final or url
        return self.files[url], url

    def run(self):
        diagnostics = {}
        with patch.object(sources, "_download", side_effect=self.download), \
                patch.object(sources, "_pdf_text", return_value=self.pdf_body) as pdf:
            records = sources.collect_official_articles(
                NOW, enabled_sources=["厚生労働省"], clock=lambda: NOW.timestamp(), diagnostics=diagnostics)
        self.pdf_calls = pdf.call_args_list
        return records, diagnostics["厚生労働省"]


class MonthlyLabourSourceTests(unittest.TestCase):
    def test_release_is_read_from_page_and_first_pdf_page_with_day_precision(self):
        collector = Collector()
        records, row = collector.run()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual((record["source"], record["title"], record["url"], record["evidence_url"]),
                         ("厚生労働省", TITLE, PAGE, PDF))
        self.assertEqual((record["published_date"], record["publication_precision"], record["published_at"]),
                         ("2026-11-25", "day", None))
        self.assertEqual((record["source_scope"], record["attachments_verified"]), (mhlw.SCOPE, False))
        self.assertIn("310,651円", record["body"])
        self.assertTrue(mhlw.valid_mhlw_record(record))
        self.assertTrue(sources.valid_mhlw_record(record))
        self.assertEqual((row["feed_status"], row["status"], row["errors"]), ("ok", "collected", []))
        self.assertEqual(collector.requested, [sources.FEEDS["厚生労働省"], PAGE, PDF])
        self.assertEqual(collector.pdf_calls[0].kwargs, {"first_pages": 1})

    def test_only_the_exact_confirmed_report_title_on_a_matching_dated_page_is_a_candidate(self):
        stamp = "2026-11-25T08:30:00+09:00"
        feed = rdf([
            (PAGE, TITLE, stamp),
            (PAGE, "毎月勤労統計調査ー2026（令和８）年９月分結果速報", stamp),
            (PAGE, "毎月勤労統計調査（全国調査）における公表値の訂正等について（2026（令和８）年11月20日）", stamp),
            (PAGE, "毎月勤労統計調査ー2026（令和８）年８月分結果確報", stamp),
            (PAGE, "毎月勤労統計調査ー2025（令和８）年９月分結果確報", stamp),
            (PDF, TITLE, stamp),
            ("https://www.mhlw.go.jp/stf/newpage_77700.html", TITLE, stamp),
            ("https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r08/2609r/2608r.html", TITLE, stamp),
            ("https://evil.example/toukei/itiran/roudou/monthly/r08/2609r/2609r.html", TITLE, stamp),
            (PAGE + "?a=1", TITLE, stamp),
            (PAGE, "【予定】" + TITLE, stamp),
            (PAGE, "第216回労働政策審議会労働条件分科会（資料）", stamp),
        ])
        items = sources._feed_items(feed, sources.FEEDS["厚生労働省"], NOW, date(2026, 11, 25))
        self.assertEqual(items, [{"source": "厚生労働省", "title": TITLE, "url": PAGE,
                                  "published_at": None, "published_date": "2026-11-25",
                                  "publication_precision": "day"}])

    def test_feed_time_is_never_kept_and_non_jst_or_malformed_time_is_ignored(self):
        for stamp in ("2026-11-25T08:30:00+00:00", "2026-11-25T08:30:00Z", "2026-11-25", "Tue, 25 Nov 2026 08:30:00 +0900", ""):
            feed = rdf([(PAGE, TITLE, stamp)])
            self.assertEqual(sources._feed_items(feed, sources.FEEDS["厚生労働省"], NOW, date(2026, 11, 25)), [], stamp)
        self.assertEqual(mhlw.feed_publication("2026-11-25T08:30:00+09:00"),
                         {"published_at": None, "published_date": "2026-11-25", "publication_precision": "day"})

    def test_every_independent_fact_must_agree_or_nothing_is_stored(self):
        cases = {
            "page date differs from the feed day": {"page": page_html(stamp="2026（令和8）年11月24日")},
            "page date has the wrong era year": {"page": page_html(stamp="2026（令和7）年11月25日")},
            "page heading is another month": {"page": page_html(heading="毎月勤労統計調査 2026（令和8）年８月分結果確報")},
            "page has two headings": {"page": page_html(extra_h1='<h1>別</h1>')},
            "pdf link is missing": {"page": page_html(links=())},
            "pdf link is duplicated": {"page": page_html(links=(("概況", "dl/pdf2609r.pdf"), ("概況", "dl/pdf2609r.pdf")))},
            "pdf link is another month": {"page": page_html(links=(("概況", "dl/pdf2608r.pdf"),))},
            "pdf link is off host": {"page": page_html(links=(("概況", "https://evil.example/dl/pdf2609r.pdf"),))},
            "pdf link has a query": {"page": page_html(links=(("概況", "dl/pdf2609r.pdf?x=1"),))},
            "pdf redirects": {"pdf_final": PDF.replace("2609r.pdf", "2609rx.pdf")},
            "pdf heading is another month": {"pdf_body": FIRST_PAGE.replace("９月分", "８月分")},
            "pdf date differs": {"pdf_body": FIRST_PAGE.replace("11月25日", "11月24日")},
            "pdf has a second date": {"pdf_body": FIRST_PAGE + "2026(令和８)年11月26日\n"},
            "pdf lacks the issuer": {"pdf_body": FIRST_PAGE.replace("厚生労働省", "他省庁")},
            "pdf is too short": {"pdf_body": "短い"},
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                records, row = Collector(**kwargs).run()
                self.assertEqual(records, [])
                self.assertNotEqual(row["status"], "collected")

    def test_stored_record_is_revalidated_field_by_field(self):
        record = Collector().run()[0][0]
        self.assertTrue(mhlw.valid_mhlw_record(record))
        for key, value in (("source", "財務省"), ("source_scope", "other"), ("publication_evidence", "other"),
                           ("publication_precision", "second"), ("published_at", 1.0),
                           ("title", "毎月勤労統計調査ー2026（令和８）年８月分結果確報"),
                           ("url", PAGE.replace("2609r", "2608r")),
                           ("evidence_url", PDF.replace("2609r", "2608r")),
                           ("evidence_url", "https://evil.example/toukei/itiran/roudou/monthly/r08/2609r/dl/pdf2609r.pdf"),
                           ("published_date", "2026-08-31"), ("published_date", "garbage")):
            with self.subTest(key=key, value=value):
                self.assertFalse(mhlw.valid_mhlw_record({**record, key: value}))
        self.assertFalse(mhlw.valid_mhlw_record(None))

    def test_dated_paths_require_agreeing_era_folder_and_file_month(self):
        self.assertEqual(mhlw.page_month("/toukei/itiran/roudou/monthly/r08/2609r/2609r.html"), (2026, 9))
        self.assertEqual(mhlw.pdf_month("/toukei/itiran/roudou/monthly/r08/2609r/dl/pdf2609r.pdf"), (2026, 9))
        for path in ("/toukei/itiran/roudou/monthly/r07/2609r/2609r.html",
                     "/toukei/itiran/roudou/monthly/r08/2609r/2608r.html",
                     "/toukei/itiran/roudou/monthly/r08/2613r/2613r.html",
                     "/toukei/itiran/roudou/monthly/r08/2609p/2609p.html",
                     "/toukei/itiran/roudou/monthly/r08/2609r/dl/pdf2609r.html"):
            self.assertIsNone(mhlw.page_month(path), path)
        self.assertFalse(mhlw.article_path("/stf/newpage_77700.html"))
        self.assertTrue(sources._article_path("www.mhlw.go.jp", "/toukei/itiran/roudou/monthly/r08/2609r/2609r.html"))
        self.assertIsNone(sources._safe_url("https://www.mhlw.go.jp/stf/newpage_77700.html"))
        self.assertEqual(sources._safe_url(PDF), PDF)


class FirstPageOnlyTests(unittest.TestCase):
    def test_only_the_requested_first_pages_are_read(self):
        try:
            from io import BytesIO
            from reportlab.pdfgen import canvas
        except ImportError:
            self.skipTest("reportlab is not installed")
        buffer = BytesIO()
        pdf = canvas.Canvas(buffer)
        for number in range(1, 4):
            pdf.drawString(72, 700, f"Page {number} survey summary text for the monthly labour release. " * 3)
            pdf.showPage()
        pdf.save()
        data = buffer.getvalue()
        first = sources._pdf_text(data, first_pages=1)
        self.assertIn("Page 1", first)
        self.assertNotIn("Page 2", first)
        both = sources._pdf_text(data)
        self.assertIn("Page 3", both)
        for bad in (0, 21, True, "1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sources._pdf_text(data, first_pages=bad)


class PipelineGateTests(unittest.TestCase):
    def verified(self):
        row = Collector().run()[0][0]
        row["body_verified_at"] = NOW.timestamp()
        return row

    def test_cache_and_producer_admit_only_the_reviewed_scope(self):
        import official_news_cache as cache
        import daily_news_producer as producer
        row = self.verified()
        self.assertEqual(cache._article(row, NOW.timestamp())["source"], "厚生労働省")
        window = {"version": 2, "kind": "intraday", "edition_date": "2026-11-25",
                  "window_start": datetime(2026, 11, 25, 7, 30, tzinfo=JST).timestamp(),
                  "cutoff_at": NOW.timestamp()}
        cleaned = producer._official_articles([row], window, NOW.timestamp())
        self.assertEqual((cleaned[0]["source"], cleaned[0]["publication_precision"]), ("厚生労働省", "day"))
        for key, value in (("source_scope", "other"), ("title", "毎月勤労統計調査ー2026（令和８）年８月分結果確報"),
                           ("url", PAGE.replace("2609r", "2608r"))):
            bad = {**row, key: value}
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    cache._article(bad, NOW.timestamp())
                with self.assertRaises(producer.GenerationError):
                    producer._official_articles([bad], window, NOW.timestamp())

    def test_public_reference_keeps_the_page_url_and_date_only_precision(self):
        from hashlib import sha256
        from news_cache import _official_ref
        row = self.verified()
        window = {"version": 2, "kind": "intraday", "edition_date": "2026-11-25",
                  "window_start": datetime(2026, 11, 25, 7, 30, tzinfo=JST).timestamp(),
                  "cutoff_at": NOW.timestamp()}
        ref = {key: row[key] for key in ("source", "title", "url", "published_at", "published_date",
                                         "publication_precision", "body_sha256", "body_verified_at")}
        ref["selection_route"] = "intraday"
        self.assertEqual(_official_ref(ref, window)["url"], PAGE)
        for update in ({"publication_precision": "second", "published_at": 1.0},
                       {"url": PDF}, {"url": PAGE.replace("2609r", "2608r")},
                       {"published_date": "2026-08-31"}):
            with self.subTest(update=update):
                self.assertIsNone(_official_ref({**ref, **update}, window))


if __name__ == "__main__":
    unittest.main()
