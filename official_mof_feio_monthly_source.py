"""Evidence for the inspected monthly MOF foreign-exchange operation release.

The release is one sentence (an operation period and an amount), far below the
generic 100-character body minimum. It is accepted only through this narrow,
fail-closed template: visible issuer/dateline/heading, a dated URL, the period
repeated in the title and in the sentence, and an independent official archive
entry for the publication day. Nothing here relaxes the generic body minimum.
"""
from datetime import date, timedelta
from hashlib import sha256
import json
import re
import unicodedata
from urllib.parse import urlsplit

SCOPE = 'official_mof_feio_monthly_html_with_verified_publication_archive_v1'
EVIDENCE = 'feio_monthly_evidence'
HOST = 'www.mof.go.jp'
PATH = re.compile(r'/policy/international_policy/reference/feio/data/monthly/([12]\d{3})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\.html')
_PERIOD = r'令和(元|\d+)年(\d{1,2})月(\d{1,2})日[~〜]令和(元|\d+)年(\d{1,2})月(\d{1,2})日'
_TITLE = re.compile(r'外国為替平衡操作の実施状況\(' + _PERIOD + r'\)')
_AMOUNT = r'(?:0円|(?:[1-9]\d{0,3}|[1-9]\d{0,2}(?:,\d{3})+)兆(?:(?:[1-9]\d{0,3}|[1-9]\d{0,2}(?:,\d{3})+)億)?円|(?:[1-9]\d{0,3}|[1-9]\d{0,2}(?:,\d{3})+)億円)'
_BODY = re.compile(r'○' + _PERIOD + r'における外国為替平衡操作額(' + _AMOUNT + r')')
_AMOUNT_PARTS = re.compile(r'(?:([\d,]+)兆)?(?:([\d,]+)億)?円')
_ARCHIVE = re.compile(r'https://www\.mof\.go\.jp/public_relations/whats_new/([12]\d{3})(0[1-9]|1[0-2])\.html')
_HASH = re.compile(r'[0-9a-f]{64}')
_FIELDS = ('version', 'title_sha256', 'body_sha256', 'published_date', 'publication_precision',
           'canonical_url', 'period_start', 'period_end', 'amount_yen')
MAX_GAP_DAYS = 14
MAX_PERIOD_DAYS = 45


def compact(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value))


def _years(first_era, last_era):
    return [2018 + (1 if value == '元' else int(value)) for value in (first_era, last_era)]


def _period(groups):
    """Return (start, end) dates or None for an impossible calendar date."""
    first_era, first_month, first_day, last_era, last_month, last_day = groups
    first_year, last_year = _years(first_era, last_era)
    try:
        return (date(first_year, int(first_month), int(first_day)),
                date(last_year, int(last_month), int(last_day)))
    except ValueError:
        return None


def title_period(title):
    match = _TITLE.fullmatch(compact(title)) if isinstance(title, str) else None
    return _period(match.groups()) if match else None


def body_details(body):
    """The sentence's period and amount (yen), or None for any other text."""
    match = _BODY.fullmatch(compact(body)) if isinstance(body, str) else None
    if not match:
        return None
    period = _period(match.groups()[:6])
    if period is None:
        return None
    amount = match.group(7)
    parts = _AMOUNT_PARTS.fullmatch(amount) if amount != '0円' else None
    if amount == '0円':
        yen = 0
    elif parts and (parts.group(1) or parts.group(2)):
        yen = (int((parts.group(1) or '0').replace(',', '')) * 10 ** 12
               + int((parts.group(2) or '0').replace(',', '')) * 10 ** 8)
    else:
        return None
    return {'period_start': period[0].isoformat(), 'period_end': period[1].isoformat(), 'amount_yen': yen}


def period_is_plausible(start, end, published):
    return (start <= end < published and (published - end) <= timedelta(days=MAX_GAP_DAYS)
            and (end - start) <= timedelta(days=MAX_PERIOD_DAYS))


def content_proof_sha256(proof):
    value = {key: proof[key] for key in _FIELDS}
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf-8')).hexdigest()


def amount_yen(row):
    """Amount in yen for a valid record, otherwise None."""
    return row[EVIDENCE]['amount_yen'] if valid_feio_monthly_record(row) else None


def valid_feio_monthly_record(value):
    if not isinstance(value, dict) or value.get('source_scope') != SCOPE or value.get('source') != '財務省':
        return False
    proof, url = value.get(EVIDENCE), value.get('url')
    body, title = value.get('body'), value.get('title')
    if (not isinstance(proof, dict) or set(proof) != set(_FIELDS) | {'verified_content_sha256'}
            or not isinstance(url, str) or value.get('evidence_url') != url
            or not isinstance(body, str) or not isinstance(title, str)):
        return False
    parsed = urlsplit(url)
    path = PATH.fullmatch(parsed.path)
    if (parsed.scheme != 'https' or parsed.hostname != HOST or parsed.port is not None
            or parsed.query or parsed.fragment or not path or proof.get('canonical_url') != url):
        return False
    try:
        published = date(int(path[1]), int(path[2]), int(path[3]))
    except ValueError:
        return False
    details, period = body_details(body), title_period(title)
    if (details is None or period is None
            or (details['period_start'], details['period_end']) != (period[0].isoformat(), period[1].isoformat())
            or not period_is_plausible(period[0], period[1], published)
            or value.get('published_date') != published.isoformat()
            or value.get('published_at') is not None or 'published_at' not in value
            or value.get('publication_precision') != 'day'):
        return False
    body_hash = sha256(body.encode('utf-8')).hexdigest()
    expected = {'version': 1, 'title_sha256': sha256(title.encode('utf-8')).hexdigest(),
                'body_sha256': body_hash, 'published_date': published.isoformat(),
                'publication_precision': 'day', 'canonical_url': url, **details}
    if (value.get('body_sha256') != body_hash
            or any(proof.get(key) != expected[key] for key in expected)
            or proof.get('verified_content_sha256') != content_proof_sha256(proof)
            or not _HASH.fullmatch(str(proof.get('verified_content_sha256')))):
        return False
    archive = value.get('publication_evidence')
    if not isinstance(archive, dict) or set(archive) != {'url', 'published_date', 'title', 'html_sha256'}:
        return False
    month = _ARCHIVE.fullmatch(str(archive.get('url')))
    return bool(month and (int(month[1]), int(month[2])) == (published.year, published.month)
                and archive['published_date'] == published.isoformat() and archive['title'] == title
                and _HASH.fullmatch(str(archive['html_sha256'])))
