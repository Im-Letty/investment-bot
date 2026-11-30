import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import official_cao_source as cao
import official_news_sources as sources

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 24, 17, 0, tzinfo=JST)
INDEX = "https://www5.cao.go.jp/keizai3/getsurei/getsurei-index.html"
PDF = "https://www5.cao.go.jp/keizai3/getsurei/2026/1124getsurei/main.pdf"
OCT_PDF = "https://www5.cao.go.jp/keizai3/getsurei/2026/1027getsurei/main.pdf"
# Extraction shape observed from the real 2026-10 and 2026-11 reports (first page).
FIRST_PAGE = ("（令和８年11月） \n－景気は、総じてみれば緩やかに回復しているが、中東情勢の\n"
              "影響を注視する必要がある。－ \n先行きについては、雇用・所得環境の 改善や各種政策の効果が"
              "緩やかな回復を支え\nることが期待されるものの、中東情勢の影響を注視する必要がある。\n"
              "令和８年11月24日\n内   閣   府  \n\n（注）下線部は先月から変更した部分。 \n")
BODY = FIRST_PAGE + "個人消費 持ち直しの動きに足踏みがみられる \n" * 4


def rdf(items):
    rows = "".join(
        f'<item rdf:about="{url}"><title><![CDATA[ {title} ]]></title><link>{url}</link>'
        f'<dc:creator>内閣府</dc:creator><dc:date>{stamp}</dc:date></item>'
        for url, title, stamp in items)
    return ('<?xml version="1.0" encoding="UTF-8"?><rdf:RDF '
            'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
            'xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<channel rdf:about="https://www.cao.go.jp/"><title>内閣府</title>'
            f'<link>https://www.cao.go.jp/</link></channel>{rows}</rdf:RDF>').encode()


def index_html(rows=(("11月", "2026/1124getsurei/main.pdf"), ("10月", "2026/1027getsurei/main.pdf")),
               heading="月例経済報告"):
    body = "".join(
        f'<tr><th scope="row">{month}</th><td><a href="{href}" class="bulletLink">{month}（PDF形式：306KB）'
        f'<img src="https://www.cao.go.jp/common4/img/ico_pdf.svg" alt="PDF"></a></td>'
        f'<td><a href="2026/{month[:-1]}kaigi.pdf">閣僚会議資料</a></td></tr>' for month, href in rows)
    return (f'<html><body><main id="contents" role="main"><h1>{heading}</h1>'
            f'<table><tr><th scope="col">公表月</th><th scope="col">月例経済報告</th></tr>{body}</table>'
            '</main></body></html>').encode()


class Collector:
    def __init__(self, feed=None, index=None, pdf_payload=b"%PDF-1.7", pdf_body=BODY, pdf_final=None):
        self.files = {
            sources.FEEDS["内閣府"]: feed or rdf([(INDEX, "月例経済報告（11月）", "2026-11-24T16:03:00+09:00")]),
            INDEX: index or index_html(),
        }
        self.pdf_payload, self.pdf_body, self.pdf_final = pdf_payload, pdf_body, pdf_final
        self.requested = []

    def download(self, url, deadline, **kwargs):
        self.requested.append(url)
        if url.endswith(".pdf"):
            return self.pdf_payload, self.pdf_final or url
        return self.files[url], url

    def run(self):
        diagnostics = {}
        with patch.object(sources, "_download", side_effect=self.download), \
                patch.object(sources, "_pdf_text", return_value=self.pdf_body) as pdf:
            records = sources.collect_official_articles(
                NOW, enabled_sources=["内閣府"], clock=lambda: NOW.timestamp(), diagnostics=diagnostics)
        self.pdf_calls = pdf.call_args_list
        return records, diagnostics["内閣府"]


class CabinetOfficeSourceTests(unittest.TestCase):
    def test_monthly_report_pdf_is_read_with_day_precision_and_all_evidence(self):
        collector = Collector()
        records, row = collector.run()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual((record["source"], record["title"], record["url"], record["evidence_url"]),
                         ("内閣府", "月例経済報告（11月）", PDF, PDF))
        self.assertEqual((record["published_date"], record["publication_precision"], record["published_at"]),
                         ("2026-11-24", "day", None))
        self.assertEqual((record["source_scope"], record["attachments_verified"]), (cao.SCOPE, False))
        self.assertTrue(cao.valid_cao_record(record))
        self.assertEqual((row["feed_status"], row["status"], row["errors"]), ("ok", "collected", []))
        self.assertEqual(collector.requested, [sources.FEEDS["内閣府"], INDEX, PDF])
        self.assertTrue(collector.pdf_calls[0].kwargs["allow_empty_password_pdf"])

    def test_only_the_monthly_report_item_on_the_fixed_index_is_a_candidate(self):
        feed = rdf([
            ("https://www5.cao.go.jp/keizai3/getsurei/getsurei-index.html", "月例経済報告（11月）", "2026-11-24T16:03:00+09:00"),
            ("https://www.esri.cao.go.jp/jp/stat/di/di.html", "景気動向指数（令和8年9月分速報からの改訂状況）", "2026-11-24T13:18:00+09:00"),
            ("https://www8.cao.go.jp/kisei-kaikaku/kisei/meeting/committee/261127/agenda.html", "第29回規制改革推進会議", "2026-11-24T13:31:00+09:00"),
            ("https://www.fsc.go.jp/iinkai_annai/annai/annai1044.html", "月例経済報告（11月）", "2026-11-24T14:36:00+09:00"),
            ("https://www.cao.go.jp/consumer/x/index.html ", "月例経済報告（11月）", "2026-11-24T14:36:00+09:00"),
            (INDEX, "月例経済報告について", "2026-11-24T14:36:00+09:00"),
            (INDEX, "【予定】月例経済報告（12月）", "2026-11-24T14:36:00+09:00"),
        ])
        items = sources._feed_items(feed, sources.FEEDS["内閣府"], NOW, date(2026, 11, 24))
        self.assertEqual(items, [{"source": "内閣府", "title": "月例経済報告（11月）", "url": INDEX,
                                  "published_at": None, "published_date": "2026-11-24",
                                  "publication_precision": "day"}])

    def test_feed_time_is_never_kept_and_non_jst_or_malformed_time_is_ignored(self):
        self.assertEqual(cao.feed_publication("2026-11-24T23:59:00+09:00"),
                         {"published_at": None, "published_date": "2026-11-24", "publication_precision": "day"})
        for value in ("2026-11-24T16:03:00Z", "2026-11-24", "Tue, 24 Nov 2026 16:03:00 +0900", "", None):
            self.assertIsNone(cao.feed_publication(value))

    def test_every_disagreement_between_feed_path_row_and_pdf_is_rejected(self):
        cases = {
            "path day differs from feed day": Collector(index=index_html(rows=(("11月", "2026/1125getsurei/main.pdf"),))),
            "row month differs from title": Collector(index=index_html(rows=(("10月", "2026/1124getsurei/main.pdf"),))),
            "wrong year": Collector(index=index_html(rows=(("11月", "2025/1124getsurei/main.pdf"),))),
            "two matching links": Collector(index=index_html(rows=(("11月", "2026/1124getsurei/main.pdf"),
                                                                      ("11月", "2026/1124getsurei/main.pdf")))),
            "foreign pdf": Collector(index=index_html(rows=(("11月", "https://evil.example/2026/1124getsurei/main.pdf"),))),
            "other pdf name": Collector(index=index_html(rows=(("11月", "2026/1124getsurei/other.pdf"),))),
            "wrong page heading": Collector(index=index_html(heading="お知らせ")),
            "pdf date differs": Collector(pdf_body=BODY.replace("11月24日", "11月23日")),
            "pdf month differs": Collector(pdf_body=BODY.replace("（令和８年11月）", "（令和８年10月）")),
            "pdf era year differs": Collector(pdf_body=BODY.replace("（令和８年11月）", "（令和７年11月）")),
            "pdf has no issuer": Collector(pdf_body=BODY.replace("内   閣   府", "別の機関")),
            "pdf has two dates": Collector(pdf_body=BODY.replace("内   閣   府", "内   閣   府 令和８年11月25日")),
            "pdf redirected": Collector(pdf_final=OCT_PDF),
        }
        for name, collector in cases.items():
            with self.subTest(name):
                records, row = collector.run()
                self.assertEqual(records, [])
                self.assertEqual(row["errors"], ["body_or_date_unverified"])

    def test_unverified_item_cannot_become_a_record_without_the_index_row(self):
        records, row = Collector(index=index_html(rows=())).run()
        self.assertEqual((records, row["errors"]), ([], ["body_or_date_unverified"]))

    def test_safe_url_accepts_only_the_index_the_dated_pdf_and_the_feed(self):
        for value in (INDEX, PDF, OCT_PDF, sources.FEEDS["内閣府"]):
            self.assertEqual(sources._safe_url(value), value)
        for value in (PDF + "?x=1", PDF.replace("main.pdf", "kaigi.pdf"), PDF.replace("1124", "1324"),
                      PDF.replace("https:", "http:"), PDF.replace("www5.cao.go.jp", "www5.cao.go.jp:444"),
                      "https://www5.cao.go.jp/keizai3/getsurei/kaigi.html",
                      "https://www.cao.go.jp/consumer/index.html",
                      "https://www.esri.cao.go.jp/jp/stat/di/di.html"):
            self.assertIsNone(sources._safe_url(value))

    def test_stored_record_is_revalidated_and_a_changed_field_is_refused(self):
        record = Collector().run()[0][0]
        self.assertTrue(cao.valid_cao_record(record))
        for key, value in (("url", INDEX), ("url", OCT_PDF), ("title", "月例経済報告（10月）"),
                           ("published_date", "2026-11-25"), ("publication_precision", "second"),
                           ("published_at", 1.0), ("source_scope", "other"),
                           ("publication_evidence", "other"), ("evidence_url", OCT_PDF),
                           ("source", "財務省")):
            with self.subTest(key=key, value=value):
                self.assertFalse(cao.valid_cao_record({**record, key: value}))
        self.assertFalse(cao.valid_cao_record(None))


if __name__ == "__main__":
    unittest.main()
