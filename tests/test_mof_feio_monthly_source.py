"""Inspected MOF monthly FEIO structure with fictional values; no AI/network."""
from copy import deepcopy
from datetime import date, datetime
from html import escape
from unittest import TestCase
from unittest.mock import patch

import official_news_sources as sources
from official_mof_feio_monthly_source import (EVIDENCE, SCOPE, body_details, title_period,
                                              valid_feio_monthly_record)


class MofFeioMonthlySourceTests(TestCase):
    url = 'https://www.mof.go.jp/policy/international_policy/reference/feio/data/monthly/20261130.html'
    archive_url = 'https://www.mof.go.jp/public_relations/whats_new/202611.html'
    title = '外国為替平衡操作の実施状況(令和8年10月29日～令和8年11月26日)'
    now = datetime(2026, 11, 30, 19, 30, tzinfo=sources.JST)

    def sentence(self, amount='0円', period='令和8年10月29日～令和8年11月26日'):
        return '○' + period + 'における外国為替平衡操作額<span>　　　　　　　　　　' + amount + '</span>'

    def block(self, amount='0円', period='令和8年10月29日～令和8年11月26日', extra=''):
        return '<p>&nbsp;</p><div><p>' + self.sentence(amount, period) + '</p></div>' + extra

    def item(self, *, url=None, title=None, day='2026-11-30'):
        return {'source': '財務省', 'url': url or self.url, 'title': title or self.title,
                **sources._publication(day + 'T19:00:00+09:00')}

    def html(self, *, meta='2026-11-17', dateline='令和8年11月30日', publisher='財務省',
             heading=None, subtitle=None, body=None, canonical=None, aside='<aside class="contact-box"></aside>'):
        heading = self.title if heading is None else heading
        subtitle = heading if subtitle is None else subtitle
        date_html = '' if dateline is None else '<p class="text-right">' + escape(dateline) + '</p>'
        meta_html = '' if meta is None else '<meta name="date" content="' + escape(meta) + '">'
        original = self.url if canonical is None else canonical
        return ('<html><head><meta charset="utf-8">' + meta_html
                + '<link rel="canonical" href="' + escape(original) + '">'
                + '<meta property="og:url" content="' + escape(original) + '"></head>'
                + '<main id="main"><h1>' + escape(heading) + '</h1>'
                + '<section class="content-section">' + date_html
                + '<p class="text-right">' + escape(publisher) + '</p><h2>'
                + escape(subtitle) + '</h2><div class="unique-block">'
                + (self.block() if body is None else body) + '</div>' + aside
                + '</section></main></html>').encode()

    def archive(self, *, day='令和8年11月30日（月曜日）', title=None, url=None,
                category='international', label='国際政策', duplicate=False):
        entry = ('<li class="information-item"><a class="information-item-inner" href="'
                 + escape(url or self.url) + '"><span class="information-item-label label -'
                 + category + '">' + label + '</span><div class="information-item-content"><p>'
                 + escape(title or self.title) + '</p></div></a></li>')
        return ('<html><meta charset="utf-8"><main id="main"><h1>令和8年（2026年）新着情報：11月</h1>'
                + '<section><h3>' + escape(day) + '</h3><ul class="information">'
                + entry + (entry if duplicate else '') + '</ul></section></main></html>').encode()

    def extract(self, *, html=None, archive=None, item=None, final=None):
        item = item or self.item()
        with patch.object(sources, '_download', return_value=(archive or self.archive(), self.archive_url)) as fetch:
            row = sources._extract_article(html or self.html(), item, final or item['url'], self.now,
                date(2026, 11, 30), observed_at=self.now.timestamp(), deadline=12345)
        return row, fetch

    def test_the_inspected_short_template_is_accepted_with_independent_archive_evidence(self):
        row, fetch = self.extract()
        self.assertIsNotNone(row)
        self.assertEqual(row['source_scope'], SCOPE)
        self.assertEqual(row['published_date'], '2026-11-30')
        self.assertIsNone(row['published_at'])
        self.assertEqual(row['publication_precision'], 'day')
        self.assertEqual(row['page_metadata_date'], '2026-11-17')
        self.assertEqual(row['publication_evidence']['url'], self.archive_url)
        self.assertEqual(row[EVIDENCE]['amount_yen'], 0)
        self.assertEqual(row[EVIDENCE]['period_end'], '2026-11-26')
        self.assertLess(len(row['body']), 100)
        self.assertTrue(valid_feio_monthly_record(row))
        fetch.assert_called_once()

    def test_a_real_amount_is_read_exactly_in_yen(self):
        row, _ = self.extract(html=self.html(body=self.block('1兆2,345億円')))
        self.assertEqual(row[EVIDENCE]['amount_yen'], 1_234_500_000_000)
        row, _ = self.extract(html=self.html(body=self.block('3,449億円')))
        self.assertEqual(row[EVIDENCE]['amount_yen'], 344_900_000_000)
        row, _ = self.extract(html=self.html(body=self.block('15兆円')))
        self.assertEqual(row[EVIDENCE]['amount_yen'], 15 * 10 ** 12)

    def test_full_width_digits_mean_the_same_amount_after_unicode_normalisation(self):
        row, _ = self.extract(html=self.html(body=self.block('０円')))
        self.assertEqual(row[EVIDENCE]['amount_yen'], 0)
        self.assertTrue(valid_feio_monthly_record(row))

    def test_malformed_amounts_or_extra_text_are_rejected_before_any_archive_request(self):
        for amount in ['', '00円', '1,2345億円', '兆億円', '億円', '1億', '-1億円', '12.5億円',
                       '1億円以上', '約1億円']:
            with self.subTest(amount=amount):
                row, fetch = self.extract(html=self.html(body=self.block(amount)))
                self.assertIsNone(row)
                fetch.assert_not_called()
        for body in [self.block(extra='<p>別の補足文です。</p>'),
                     self.block(extra='<table><tr><td>表</td></tr></table>'),
                     self.block(extra='<a href="/x.html">参考</a>'),
                     '<p>' + self.sentence() + '</p><p>' + self.sentence() + '</p>',
                     '<p>外国為替平衡操作額 0円</p>']:
            with self.subTest(body=body):
                row, fetch = self.extract(html=self.html(body=body))
                self.assertIsNone(row)
                fetch.assert_not_called()

    def test_period_must_match_between_title_heading_and_sentence_and_be_plausible(self):
        other = '令和8年10月28日～令和8年11月26日'
        cases = [dict(html=self.html(body=self.block(period=other))),
                 dict(html=self.html(subtitle=self.title.replace('10月29日', '10月28日'))),
                 dict(html=self.html(heading=self.title.replace('11月26日', '11月27日'))),
                 dict(item=self.item(title=self.title.replace('11月26日', '11月27日'))),
                 # period ends after publication / far before publication / reversed
                 dict(html=self.html(body=self.block(period='令和8年10月29日～令和8年12月1日'),
                                     heading=self.title.replace('11月26日', '12月1日'),
                                     subtitle=self.title.replace('11月26日', '12月1日')),
                      item=self.item(title=self.title.replace('11月26日', '12月1日'))),
                 dict(html=self.html(body=self.block(period='令和8年9月1日～令和8年10月1日'),
                                     heading=self.title.replace('10月29日', '9月1日').replace('11月26日', '10月1日'),
                                     subtitle=self.title.replace('10月29日', '9月1日').replace('11月26日', '10月1日')),
                      item=self.item(title=self.title.replace('10月29日', '9月1日').replace('11月26日', '10月1日'))),
                 dict(html=self.html(body=self.block(period='令和8年11月26日～令和8年10月29日'),
                                     heading='外国為替平衡操作の実施状況(令和8年11月26日～令和8年10月29日)',
                                     subtitle='外国為替平衡操作の実施状況(令和8年11月26日～令和8年10月29日)'),
                      item=self.item(title='外国為替平衡操作の実施状況(令和8年11月26日～令和8年10月29日)')),
                 dict(item=self.item(title='外国為替平衡操作の実施状況(令和8年2月30日～令和8年11月26日)'))]
        for case in cases:
            with self.subTest(case=case):
                row, fetch = self.extract(**case)
                self.assertIsNone(row)
                fetch.assert_not_called()

    def test_visible_dateline_issuer_url_day_and_canonical_must_all_agree(self):
        cases = [dict(html=self.html(dateline=None)), dict(html=self.html(dateline='令和8年11月29日')),
                 dict(html=self.html(dateline='令和8年12月1日')), dict(html=self.html(publisher='別の発行元')),
                 dict(html=self.html(meta='2026-12-01')), dict(html=self.html(meta='invalid')),
                 dict(html=self.html(canonical=self.url.replace('20261130', '20261129'))),
                 dict(item=self.item(day='2026-11-29')),
                 dict(item=self.item(url=self.url.replace('20261130', '20261129'))),
                 dict(item=self.item(url=self.url.replace('/monthly/', '/quarter/'))),
                 dict(final=self.url.replace('20261130', '20261129'))]
        for case in cases:
            with self.subTest(case=case):
                row, fetch = self.extract(**case)
                self.assertIsNone(row)
                fetch.assert_not_called()

    def test_hidden_or_duplicate_structures_do_not_establish_release_provenance(self):
        original = self.html()
        for html in [original.replace(b'<main id="main">', b'<main id="main" hidden>'),
                     original.replace(b'<h1>', b'<h1 hidden>'),
                     original.replace(b'<p class="text-right">', b'<p hidden class="text-right">', 1),
                     original.replace(b'<h2>', b'<h2 aria-hidden="true">'),
                     original.replace(b'<div class="unique-block">', b'<div hidden class="unique-block">'),
                     original.replace(b'</h1>', b'</h1><h1>duplicate</h1>'),
                     original.replace(b'</section>', b'<div class="unique-block">duplicate</div></section>'),
                     self.html(aside='<p>未知の追加要素</p>')]:
            with self.subTest(html=html):
                row, fetch = self.extract(html=html)
                self.assertIsNone(row)
                fetch.assert_not_called()

    def test_archive_requires_exact_unique_visible_category_title_url_and_day(self):
        for archive in [self.archive(duplicate=True), self.archive(title='別の資料'),
                        self.archive(url=self.url.replace('20261130', '20261129')),
                        self.archive(category='conference', label='会見等'),
                        self.archive(day='令和8年11月29日（日曜日）'),
                        self.archive(day='令和8年11月30日（火曜日）')]:
            with self.subTest(archive=archive):
                row, fetch = self.extract(archive=archive)
                self.assertIsNone(row)
                fetch.assert_called_once()

    def test_archive_title_may_use_the_archive_spacing_and_fullwidth_marks(self):
        archive_title = '外国為替平衡操作の実施状況 （令和8年10月29日～令和8年11月26日）'
        row, _ = self.extract(archive=self.archive(title=archive_title))
        self.assertIsNotNone(row)
        self.assertEqual(row['publication_evidence']['title'], self.title)

    def test_proof_and_record_cannot_be_forged_or_edited_after_verification(self):
        row, _ = self.extract()
        self.assertTrue(valid_feio_monthly_record(row))
        mutations = [
            lambda value: value.update(body=value['body'].replace('0円', '9兆円')),
            lambda value: value.update(title=value['title'].replace('11月26日', '11月25日')),
            lambda value: value.update(published_date='2026-11-29'),
            lambda value: value.update(published_at=1.0),
            lambda value: value.update(publication_precision='minute'),
            lambda value: value.update(url=value['url'].replace('20261130', '20261129')),
            lambda value: value.update(evidence_url=value['url'] + '?x=1'),
            lambda value: value.update(source='日本銀行'),
            lambda value: value.update(source_scope='other'),
            lambda value: value.update(body_sha256='0' * 64),
            lambda value: value[EVIDENCE].update(amount_yen=1),
            lambda value: value[EVIDENCE].update(period_end='2026-11-27'),
            lambda value: value[EVIDENCE].update(verified_content_sha256='0' * 64),
            lambda value: value[EVIDENCE].update(extra=1),
            lambda value: value[EVIDENCE].pop('amount_yen'),
            lambda value: value['publication_evidence'].update(url='https://www.mof.go.jp/public_relations/whats_new/202610.html'),
            lambda value: value['publication_evidence'].update(published_date='2026-11-29'),
            lambda value: value['publication_evidence'].update(title='別の資料'),
            lambda value: value['publication_evidence'].update(html_sha256='xyz'),
            lambda value: value.pop('publication_evidence'),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                value = deepcopy(row)
                mutate(value)
                self.assertFalse(valid_feio_monthly_record(value))

    def test_helpers_reject_unrelated_text(self):
        self.assertIsNone(title_period('外国為替平衡操作の実施状況(令和8年7月～令和8年9月)'))
        self.assertIsNone(body_details('○令和8年10月29日～令和8年11月26日における外国為替平衡操作額'))
        self.assertIsNone(body_details(None))
        self.assertEqual(body_details('○令和8年10月29日～令和8年11月26日における外国為替平衡操作額 0円')['amount_yen'], 0)

    def test_the_generic_minimum_and_other_short_templates_are_untouched(self):
        # The same one-sentence body on any other MOF page still fails.
        other_url = self.url.replace('/feio/data/monthly/20261130.html', '/other/20261130.html')
        row, fetch = self.extract(item=self.item(url=other_url), html=self.html(canonical=other_url))
        self.assertIsNone(row)
        fetch.assert_not_called()

    def verified_row(self, **changes):
        row, _ = self.extract(**changes)
        row['body_verified_at'] = row['observed_at']
        return row

    def test_cache_accepts_the_verified_record_and_never_a_marked_but_invalid_one(self):
        from official_news_cache import _article
        row = self.verified_row()
        now = self.now.timestamp() + 1
        restored = _article(deepcopy(row), now)
        self.assertEqual(restored['body'], row['body'])
        self.assertEqual(restored[EVIDENCE], row[EVIDENCE])
        self.assertEqual(restored['publication_evidence'], row['publication_evidence'])
        for mutate in (lambda value: value[EVIDENCE].update(amount_yen=5),
                       lambda value: value.pop(EVIDENCE),
                       lambda value: value.update(source_scope='other'),
                       lambda value: value.pop('publication_evidence')):
            with self.subTest(mutation=mutate):
                value = deepcopy(row)
                mutate(value)
                with self.assertRaises(ValueError):
                    _article(value, now)

    def test_short_scope_cannot_be_borrowed_by_a_generic_short_body(self):
        from official_news_cache import _article
        row = self.verified_row()
        row['body'] = '短い本文です。' * 3
        row['body_sha256'] = sources.sha256(row['body'].encode()).hexdigest()
        with self.assertRaises(ValueError):
            _article(row, self.now.timestamp() + 1)

    def test_intraday_selection_treats_only_a_real_amount_as_a_policy_result(self):
        from intraday_news_runtime import importance
        self.assertIsNone(importance(self.verified_row()))
        real = self.verified_row(html=self.html(body=self.block('1兆2,345億円')))
        self.assertEqual(importance(real), 'fiscal_policy')
        forged = deepcopy(real)
        forged[EVIDENCE]['amount_yen'] = 0
        self.assertIsNone(importance(forged))

    def test_morning_producer_accepts_the_verified_record_and_rejects_tampering(self):
        import daily_news_producer as producer
        from morning_news_window import morning_window
        row = self.verified_row(html=self.html(body=self.block('1兆2,345億円')))
        now = datetime(2026, 12, 1, 7, 40, tzinfo=sources.JST).timestamp()
        window = morning_window(now)
        clean = producer._official_articles([deepcopy(row)], window, now)
        self.assertEqual(clean[0]['body'], row['body'])
        self.assertEqual(clean[0][EVIDENCE], row[EVIDENCE])
        for mutate in (lambda value: value[EVIDENCE].update(amount_yen=0),
                       lambda value: value.update(body=value['body'].replace('1兆2,345億円', '9兆円')),
                       lambda value: value.pop(EVIDENCE)):
            with self.subTest(mutation=mutate):
                value = deepcopy(row)
                mutate(value)
                with self.assertRaises(Exception):
                    producer._official_articles([value], window, now)
