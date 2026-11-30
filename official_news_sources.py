"""Bounded public-document collection from fixed Japanese official sites.

No AI, publication, database, or LINE operations occur here. Callers must apply
their source-use policy before enabling collection. Date-only releases keep
published_at=None; retrieval time is never substituted for publication time.
"""
from calendar import monthrange
from datetime import date, datetime, time as daytime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from itertools import zip_longest
import math
import json
import re
import subprocess
import sys
import time
import unicodedata
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import requests

from daily_news_sources import (JST, _Document, _PinnedHTTPSAdapter, _public_ip,
                                _parallel, _jsonld)
import official_fsa_source as fsa_source
import official_cao_source as cao_source
import official_mhlw_source as mhlw_source
import official_mof_feio_monthly_source as feio_monthly
from official_mof_short_source import (MOF_SUPPORTING_PDFS, SCOPE as MOF_SHORT_SCOPE, SHORT_EVIDENCE,
                                     content_proof_sha256, short_body_details, valid_short_mof_record)

FEEDS = {
    "総務省統計局": "https://www.stat.go.jp/whatsnew/news.rdf",
    "財務省": "https://www.mof.go.jp/news.rss",
    "日本銀行": "https://www.boj.or.jp/rss/whatsnew.xml",
    "金融庁": fsa_source.FEED_URL,
    "内閣府": cao_source.FEED_URL,
    "厚生労働省": mhlw_source.FEED_URL,
}
HOSTS = {"www.stat.go.jp": "総務省統計局", "www.mof.go.jp": "財務省", "www.boj.or.jp": "日本銀行",
         "www.fsa.go.jp": "金融庁", cao_source.FEED_HOST: "内閣府", cao_source.ARTICLE_HOST: "内閣府",
         mhlw_source.HOST: "厚生労働省"}
MAX_BYTES = 2_000_000
MAX_BODY_CHARS = 30_000
# Official statistical points can be shorter than a newspaper article (the
# verified employment release is 188 characters). A real result container,
# title and corroborated original date are required in addition to this floor.
MIN_BODY_CHARS = 100
MAX_FEED_ITEMS = 120
MAX_CANDIDATES = 20
MAX_ARTICLES = 8
COLLECTION_SECONDS = 55
REQUEST_SECONDS = 12
MAX_REDIRECTS = 3
MAX_PDF_PAGES = 20
PDF_SECONDS = 8
_EXCLUDED_TITLE = re.compile(r"入札|採用|募集|調達|公募|発行予定|公表予定|発表予定|開催予定|予定一覧|スケジュール|カレンダー")
_STATS_TOPIC = re.compile(r"労働力調査|消費者物価指数|家計調査|消費動向指数")
_MOF_TOPIC = re.compile(r"財務大臣|経済|景気|財政|予算|税制|税収|租税|国際収支|貿易|為替|金融|補助金|基金|財政投融資|法人企業")
# Deliberately exclude meeting minutes/opinions, speeches, schedules, reference
# slides and individual operation-rule amendments from policy decisions.
_BOJ_TOPIC = re.compile(r"^(?:金融市場調節方針(?:の変更)?について|当面の金融政策運営について)$")
_BLOCKED = {"script", "style", "nav", "footer", "aside", "form", "noscript", "button"}
_BLOCKS = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "li", "tr", "br", "dt", "dd"}
_EXCLUDED_CLASS = re.compile(r"(?:^|[-_\s])(?:breadcrumb|share|social|related|plugin|pagetop|print)(?:$|[-_\s])", re.I)
_JAPANESE_DATE = r"(?:(\d{4})年|令和(元|\d+)年)(\d{1,2})月(\d{1,2})日"


def _article_path(host, path):
    if host == "www.fsa.go.jp":
        return fsa_source.article_path(path)
    if host == cao_source.ARTICLE_HOST:
        return cao_source.article_path(path)
    if host == mhlw_source.HOST:
        return mhlw_source.article_path(path)
    if host == "www.boj.or.jp":
        return bool(re.fullmatch(r"/mopo/mpmdeci/(?:state_\d{4}/k\d{6}[a-z]?\.html?|mpr_\d{4}/k\d{6}[a-z]?\.pdf)", path))
    if host == "www.stat.go.jp":
        return bool(re.fullmatch(r"/data/(?:roudou|kakei|cpi)/sokuhou/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.html?", path)
                    or path == "/data/kouri/doukou/3.html")
    if host != "www.mof.go.jp":
        return False
    if re.search(r"/(?:auction|procurement|recruit|schedule|calendar|application-contact)/", path):
        return False
    return bool(re.fullmatch(r"/public_relations/conference/my\d{8}[a-z]?\.html", path)
                or re.fullmatch(r"/policy/(?:budget|tax_policy|international_policy|financial_system|filp)/(?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_-]+\.html?", path)
                or re.fullmatch(r"/policy/exchequer/reference/receipts_payments/[A-Za-z0-9_-]*gaiyo\.html?", path))


def _mof_archive_path(path):
    return bool(re.fullmatch(r"/public_relations/whats_new/[12]\d{3}(?:0[1-9]|1[0-2])\.html", path))


def _mof_exchange_assets_workbook_path(path):
    match = re.fullmatch(r"/policy/international_policy/reference/gaitametokkai/"
                         r"gaitametokkai_([12]\d{7})\.xlsx", path)
    if not match:
        return False
    try:
        datetime.strptime(match[1], "%Y%m%d")
        return True
    except ValueError:
        return False


def _safe_url(value, *, base=None, allow_supporting_pdf=False, allow_publication_archive=False,
              allow_mof_exchange_assets_workbook=False):
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    if any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(urljoin(base, value) if base else value)
        host = (parsed.hostname or "").lower()
        # BOJ's official HTTPS RSS currently supplies HTTP article links. Only
        # its exact approved host/path can be upgraded; no HTTP request is sent.
        scheme_ok = parsed.scheme.lower() == "https" or (
            parsed.scheme.lower() == "http" and host == "www.boj.or.jp"
            and parsed.port is None and _article_path(host, parsed.path))
        if (not scheme_ok or host not in HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.query):
            return None
        normalized = urlunsplit(("https", host, parsed.path, "", ""))
        supporting_pdf = (allow_supporting_pdf and host == "www.mof.go.jp" and
                          any(parsed.path == item["path"] for item in MOF_SUPPORTING_PDFS.values()))
        publication_archive = (allow_publication_archive and host == "www.mof.go.jp"
                               and _mof_archive_path(parsed.path))
        exchange_assets_workbook = (allow_mof_exchange_assets_workbook and host == "www.mof.go.jp"
                                    and _mof_exchange_assets_workbook_path(parsed.path))
        return normalized if (normalized in FEEDS.values() or _article_path(host, parsed.path)
                              or supporting_pdf or publication_archive or exchange_assets_workbook) else None
    except (ValueError, UnicodeError):
        return None


def _download(url, deadline, *, max_bytes=None, supporting_pdf=False, publication_archive=False,
              mof_exchange_assets_workbook=False):
    """Pinned-IP HTTPS; redirects stay on the same explicitly approved host."""
    if sum(bool(value) for value in (supporting_pdf, publication_archive, mof_exchange_assets_workbook)) > 1:
        raise ValueError("unapproved_source")
    current = _safe_url(url, allow_supporting_pdf=supporting_pdf,
                        allow_publication_archive=publication_archive,
                        allow_mof_exchange_assets_workbook=mof_exchange_assets_workbook)
    if not current:
        raise ValueError("unapproved_source")
    host = urlsplit(current).hostname
    supporting_url = current if supporting_pdf and host == "www.mof.go.jp" and current.endswith(".pdf") else None
    if supporting_pdf and supporting_url is None:
        raise ValueError("unapproved_source")
    archive_url = current if publication_archive and host == "www.mof.go.jp" and _mof_archive_path(urlsplit(current).path) else None
    if publication_archive and (archive_url is None or supporting_pdf):
        raise ValueError("unapproved_source")
    workbook_url = current if (mof_exchange_assets_workbook and host == "www.mof.go.jp"
                               and _mof_exchange_assets_workbook_path(urlsplit(current).path)) else None
    if mof_exchange_assets_workbook and workbook_url is None:
        raise ValueError("unapproved_source")
    maximum = MAX_BYTES if max_bytes is None else min(MAX_BYTES, max_bytes)
    if type(maximum) is not int or maximum <= 0:
        raise ValueError("source_size_limit")
    limit, seen = min(deadline, time.monotonic() + REQUEST_SECONDS), set()
    for hop in range(MAX_REDIRECTS + 1):
        if current in seen or time.monotonic() >= limit:
            raise ValueError("source_time_limit")
        seen.add(current)
        address = _public_ip(host)
        remaining = limit - time.monotonic()
        if remaining <= 0:
            raise ValueError("source_time_limit")
        with requests.Session() as session:
            session.trust_env = False
            session.mount("https://", _PinnedHTTPSAdapter(host, address))
            with session.get(current, allow_redirects=False, stream=True, verify=True,
                             timeout=(min(3, remaining), min(4, remaining)),
                             headers={"User-Agent": "EconomicNewsOfficialCollector/1.0",
                                      "Accept": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                                                 if workbook_url else
                                                 "text/html,application/xml,application/rss+xml,application/rdf+xml,application/pdf"),
                                      "Accept-Encoding": "identity", "Host": host}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    redirect = _safe_url(response.headers.get("Location", ""), base=current,
                                         allow_supporting_pdf=supporting_pdf,
                                         allow_publication_archive=publication_archive,
                                         allow_mof_exchange_assets_workbook=mof_exchange_assets_workbook)
                    if (hop == MAX_REDIRECTS or not redirect or urlsplit(redirect).hostname != host
                            or host in (cao_source.ARTICLE_HOST, mhlw_source.HOST)
                            or (supporting_url is not None and redirect != supporting_url)
                            or (archive_url is not None and redirect != archive_url)
                            or (workbook_url is not None and redirect != workbook_url)):
                        raise ValueError("unapproved_redirect")
                    current = redirect
                    continue
                if response.status_code != 200:
                    raise ValueError("source_unavailable")
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
                is_pdf = ((host in ("www.boj.or.jp", cao_source.ARTICLE_HOST, mhlw_source.HOST) and urlsplit(current).path.endswith(".pdf"))
                          or supporting_url is not None)
                expected = ({"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
                            if workbook_url else {"application/pdf"} if is_pdf else {"text/html", "application/xhtml+xml"} if archive_url else {
                    "text/html", "application/xhtml+xml", "application/xml", "text/xml",
                    "application/rss+xml", "application/rdf+xml", "application/atom+xml"})
                if mime not in expected:
                    raise ValueError("source_content_type")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdecimal() or int(length) > maximum):
                    raise ValueError("source_size_limit")
                content = bytearray()
                while True:
                    chunk = response.raw.read1(4096, decode_content=True)
                    if time.monotonic() >= limit or len(content) + len(chunk) > maximum:
                        raise ValueError("source_size_or_time_limit")
                    if not chunk:
                        return bytes(content), current
                    content.extend(chunk)
    raise ValueError("source_redirect_limit")


def _decode(payload):
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise ValueError("invalid_source_bytes")
    match = re.search(rb'(?:charset|encoding)\s*=\s*[\x22\x27]?([A-Za-z0-9_-]+)', payload[:4096], re.I)
    encoding = match.group(1).decode("ascii").lower().replace("-", "_") if match else "utf_8"
    aliases = {"shift_jis": "cp932", "sjis": "cp932", "windows_31j": "cp932",
               "utf8": "utf_8", "utf_8": "utf_8", "cp932": "cp932", "euc_jp": "euc_jp"}
    if encoding not in aliases:
        raise ValueError("unsupported_source_encoding")
    return payload.decode(aliases[encoding])


def _publication(value):
    """Return explicit date/precision; never turn a date-only value into time."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{4}[-/]\d{2}[-/]\d{2}", value):
            day = date.fromisoformat(value.replace("/", "-"))
            return {"published_at": None, "published_date": day.isoformat(), "publication_precision": "day"}
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            return None
        return {"published_at": parsed.timestamp(), "published_date": parsed.astimezone(JST).date().isoformat(),
                "publication_precision": "second"}
    except (ValueError, TypeError, OverflowError):
        return None


def _agree(values):
    if not values or any(value is None for value in values):
        return None
    if len({value["published_date"] for value in values}) != 1:
        return None
    precise = [value for value in values if value["publication_precision"] == "second"]
    if precise and len({value["published_at"] for value in precise}) != 1:
        return None
    return dict(precise[0] if precise else values[0])


def _now(value):
    if value is None:
        return datetime.now(timezone.utc)
    if type(value) in (float, int) and math.isfinite(value):
        return datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    raise ValueError("now_requires_aware_time")


def _since(value, now):
    if value is None:
        return now.astimezone(JST).date()
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    return _now(value)


def _in_window(publication, now, since):
    day = date.fromisoformat(publication["published_date"])
    today = now.astimezone(JST).date()
    if day > today:
        return False
    stamp = publication["published_at"]
    if stamp is not None and stamp > now.timestamp():
        return False
    if type(since) is date:
        return day >= since
    if stamp is not None:
        return stamp >= since.timestamp()
    boundary = since.astimezone(JST)
    # A same-day date-only release does not prove it appeared after an 08:00
    # cutoff. Include it only for an explicit whole-day boundary.
    return day > boundary.date() or (day == boundary.date() and boundary.time() == daytime())


def _feed_items(payload, feed_url, now, since):
    text = _decode(payload)
    if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        raise ValueError("unsupported_feed_declaration")
    root = ElementTree.fromstring(text)
    if root.tag == "rss":
        valid_feed = len(root.findall("channel")) == 1
    elif root.tag == "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF":
        valid_feed = len(root.findall("{http://purl.org/rss/1.0/}channel")) == 1
    else:
        valid_feed = root.tag == "{http://www.w3.org/2005/Atom}feed"
    if not valid_feed:
        raise ValueError("unsupported_feed_structure")
    items, scanned = [], 0
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        if scanned >= MAX_FEED_ITEMS:
            break
        scanned += 1
        fields = {}
        for child in node:
            name = child.tag.rsplit("}", 1)[-1]
            fields.setdefault(name, []).append(child)
        title = " ".join("".join(fields.get("title", [ElementTree.Element("empty")])[0].itertext()).split())
        links = fields.get("link", [])
        raw_url = next((element.attrib.get("href") or element.text for element in links
                        if element.attrib.get("rel", "alternate") == "alternate"), None)
        url = _safe_url(raw_url, base=feed_url)
        dates = ["".join(element.itertext()) for key in ("pubDate", "date", "published")
                 for element in fields.get(key, [])]
        host = urlsplit(feed_url).hostname
        article_host = cao_source.ARTICLE_HOST if host == cao_source.FEED_HOST else host
        feed_reader = (fsa_source.feed_publication if host == "www.fsa.go.jp"
                       else cao_source.feed_publication if host == cao_source.FEED_HOST
                       else mhlw_source.feed_publication if host == mhlw_source.HOST else _publication)
        publication = _agree([feed_reader(value) for value in dates])
        topic = {"www.stat.go.jp": _STATS_TOPIC, "www.mof.go.jp": _MOF_TOPIC,
                 "www.boj.or.jp": _BOJ_TOPIC}.get(host)
        topic_matches = (fsa_source.eligible_title(title) if host == "www.fsa.go.jp"
                         else cao_source.eligible_title(title) if host == cao_source.FEED_HOST
                         else mhlw_source.eligible_title(title) if host == mhlw_source.HOST
                         else topic is not None and topic.search(title))
        if (not url or urlsplit(url).hostname != article_host
                or not _article_path(article_host, urlsplit(url).path)
                or host == cao_source.FEED_HOST and urlsplit(url).path != cao_source.INDEX_PATH
                or host == mhlw_source.HOST and (mhlw_source.page_month(urlsplit(url).path)
                                                 != mhlw_source.title_month(title))
                or not title or len(title) > 1000 or _EXCLUDED_TITLE.search(title)
                or not topic_matches
                or not publication or not _in_window(publication, now, since)):
            continue
        items.append({"source": HOSTS[article_host], "title": title, "url": url, **publication})
    return items


def _descends(node, ancestor):
    while node is not None:
        if node is ancestor:
            return True
        node = node.parent
    return False


def _visible_content(node):
    """Reject explicit hidden/auxiliary containers and their ancestors."""
    while node is not None:
        if (node.tag in _BLOCKED or _EXCLUDED_CLASS.search(node.attrs.get("class", ""))
                or "hidden" in node.attrs or node.attrs.get("aria-hidden", "").lower() == "true"
                or re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)",
                             node.attrs.get("style", ""), re.I)):
            return False
        node = node.parent
    return True


def _visible_subtree(node, *, skipped_tags=frozenset()):
    """Require visible evidence throughout an explicitly verified template."""
    pending = [node]
    while pending:
        current = pending.pop()
        if current is not node and (current.tag in _BLOCKED or current.tag in skipped_tags):
            continue
        if not _visible_content(current):
            return False
        pending.extend(child for child in current.children if not isinstance(child, str))
    return True


def _body_text(node, *, excluded_classes=frozenset(), excluded_tags=frozenset()):
    parts, pending = [], [node]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            parts.append(item)
            continue
        if (item.tag in _BLOCKED or item.tag in excluded_tags
                or _EXCLUDED_CLASS.search(item.attrs.get("class", ""))
                or excluded_classes.intersection(item.attrs.get("class", "").split())):
            continue
        separator = "\n" if item.tag in _BLOCKS else " " if item.tag in ("td", "th") else ""
        parts.append(separator)
        pending.append(separator)
        pending.extend(reversed(item.children))
    return "\n".join(line for value in "".join(parts).splitlines() if (line := " ".join(value.split())))


def _html_dates(document, body, *, exclude_date_meta=False):
    dates = []
    for node in document.nodes:
        name = (node.attrs.get("property") or node.attrs.get("name") or "").lower()
        if exclude_date_meta and name == "date":
            continue
        if node.tag == "meta" and name in ("date", "datepublished", "pubdate", "article:published_time"):
            dates.append(_publication(node.attrs.get("content", "")))
    for obj in _jsonld(document):
        if obj.get("datePublished") is not None:
            dates.append(_publication(obj["datePublished"]))
    for pattern in (_JAPANESE_DATE + r"\s*(?:公表|公開|掲載|発表)(?!予定)",
                    r"(?:公表日|公開日|掲載日|発表日)\s*[:：]?\s*" + _JAPANESE_DATE):
        for match in re.finditer(pattern, body):
            year, era, month, day = match.groups()
            try:
                year = int(year) if year else 2018 + (1 if era == "元" else int(era))
                dates.append(_publication(date(year, int(month), int(day)).isoformat()))
            except ValueError:
                return [None]
    return dates


def _html_date(document, body):
    return _agree(_html_dates(document, body))


_PDF_SCRIPT = r'''
import io, json, sys
def extract():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (7, 7))
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    except (ImportError, ValueError, OSError):
        pass
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"error": "pdf_parser_unavailable"}
    if len(sys.argv) not in (5, 6) or sys.argv[4] not in ("reject_encrypted", "allow_empty_password_pdf"):
        return {"error": "pdf_parse_failed"}
    maximum, pages_limit, chars_limit = map(int, sys.argv[1:4])
    # Optional: read only the first N pages (a written summary before data tables).
    first_pages = int(sys.argv[5]) if len(sys.argv) == 6 else None
    if first_pages is not None and not 1 <= first_pages <= pages_limit:
        return {"error": "pdf_parse_failed"}
    payload = sys.stdin.buffer.read(maximum + 1)
    if len(payload) > maximum or not payload.startswith(b"%PDF-"):
        return {"error": "pdf_invalid"}
    try:
        document = PdfReader(io.BytesIO(payload), strict=True)
        if document.is_encrypted:
            if sys.argv[4] != "allow_empty_password_pdf":
                return {"error": "pdf_encrypted"}
            # Only public, empty-user-password documents explicitly permitting
            # text extraction qualify. Never try an owner password or guesses.
            permissions = document.trailer["/Encrypt"].get("/P")
            if (not isinstance(permissions, int) or isinstance(permissions, bool)
                    or not -(2 ** 31) <= permissions < 2 ** 32 or not permissions & 16):
                return {"error": "pdf_extraction_forbidden"}
            if document.decrypt("") != 1:  # pypdf PasswordType.USER_PASSWORD
                return {"error": "pdf_encrypted"}
            if (document.are_permissions_valid is not True or document.user_access_permissions is None
                    or int(document.user_access_permissions) != (permissions & 0xffffffff)):
                return {"error": "pdf_extraction_forbidden"}
        if not 1 <= len(document.pages) <= pages_limit:
            return {"error": "pdf_page_limit"}
        pages, total = [], 0
        for page in (document.pages if first_pages is None else list(document.pages)[:first_pages]):
            content = page.extract_text()
            if not isinstance(content, str) or len(content.strip()) < 20:
                return {"error": "pdf_unreadable_page"}
            if "\ufffd" in content or "\x00" in content:
                return {"error": "pdf_unreadable_page"}
            total += len(content) + 1
            if total > chars_limit:
                return {"error": "pdf_text_limit"}
            pages.append(content)
        return {"pages": pages}
    except Exception:
        return {"error": "pdf_parse_failed"}
print(json.dumps(extract(), ensure_ascii=True))
'''


def _pdf_text(payload, deadline=None, *, allow_empty_password_pdf=False, first_pages=None):
    """Parse every PDF page in a bounded child; never infer publication metadata.

    The child receives only public bytes, with an empty environment and isolated
    Python imports. It has no reason to open URLs or evaluate PDF actions. A
    parent timeout also kills a parser stuck inside one page's decompression.
    Encryption is rejected by default. An individually approved public document
    may opt into empty-user-password access with explicit text-copy permission.
    """
    if (type(allow_empty_password_pdf) is not bool or not isinstance(payload, bytes)
            or (first_pages is not None and (type(first_pages) is not int
                                            or not 1 <= first_pages <= MAX_PDF_PAGES))
            or len(payload) > MAX_BYTES or not payload.startswith(b"%PDF-")):
        raise ValueError("pdf_invalid")
    remaining = PDF_SECONDS if deadline is None else min(PDF_SECONDS, deadline - time.monotonic())
    if remaining <= 0:
        raise ValueError("pdf_time_limit")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _PDF_SCRIPT, str(MAX_BYTES),
             str(MAX_PDF_PAGES), str(MAX_BODY_CHARS),
             "allow_empty_password_pdf" if allow_empty_password_pdf else "reject_encrypted",
             *([] if first_pages is None else [str(first_pages)])], input=payload,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={},
            timeout=remaining, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError("pdf_time_limit") from None
    if result.returncode != 0:
        raise ValueError("pdf_parse_failed")
    try:
        parsed = json.loads(result.stdout)
        if not isinstance(parsed, dict):
            raise ValueError
        if "error" in parsed:
            code = parsed["error"]
            allowed = {"pdf_parser_unavailable", "pdf_invalid", "pdf_encrypted", "pdf_extraction_forbidden", "pdf_page_limit",
                       "pdf_unreadable_page", "pdf_text_limit", "pdf_parse_failed"}
            raise ValueError(code if code in allowed else "pdf_parse_failed")
        pages = parsed["pages"]
        if (not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PDF_PAGES
                or any(not isinstance(page, str) or len(page.strip()) < 20 for page in pages)):
            raise ValueError
        if first_pages is not None and len(pages) > first_pages:
            raise ValueError
        body = "\n".join(pages)
        if not MIN_BODY_CHARS <= len(body) <= MAX_BODY_CHARS:
            raise ValueError
        return body
    except (KeyError, TypeError, json.JSONDecodeError):
        raise ValueError("pdf_parse_failed") from None


def _compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def _japanese_day(match):
    year, era, month, day = match.groups()
    try:
        year = int(year) if year else 2018 + (1 if era == "元" else int(era))
        return date(year, int(month), int(day))
    except ValueError:
        return None


def _mof_archive_entry(payload, archive_url, item, *, category="conference"):
    """Correlate one approved release link with its dated archive section."""
    label = {"conference": "会見等", "international": "国際政策"}.get(category)
    if label is None:
        return None
    document = _Document(_decode(payload))
    mains = [node for node in document.nodes if node.tag == "main" and node.attrs.get("id") == "main"]
    if len(mains) != 1 or not _visible_content(mains[0]):
        return None
    main = mains[0]
    headings = [node for node in document.nodes if node.tag == "h1" and _descends(node, main)]
    published_day = date.fromisoformat(item["published_date"])
    month_heading = f"令和{published_day.year - 2018}年({published_day.year}年)新着情報:{published_day.month}月"
    if (len(headings) != 1 or not _visible_subtree(headings[0])
            or _compact(_body_text(headings[0])) != month_heading):
        return None
    links = [node for node in document.nodes if node.tag == "a" and _descends(node, main)
             and _safe_url(node.attrs.get("href"), base=archive_url) == item["url"]]
    # Duplicate placements can mean an update/repost; do not choose one date.
    if len(links) != 1:
        return None
    link = links[0]
    if not _visible_content(link):
        return None
    if ("information-item-inner" not in link.attrs.get("class", "").split()
            or link.parent.tag != "li" or "information-item" not in link.parent.attrs.get("class", "").split()
            or link.parent.parent.tag != "ul"
            or "information" not in link.parent.parent.attrs.get("class", "").split()):
        return None
    titles = [node for node in document.nodes if _descends(node, link)
              and "information-item-content" in node.attrs.get("class", "").split()]
    labels = [node for node in document.nodes if _descends(node, link)
              and {"information-item-label", "-" + category}.issubset(node.attrs.get("class", "").split())]
    if (len(titles) != 1 or _compact(_body_text(titles[0])) != _compact(item["title"])
            or len(labels) != 1 or _compact(_body_text(labels[0])) != label
            or not _visible_subtree(titles[0]) or not _visible_subtree(labels[0])):
        return None
    section = link.parent
    while section is not main and section.tag != "section":
        section = section.parent
    datelines = [node for node in document.nodes if node.tag == "h3" and node.parent is section]
    if section is main or len(datelines) != 1 or not _visible_subtree(datelines[0]):
        return None
    heading = _compact(_body_text(datelines[0]))
    match = re.match(_JAPANESE_DATE, heading)
    suffix = heading[match.end():] if match else ""
    if not match or not re.fullmatch(r"\([月火水木金土日]曜日\)", suffix):
        return None
    day = _japanese_day(match)
    weekday = "月火水木金土日"[day.weekday()] if day else None
    if day != published_day or suffix != f"({weekday}曜日)":
        return None
    return {"url": archive_url, "published_date": day.isoformat(), "title": item["title"],
            "html_sha256": sha256(payload).hexdigest()}


def _mof_statistical_publication(document, heading, body_node, body, item, original, final,
                                 now, since, payload_size, deadline):
    """Verify the balance-of-payments release dateline despite stale CMS date.

    This specific template has an explicit publisher dateline before the result
    body. RSS, that dateline and the dated official archive must agree. Other
    publication metadata remains authoritative; no general RSS fallback exists.
    """
    path = re.fullmatch(r"/policy/international_policy/reference/balance_of_payments/"
                        r"preliminary/pg([12]\d{3})(0[1-9]|1[0-2])\.htm", urlsplit(original).path)
    if (not path or original != final or _compact(heading) != _compact(item["title"])
            or not _in_window(item, now, since)):
        return None
    period = re.fullmatch(r"(?:(\d{4})年|令和(元|\d+)年)(\d{1,2})月中国際収支状況\(速報\)の概要",
                          _compact(heading))
    if period is None:
        return None
    year, era, month = period.groups()
    year = int(year) if year else 2018 + (1 if era == "元" else int(era))
    if (year, int(month)) != (int(path[1]), int(path[2])):
        return None
    # Only whitespace may separate the release's dateline/publisher/title/body.
    # A tagless quote before the dateline is not the approved release template.
    for node in body_node.parent.children:
        if node is body_node:
            break
        if isinstance(node, str) and node.strip():
            return None
    siblings = [node for node in body_node.parent.children if not isinstance(node, str)]
    if len(siblings) < 4 or siblings[3] is not body_node:
        return None
    dateline, publisher, title = siblings[:3]
    if (any(node.tag != "p" or "text-right" not in node.attrs.get("class", "").split()
            for node in (dateline, publisher)) or _compact(_body_text(publisher)) != "財務省"
            or title.tag != "h2" or _compact(_body_text(title)) != _compact(heading)):
        return None
    match = re.fullmatch(_JAPANESE_DATE, _compact(_body_text(dateline)))
    day = _japanese_day(match) if match else None
    if (day is None or day.isoformat() != item["published_date"]
            or (year, int(month)) >= (day.year, day.month)
            or not all(_visible_subtree(node) for node in (dateline, publisher, title))
            or not _visible_subtree(body_node, skipped_tags={"caption"})):
        return None
    metadata = [_publication(node.attrs.get("content", "")) for node in document.nodes
                if node.tag == "meta" and (node.attrs.get("property") or node.attrs.get("name") or "").lower() == "date"]
    page_date = _agree(metadata) if metadata else None
    if metadata and (page_date is None or page_date["publication_precision"] != "day"
                     or date.fromisoformat(page_date["published_date"]) > day):
        return None
    explicit = _html_dates(document, body, exclude_date_meta=True)
    if explicit and _agree([item, *explicit]) is None:
        return None
    declared = [node.attrs.get("href") for node in document.nodes
                if node.tag == "link" and "canonical" in node.attrs.get("rel", "").lower().split()]
    declared += [node.attrs.get("content") for node in document.nodes
                 if node.tag == "meta" and node.attrs.get("property", "").lower() == "og:url"]
    if any(_safe_url(value, base=original) != original for value in declared):
        return None
    archive_url = f"https://www.mof.go.jp/public_relations/whats_new/{day:%Y%m}.html"
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    payload, archive_final = _download(archive_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       publication_archive=True)
    if archive_final != archive_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(payload, bytes) or payload_size + len(payload) > MAX_BYTES:
        raise ValueError("source_size_limit")
    evidence = _mof_archive_entry(payload, archive_url, item, category="international")
    if evidence is None:
        return None
    result = {"publication": {key: item[key] for key in ("published_at", "published_date", "publication_precision")},
              "publication_evidence": evidence,
              "source_scope": "official_statistical_release_with_verified_publication_archive"}
    if page_date is not None:
        result["page_metadata_date"] = page_date["published_date"]
    return result


def _mof_feio_quarter_publication(document, heading, body_node, body, item, original, final,
                                  now, since, payload_size, deadline):
    """Verify the inspected FEIO quarterly result, never an arbitrary CMS date.

    The RSS identity, visible publisher/dateline/result and a unique dated
    official archive entry must agree. The operation period is separate from
    the publication day; the feed delivery clock is not an original clock.
    """
    path = re.fullmatch(r"/policy/international_policy/reference/feio/data/quarter/"
                        r"([12]\d{3})_([1-4])Q\.html", urlsplit(original).path)
    period = re.fullmatch(r"外国為替平衡操作の実施状況\(令和(元|\d+)年(\d{1,2})月~"
                          r"令和(元|\d+)年(\d{1,2})月\)", _compact(heading))
    if (not path or not period or original != final or item.get("source") != "財務省"
            or _compact(heading) != _compact(item.get("title", ""))
            or not _in_window(item, now, since)):
        return None
    first_era, first_month, last_era, last_month = period.groups()
    years = [2018 + (1 if value == "元" else int(value)) for value in (first_era, last_era)]
    year, quarter = int(path[1]), int(path[2])
    if years != [year, year] or (int(first_month), int(last_month)) != (3 * quarter - 2, 3 * quarter):
        return None
    mains = [node for node in document.nodes if node.tag == "main" and node.attrs.get("id") == "main"]
    if len(mains) != 1 or not _visible_content(mains[0]):
        return None
    main = mains[0]
    headings = [node for node in document.nodes if node.tag == "h1" and _descends(node, main)]
    bodies = [node for node in document.nodes if "unique-block" in node.attrs.get("class", "").split()
              and _descends(node, main)]
    section = body_node.parent
    if (len(headings) != 1 or not _visible_subtree(headings[0]) or bodies != [body_node]
            or section.tag != "section" or "content-section" not in section.attrs.get("class", "").split()
            or not _visible_subtree(body_node)):
        return None
    tables = [node for node in document.nodes if node.tag == "table" and _descends(node, body_node)]
    if (len(tables) != 1 or not all(any(node.tag == tag and _descends(node, tables[0])
                                      and _body_text(node) for node in document.nodes)
                                   for tag in ("th", "td"))):
        return None
    # Only the inspected adjacent publisher/date/title/body sequence establishes
    # publication. A footer, table's operation date or duplicate date cannot.
    if any(isinstance(node, str) and node.strip() for node in section.children):
        return None
    siblings = [node for node in section.children if not isinstance(node, str)]
    if len(siblings) < 4 or siblings[3] is not body_node:
        return None
    dateline, publisher, title = siblings[:3]
    if (any(node.tag != "p" or "text-right" not in node.attrs.get("class", "").split()
            for node in (dateline, publisher)) or _compact(_body_text(publisher)) != "財務省"
            or title.tag != "h2" or _compact(_body_text(title)) != _compact(heading)
            or not all(_visible_subtree(node) for node in (dateline, publisher, title))
            or any(node.tag != "aside" or "contact-box" not in node.attrs.get("class", "").split()
                   for node in siblings[4:])):
        return None
    match = re.fullmatch(_JAPANESE_DATE, _compact(_body_text(dateline)))
    day = _japanese_day(match) if match else None
    if (day is None or day.isoformat() != item["published_date"]
            or date(year, 3 * quarter, monthrange(year, 3 * quarter)[1]) >= day):
        return None
    publication = {"published_date": day.isoformat(), "published_at": None, "publication_precision": "day"}
    if not _in_window(publication, now, since):
        return None
    metadata = [_publication(node.attrs.get("content", "")) for node in document.nodes
                if node.tag == "meta" and (node.attrs.get("property") or node.attrs.get("name") or "").lower() == "date"]
    page_date = _agree(metadata) if metadata else None
    if metadata and (page_date is None or page_date["publication_precision"] != "day"
                     or date.fromisoformat(page_date["published_date"]) > day):
        return None
    explicit = _html_dates(document, body, exclude_date_meta=True)
    if explicit and _agree([item, *explicit]) is None:
        return None
    canonical = [node.attrs.get("href") for node in document.nodes if node.tag == "link"
                 and "canonical" in node.attrs.get("rel", "").lower().split()]
    declared = [node.attrs.get("content") for node in document.nodes if node.tag == "meta"
                and node.attrs.get("property", "").lower() == "og:url"]
    if canonical != [original] or declared != [original]:
        return None
    archive_url = f"https://www.mof.go.jp/public_relations/whats_new/{day:%Y%m}.html"
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    payload, archive_final = _download(archive_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       publication_archive=True)
    if archive_final != archive_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(payload, bytes) or payload_size + len(payload) > MAX_BYTES:
        raise ValueError("source_size_limit")
    evidence = _mof_archive_entry(payload, archive_url, item, category="international")
    if evidence is None:
        return None
    result = {"publication": publication, "publication_evidence": evidence,
              "source_scope": "official_mof_feio_quarter_html_with_verified_publication_archive"}
    if page_date is not None:
        result["page_metadata_date"] = page_date["published_date"]
    return result


def _mof_feio_monthly_record(document, main, headings, body_node, body, item, original, final,
                             now, since, observed_at, payload_size, deadline):
    """Verify the one-sentence monthly FEIO release; never a generic short page.

    Visible issuer/dateline/heading, the dated URL, the period in the title and
    in the sentence, and an independent dated official archive entry must all
    agree. The operation period is separate from the publication day, and the
    feed delivery clock is not an original release clock.
    """
    path = feio_monthly.PATH.fullmatch(urlsplit(original).path)
    period = feio_monthly.title_period(item.get("title", ""))
    if (not path or period is None or original != final or item.get("source") != "財務省"
            or len(headings) != 1 or not _visible_subtree(headings[0])
            or _compact(_body_text(headings[0])) != _compact(item.get("title", ""))
            or not _in_window(item, now, since)
            or not type(observed_at) in (int, float) or not math.isfinite(observed_at)):
        return None
    try:
        day = date(int(path[1]), int(path[2]), int(path[3]))
    except ValueError:
        return None
    details = feio_monthly.body_details(body)
    if (day.isoformat() != item["published_date"] or details is None
            or (details["period_start"], details["period_end"]) != (period[0].isoformat(), period[1].isoformat())
            or not feio_monthly.period_is_plausible(period[0], period[1], day)):
        return None
    mains = [node for node in document.nodes if node.tag == "main" and node.attrs.get("id") == "main"]
    bodies = [node for node in document.nodes if "unique-block" in node.attrs.get("class", "").split()
              and _descends(node, main)]
    section = body_node.parent
    if (len(mains) != 1 or mains[0] is not main or not _visible_content(main) or bodies != [body_node]
            or not _visible_subtree(body_node) or section.tag != "section"
            or "content-section" not in section.attrs.get("class", "").split()
            or any(node.tag not in ("div", "p", "span", "br", "strong", "b") for node in document.nodes
                   if _descends(node, body_node))):
        return None
    if any(isinstance(node, str) and node.strip() for node in section.children):
        return None
    siblings = [node for node in section.children if not isinstance(node, str)]
    if len(siblings) < 4 or siblings[3] is not body_node:
        return None
    dateline, publisher, title = siblings[:3]
    if (any(node.tag != "p" or "text-right" not in node.attrs.get("class", "").split()
            for node in (dateline, publisher)) or _compact(_body_text(publisher)) != "財務省"
            or title.tag != "h2" or _compact(_body_text(title)) != _compact(_body_text(headings[0]))
            or not all(_visible_subtree(node) for node in (dateline, publisher, title))
            or any(node.tag != "aside" or "contact-box" not in node.attrs.get("class", "").split()
                   for node in siblings[4:])):
        return None
    match = re.fullmatch(_JAPANESE_DATE, _compact(_body_text(dateline)))
    published = _japanese_day(match) if match else None
    if published != day:
        return None
    publication = {"published_date": day.isoformat(), "published_at": None, "publication_precision": "day"}
    if not _in_window(publication, now, since):
        return None
    metadata = [_publication(node.attrs.get("content", "")) for node in document.nodes
                if node.tag == "meta" and (node.attrs.get("property") or node.attrs.get("name") or "").lower() == "date"]
    page_date = _agree(metadata) if metadata else None
    if metadata and (page_date is None or page_date["publication_precision"] != "day"
                     or date.fromisoformat(page_date["published_date"]) > day):
        return None
    canonical = [node.attrs.get("href") for node in document.nodes if node.tag == "link"
                 and "canonical" in node.attrs.get("rel", "").lower().split()]
    declared = [node.attrs.get("content") for node in document.nodes if node.tag == "meta"
                and node.attrs.get("property", "").lower() == "og:url"]
    if canonical != [original] or declared != [original]:
        return None
    archive_url = f"https://www.mof.go.jp/public_relations/whats_new/{day:%Y%m}.html"
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    payload, archive_final = _download(archive_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       publication_archive=True)
    if archive_final != archive_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(payload, bytes) or payload_size + len(payload) > MAX_BYTES:
        raise ValueError("source_size_limit")
    evidence = _mof_archive_entry(payload, archive_url, item, category="international")
    if evidence is None:
        return None
    body_hash = sha256(body.encode("utf-8")).hexdigest()
    proof = {"version": 1, "title_sha256": sha256(item["title"].encode("utf-8")).hexdigest(),
             "body_sha256": body_hash, "published_date": day.isoformat(), "publication_precision": "day",
             "canonical_url": original, **details}
    proof["verified_content_sha256"] = feio_monthly.content_proof_sha256(proof)
    record = {"source": "財務省", "title": item["title"], "url": original, "evidence_url": final,
              "body": body, "body_sha256": body_hash, "observed_at": observed_at, **publication,
              "source_scope": feio_monthly.SCOPE, "publication_evidence": evidence,
              feio_monthly.EVIDENCE: proof}
    if page_date is not None:
        record["page_metadata_date"] = page_date["published_date"]
    return record if feio_monthly.valid_feio_monthly_record(record) else None


def _mof_exchange_assets_record(document, main, headings, item, original, final,
                                now, since, observed_at, payload_size, deadline):
    """Bind one dated annual workbook to its original official release index.

    This HTML is publication/attachment evidence, not the report body. The
    separately validated workbook supplies the full cached report content.
    """
    expected_title = "外国為替資金特別会計の外貨建資産の内訳及び運用収入の内訳等"
    parent_path = "/policy/international_policy/reference/gaitametokkai/index.html"
    if (urlsplit(original).path != parent_path or original != final or item.get("source") != "財務省"
            or _compact(item.get("title", "")) != expected_title or len(headings) != 1
            or _compact(_body_text(headings[0])) != expected_title
            or not _visible_content(main) or not _visible_subtree(headings[0])
            or not _in_window(item, now, since)):
        return None
    mains = [node for node in document.nodes if node.tag == "main" and node.attrs.get("id") == "main"]
    if mains != [main]:
        return None
    day = date.fromisoformat(item["published_date"])
    publication = {"published_date": day.isoformat(), "published_at": None, "publication_precision": "day"}
    if not _in_window(publication, now, since):
        return None
    canonical = [node.attrs.get("href") for node in document.nodes if node.tag == "link"
                 and "canonical" in node.attrs.get("rel", "").lower().split()]
    declared = [node.attrs.get("content") for node in document.nodes if node.tag == "meta"
                and node.attrs.get("property", "").lower() == "og:url"]
    if canonical != [original] or declared != [original]:
        return None
    metadata = [_publication(node.attrs.get("content", "")) for node in document.nodes
                if node.tag == "meta" and (node.attrs.get("property") or node.attrs.get("name") or "").lower() == "date"]
    page_date = _agree(metadata) if metadata else None
    if metadata and (page_date is None or page_date["publication_precision"] != "day"
                     or date.fromisoformat(page_date["published_date"]) > day):
        return None
    explicit = _html_dates(document, _body_text(main), exclude_date_meta=True)
    if explicit and _agree([item, *explicit]) is None:
        return None
    workbook_url = "https://www.mof.go.jp/policy/international_policy/reference/gaitametokkai/" + \
        f"gaitametokkai_{day:%Y%m%d}.xlsx"
    links = [node for node in document.nodes if node.tag == "a" and _descends(node, main)
             and _safe_url(node.attrs.get("href"), base=original,
                           allow_mof_exchange_assets_workbook=True) == workbook_url]
    if (len(links) != 1 or links[0].parent.tag != "li" or not _visible_subtree(links[0])
            or not _body_text(links[0]).startswith("Excel")):
        return None
    archive_url = f"https://www.mof.go.jp/public_relations/whats_new/{day:%Y%m}.html"
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    archive, archive_final = _download(archive_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       publication_archive=True)
    if archive_final != archive_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(archive, bytes) or payload_size + len(archive) > MAX_BYTES:
        raise ValueError("source_size_limit")
    evidence = _mof_archive_entry(archive, archive_url, item, category="international")
    if evidence is None:
        return None
    workbook, workbook_final = _download(workbook_url, deadline,
        max_bytes=min(128_000, MAX_BYTES - payload_size - len(archive)), mof_exchange_assets_workbook=True)
    if workbook_final != workbook_url:
        raise ValueError("unapproved_redirect")
    if (not isinstance(workbook, bytes) or len(workbook) > 128_000
            or payload_size + len(archive) + len(workbook) > MAX_BYTES):
        raise ValueError("source_size_limit")
    from official_mof_exchange_assets_xlsx import extract_mof_exchange_assets_workbook
    try:
        report = extract_mof_exchange_assets_workbook(workbook, day.isoformat())
    except ValueError:
        return None
    report_title = re.fullmatch(r"令和([1-9]\d?)年度" + re.escape(expected_title),
                                _compact(report.get("title", ""))) if isinstance(report, dict) else None
    if (not isinstance(report, dict) or report_title is None
            or report.get("source_kind") != "mof_exchange_assets_xlsx_cached_v1"
            or type(report.get("reporting_fiscal_year")) is not int
            or report["reporting_fiscal_year"] != 2018 + int(report_title[1])
            or _compact(report.get("fiscal_year_label", "")) != "令和" + report_title[1] + "年度"
            or not isinstance(report.get("body"), str)
            or report.get("body_sha256") != sha256(report["body"].encode()).hexdigest()
            or report.get("workbook_sha256") != sha256(workbook).hexdigest()):
        return None
    record = _record(item, original, final, report["body"], publication, observed_at, now, since)
    if record is None:
        return None
    record.update(source_scope="official_mof_exchange_assets_xlsx_with_verified_publication_archive",
                  publication_evidence=evidence,
                  supporting_documents=[{"url": workbook_url, "parent_url": original, "title": report["title"],
                      "source_kind": report["source_kind"], "mime_type":
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      "sha256": report["workbook_sha256"], "body_sha256": report["body_sha256"],
                      "reporting_fiscal_year": report.get("reporting_fiscal_year"),
                      "fiscal_year_label": report.get("fiscal_year_label"),
                      "publication_date_in_workbook": None, "issuer_in_workbook": None,
                      "parent_publication_date": day.isoformat(), "publication_evidence_url": archive_url}])
    if page_date is not None:
        record["page_metadata_date"] = page_date["published_date"]
    return record


def _mof_conference_publication(document, heading, body, item, original, final, now, since,
                                payload_size, deadline):
    """Separate the conference day from a later independently verified posting day.

    This exception is only for the exact conference page, never a general RSS
    fallback. The monthly official archive must corroborate URL, title and date.
    Other explicit page publication dates still have to agree with the RSS.
    """
    if (original != final or not re.fullmatch(r"/public_relations/conference/my\d{8}[a-z]?\.html",
                                             urlsplit(original).path)
            or _compact(heading) != _compact(item["title"]) or not _in_window(item, now, since)):
        return None
    event_dates = list(re.finditer(_JAPANESE_DATE, _compact(heading)))
    if len(event_dates) != 1:
        return None
    event_day = _japanese_day(event_dates[0])
    published_day = date.fromisoformat(item["published_date"])
    if event_day is None or not event_day < published_day <= now.astimezone(JST).date():
        return None
    metadata = [_publication(node.attrs.get("content", "")) for node in document.nodes
                if node.tag == "meta" and (node.attrs.get("property") or node.attrs.get("name") or "").lower() == "date"]
    event_metadata = _agree(metadata)
    if (event_metadata is None or event_metadata["publication_precision"] != "day"
            or event_metadata["published_date"] != event_day.isoformat()):
        return None
    explicit_dates = _html_dates(document, body, exclude_date_meta=True)
    if explicit_dates and _agree([item, *explicit_dates]) is None:
        return None
    declared_urls = [node.attrs.get("href") for node in document.nodes
                     if node.tag == "link" and "canonical" in node.attrs.get("rel", "").lower().split()]
    declared_urls += [node.attrs.get("content") for node in document.nodes
                      if node.tag == "meta" and node.attrs.get("property", "").lower() == "og:url"]
    if any(_safe_url(value, base=original) != original for value in declared_urls):
        return None
    archive_url = f"https://www.mof.go.jp/public_relations/whats_new/{published_day:%Y%m}.html"
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    payload, archive_final = _download(archive_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       publication_archive=True)
    if archive_final != archive_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(payload, bytes) or payload_size + len(payload) > MAX_BYTES:
        raise ValueError("source_size_limit")
    evidence = _mof_archive_entry(payload, archive_url, item)
    if evidence is None:
        return None
    return {"publication": {key: item[key] for key in ("published_at", "published_date", "publication_precision")},
            "event_date": event_day.isoformat(), "event_date_kind": "press_conference",
            "publication_evidence": evidence,
            "source_scope": "official_conference_with_verified_publication_archive"}


def _boj_publication(header):
    # The document's leading dateline precedes the publisher. Do not inspect
    # later meeting dates, effective dates or dates of future minutes.
    lines = [line.strip() for line in unicodedata.normalize("NFKC", header).splitlines() if line.strip()]
    if lines and re.fullmatch(r"\d{1,2}", lines[0]):
        lines.pop(0)  # PDF page number, not part of the dateline.
    text = _compact("\n".join(lines))
    match = re.match(_JAPANESE_DATE + r"日本銀行", text)
    if not match:
        return None
    year, era, month, day = match.groups()
    try:
        year = int(year) if year else 2018 + (1 if era == "元" else int(era))
        return _publication(date(year, int(month), int(day)).isoformat())
    except ValueError:
        return None


def _record(item, original, final, body, publication, observed_at, now, since):
    if (not publication or not _in_window(publication, now, since)
            or not MIN_BODY_CHARS <= len(body) <= MAX_BODY_CHARS
            or not (type(observed_at) in (int, float) and math.isfinite(observed_at))):
        return None
    return {"source": HOSTS[urlsplit(final).hostname], "title": item["title"], "url": original,
            "body": body, "body_sha256": sha256(body.encode("utf-8")).hexdigest(), "evidence_url": final,
            **{key: publication[key] for key in ("published_at", "published_date", "publication_precision")},
            "observed_at": observed_at}


valid_cao_record = cao_source.valid_cao_record
valid_mhlw_record = mhlw_source.valid_mhlw_record
valid_feio_monthly_record = feio_monthly.valid_feio_monthly_record


def valid_fsa_record(value):
    """Only the verified, date-only FSA HTML adapter record enters AI/storage."""
    if not isinstance(value, dict):
        return False
    url = _safe_url(value.get("url"))
    if (not url or value.get("url") != url or urlsplit(url).hostname != "www.fsa.go.jp"
            or not fsa_source.article_path(urlsplit(url).path)
            or value.get("source") != "金融庁" or value.get("evidence_url") != url
            or not fsa_source.eligible_title(value.get("title"))
            or value.get("source_scope") != "fsa_official_html_v1"
            or value.get("source_adapter_scope") != "official_fsa_release_html"
            or value.get("publication_evidence") != "visible_dateline_issuer_heading_url_and_rss_day"
            or value.get("attachments_verified") is not False
            or value.get("published_at") is not None or "published_at" not in value
            or value.get("publication_precision") != "day"
            or not isinstance(value.get("published_date"), str)):
        return False
    try:
        published_day = date.fromisoformat(value["published_date"])
    except ValueError:
        return False
    stamp = published_day.strftime("%Y%m%d")
    return bool(value["published_date"] == published_day.isoformat()
                and re.search(r"/" + stamp + r"(?:_[a-z0-9]+|[a-z]+)?\.html$", urlsplit(url).path))


def _short_mof_record(document, main, headings, body_node, body, item, original, final,
                      now, since, observed_at):
    """Read the inspected one-paragraph MOF dialogue release without padding."""
    if (original != final or urlsplit(original).path in MOF_SUPPORTING_PDFS
            or item.get('source') != '財務省'
            or not {'published_at', 'published_date', 'publication_precision'}.issubset(item)
            or len(headings) != 1
            or _compact(_body_text(headings[0])) != _compact(item['title'])
            or not _visible_content(main) or not _visible_subtree(headings[0])
            or not _visible_subtree(body_node)):
        return None
    mains = [node for node in document.nodes if node.tag == 'main' and node.attrs.get('id') == 'main']
    bodies = [node for node in document.nodes if 'unique-block' in node.attrs.get('class', '').split()
              and _descends(node, main)]
    children = [node for node in body_node.children if not isinstance(node, str)]
    if (len(mains) != 1 or len(bodies) != 1 or len(children) != 1 or children[0].tag != 'p'
            or any(isinstance(node, str) and node.strip() for node in body_node.children)
            or _body_text(children[0]) != body
            # Photographs/alt text do not enter _body_text or satisfy any
            # narrative requirement. They are never fetched as evidence.
            or any(node.tag not in ('div', 'p', 'span', 'br', 'strong', 'b', 'em', 'i', 'abbr', 'img')
                   for node in document.nodes if _descends(node, body_node))):
        return None
    canonical = [node.attrs.get('href') for node in document.nodes if node.tag == 'link'
                 and 'canonical' in node.attrs.get('rel', '').lower().split()]
    declared = [node.attrs.get('content') for node in document.nodes if node.tag == 'meta'
                and node.attrs.get('property', '').lower() == 'og:url']
    if (canonical != [original] or declared != [original]):
        return None
    publication = _agree([item, _html_date(document, body)])
    if publication is None or not _in_window(publication, now, since):
        return None
    details = short_body_details(body, item['title'], publication['published_date'])
    if details is None:
        return None
    body_hash = sha256(body.encode()).hexdigest()
    record = {'source': '財務省', 'title': item['title'], 'url': original, 'evidence_url': final,
              'body': body, 'body_sha256': body_hash, 'observed_at': observed_at,
              **publication, 'source_scope': MOF_SHORT_SCOPE, SHORT_EVIDENCE: {
                  'version': 1,
                  'title_sha256': sha256(item['title'].encode()).hexdigest(), 'body_sha256': body_hash,
                  'published_date': publication['published_date'], 'published_at': publication['published_at'],
                  'publication_precision': publication['publication_precision'], 'canonical_url': original,
                  'narrative_characters': details['narrative_characters']}}
    record[SHORT_EVIDENCE]['verified_content_sha256'] = content_proof_sha256(record[SHORT_EVIDENCE])
    return record if valid_short_mof_record(record) else None


def _mof_supporting_body(record, document, body_node, payload_size, deadline):
    """Require the registered full PDF and preserve the parent's identity/date."""
    specification = MOF_SUPPORTING_PDFS.get(urlsplit(record["url"]).path)
    if specification is None:
        if urlsplit(record["evidence_url"]).path in MOF_SUPPORTING_PDFS:
            raise ValueError("supporting_pdf_identity_mismatch")
        return record
    if record["evidence_url"] != record["url"]:
        raise ValueError("supporting_pdf_identity_mismatch")
    pdf_url = "https://www.mof.go.jp" + specification["path"]

    def is_body_link(node):
        if (node.tag != "a" or _safe_url(node.attrs.get("href"), base=record["url"],
                                        allow_supporting_pdf=True) != pdf_url):
            return False
        ancestor = node
        while ancestor is not None:
            if ancestor.tag in _BLOCKED or _EXCLUDED_CLASS.search(ancestor.attrs.get("class", "")):
                return False
            if ancestor is body_node:
                return True
            ancestor = ancestor.parent
        return False

    if not any(is_body_link(node) for node in document.nodes):
        raise ValueError("supporting_pdf_link_missing")
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    pdf_payload, final_url = _download(pdf_url, deadline, max_bytes=MAX_BYTES - payload_size,
                                       supporting_pdf=True)
    if final_url != pdf_url:
        raise ValueError("unapproved_redirect")
    if not isinstance(pdf_payload, bytes) or payload_size + len(pdf_payload) > MAX_BYTES:
        raise ValueError("source_size_limit")
    pdf_body = _pdf_text(pdf_payload, deadline,
                         allow_empty_password_pdf=specification.get("allow_empty_password_pdf", False))
    if (_compact(specification["title"]) not in _compact(pdf_body[:1200])
            or _compact(specification["signature"]) not in _compact(pdf_body[-1200:])):
        raise ValueError("supporting_pdf_identity_mismatch")
    body = (f'【財務省の発表本文（HTML）】\n出典：{record["url"]}\n{record["body"]}\n\n'
            f'【発表本文からリンクされた確認済み補足資料（PDF全文）】\n'
            f'資料名：{specification["title"]}\n出典：{pdf_url}\n'
            f'文書の署名日：{specification["document_date"]}（親記事の発表日とは別）\n{pdf_body}')
    if len(body) > MAX_BODY_CHARS:
        raise ValueError("pdf_text_limit")
    return {**record, "body": body, "body_sha256": sha256(body.encode("utf-8")).hexdigest(),
            "source_scope": "official_html_with_verified_supporting_pdf",
            "supporting_documents": [{"url": pdf_url, "parent_url": record["url"],
                "title": specification["title"], "body_sha256": sha256(pdf_body.encode("utf-8")).hexdigest(),
                "document_date": specification["document_date"], "document_date_kind": "signed"}]}


def _extract_article(payload, item, final_url, now, since, *, observed_at, deadline=None):
    original, final = _safe_url(item.get("url")), _safe_url(final_url)
    if (not original or not final or urlsplit(original).hostname != urlsplit(final).hostname
            or not _article_path(urlsplit(final).hostname, urlsplit(final).path)):
        return None
    host = urlsplit(final).hostname
    if host == "www.boj.or.jp":
        if not _BOJ_TOPIC.fullmatch(item.get("title", "")):
            return None
        if urlsplit(final).path.endswith(".pdf"):
            body = _pdf_text(payload, deadline)
            if _compact(item["title"]) not in _compact(body[:1200]):
                return None
            publication = _agree([item, _boj_publication(body[:600])])
            return _record(item, original, final, body, publication, observed_at, now, since)
    document = _Document(_decode(payload))
    if host == cao_source.ARTICLE_HOST:
        if urlsplit(final).path != cao_source.INDEX_PATH:
            return None
        return cao_source.extract_cao_article(
            document, item, original, final, now, since, observed_at, deadline,
            _download, lambda data, until: _pdf_text(data, until, allow_empty_password_pdf=True))
    if host == mhlw_source.HOST:
        if mhlw_source.page_month(urlsplit(final).path) is None:
            return None
        return mhlw_source.extract_mhlw_article(
            document, item, original, final, now, since, observed_at, deadline, _download,
            lambda data, until: _pdf_text(data, until, first_pages=mhlw_source.PDF_PAGES))
    if host == "www.fsa.go.jp":
        record = fsa_source.extract_fsa_article(document, item, original, final, now, since, observed_at)
        if record is not None:
            record.update(source_adapter_scope=record["source_scope"], source_scope="fsa_official_html_v1")
        return record
    main_id = {"www.stat.go.jp": "main_contents", "www.mof.go.jp": "main", "www.boj.or.jp": "contents"}[host]
    main = next((node for node in document.nodes if node.tag == "main" and node.attrs.get("id") == main_id), None)
    if main is None:
        return None
    if host == "www.stat.go.jp" and urlsplit(final).path == "/data/kakei/sokuhou/tsuki/index.html":
        from official_stat_monthly import extract_stat_monthly
        return extract_stat_monthly(document, item, original, final, now, since, observed_at)
    headings = [node for node in document.nodes if node.tag == "h1" and _descends(node, main)]
    if not headings or not _body_text(headings[0]):
        return None
    if (host == "www.mof.go.jp" and urlsplit(original).path ==
            "/policy/international_policy/reference/gaitametokkai/index.html"):
        return _mof_exchange_assets_record(document, main, headings, item, original, final,
            now, since, observed_at, len(payload), deadline)
    if host == "www.stat.go.jp":
        body_node = headings[0].parent
        while body_node is not main and body_node.tag != "article":
            body_node = body_node.parent
        if body_node is main:
            return None
    elif host == "www.mof.go.jp":
        body_node = next((node for node in document.nodes if "unique-block" in node.attrs.get("class", "").split()
                          and _descends(node, main)), None)
        if body_node is None:
            return None
    else:
        if _compact(_body_text(headings[0])) != _compact(item["title"]):
            return None
        body_node = next((node for node in document.nodes if {"outline", "mod_outer"}.issubset(
            node.attrs.get("class", "").split()) and _descends(node, main)), None)
        if body_node is None:
            return None
    boj_nonbody_classes = {"link-list01", "info-item01"} if host == "www.boj.or.jp" else frozenset()
    # This template uses hidden duplicate captions as table accessibility
    # labels. They are not result text; keep the visible table cells intact.
    nonbody_tags = ({"caption"} if host == "www.mof.go.jp" and re.fullmatch(
        r"/policy/international_policy/reference/balance_of_payments/preliminary/pg[12]\d{3}(?:0[1-9]|1[0-2])\.htm",
        urlsplit(final).path) else frozenset())
    body = _body_text(body_node, excluded_classes=boj_nonbody_classes, excluded_tags=nonbody_tags)
    if host == 'www.mof.go.jp' and feio_monthly.PATH.fullmatch(urlsplit(original).path):
        return _mof_feio_monthly_record(document, main, headings, body_node, body, item, original, final,
                                        now, since, observed_at, len(payload), deadline)
    if host == 'www.mof.go.jp' and len(body) < MIN_BODY_CHARS:
        return _short_mof_record(document, main, headings, body_node, body, item, original, final,
                                 now, since, observed_at)
    if not MIN_BODY_CHARS <= len(body) <= MAX_BODY_CHARS:
        return None
    content = [node for node in document.nodes if node.tag in ("p", "table", "dl", "ul", "ol")
               and _descends(node, body_node)]
    content = [node for node in content if not any(other is not node and _descends(node, other) for other in content)]
    meaningful = "\n".join(_body_text(node, excluded_classes=boj_nonbody_classes,
                                    excluded_tags=nonbody_tags) for node in content)
    if len(meaningful) < MIN_BODY_CHARS:
        return None
    if host == "www.boj.or.jp":
        dateline = next((node for node in document.nodes if node.tag == "p"
                        and _descends(node, body_node)), None)
        if dateline is None or "txt-right" not in dateline.attrs.get("class", "").split():
            return None
        html_publication = _boj_publication(_body_text(dateline))
        # Datelines/headings/download links do not constitute decision text.
        narrative = "\n".join(_body_text(node, excluded_classes=boj_nonbody_classes)
                              for node in content if node is not dateline)
        if len(narrative.strip()) < MIN_BODY_CHARS:
            return None
    else:
        html_publication = _html_date(document, body)
    publication = _agree([item, html_publication])
    conference = None
    feio_quarter = host == "www.mof.go.jp" and re.fullmatch(
        r"/policy/international_policy/reference/feio/data/quarter/[12]\d{3}_[1-4]Q\.html",
        urlsplit(original).path)
    if feio_quarter:
        conference = _mof_feio_quarter_publication(document, _body_text(headings[0]), body_node, body,
            item, original, final, now, since, len(payload), deadline)
        # Even matching CMS metadata cannot bypass this inspected template's
        # visible dateline, quarter identity and independent archive contract.
        if conference is None:
            return None
        publication = conference["publication"]
    elif (publication is None and host == "www.mof.go.jp" and len(headings) == 1
            and _visible_subtree(headings[0])):
        conference = _mof_conference_publication(document, _body_text(headings[0]), body, item,
            original, final, now, since, len(payload), deadline)
        if conference is None:
            conference = _mof_statistical_publication(document, _body_text(headings[0]), body_node, body,
                item, original, final, now, since, len(payload), deadline)
        publication = conference["publication"] if conference else None
    record = _record(item, original, final, body, publication, observed_at, now, since)
    if record is not None and conference:
        record.update({key: value for key, value in conference.items() if key != "publication"})
    if record is not None and host == "www.mof.go.jp":
        return _mof_supporting_body(record, document, body_node, len(payload), deadline)
    return record


def collect_official_articles(now=None, *, since=None, until=None, diagnostics=None,
                              enabled_sources=None, clock=None):
    """Collect 0..8 public releases, defaulting to the current JST calendar day.

    `now`: aware datetime or Unix seconds, default current time. `since`: aware
    datetime/Unix seconds for an exact inclusive boundary, or date/ISO date for
    a whole-day inclusive boundary. An ambiguous date-only release on the day
    of a non-midnight exact boundary is excluded. Retrieval time is recorded
    separately using the actual clock. Missing/contradictory evidence is skipped.
    `until` optionally narrows the publication-time upper bound; it never makes
    future announcements eligible. `enabled_sources` selects a fixed subset of
    FEEDS without mutating the shared source configuration. Website callers
    enable the approved sources but replace BOJ prose with verified decision facts
    before storage or AI. This general reader itself grants no prose reuse.
    `body_verified_at` is the actual positive
    clock reading after extraction and date validation, not the supplied `now`.
    Optional `diagnostics` is an output dict of per-source status/counts/error
    codes. No matches in a limited RSS feed do not prove no announcement exists.
    """
    if diagnostics is not None and not isinstance(diagnostics, dict):
        raise ValueError("diagnostics_requires_dict")
    if enabled_sources is None:
        active_feeds = dict(FEEDS)
    else:
        if (not isinstance(enabled_sources, (tuple, list)) or not enabled_sources
                or any(not isinstance(source, str) or source not in FEEDS for source in enabled_sources)
                or len(set(enabled_sources)) != len(enabled_sources)):
            raise ValueError("invalid_enabled_sources")
        active_feeds = {source: FEEDS[source] for source in enabled_sources}
    clock = clock or time.time
    now = _now(now)
    if until is not None:
        now = min(now, _now(until))
    since = _since(since, now)
    deadline = time.monotonic() + COLLECTION_SECONDS
    allowed_errors = {"unapproved_source", "source_time_limit", "unapproved_redirect", "source_unavailable",
                      "source_content_type", "source_size_limit", "source_size_or_time_limit", "source_redirect_limit",
                      "invalid_source_bytes", "unsupported_source_encoding", "unsupported_feed_declaration",
                      "unsupported_feed_structure", "invalid_verification_clock",
                      "supporting_pdf_link_missing", "supporting_pdf_identity_mismatch",
                      "pdf_invalid", "pdf_parser_unavailable", "pdf_encrypted", "pdf_extraction_forbidden", "pdf_page_limit",
                      "pdf_unreadable_page", "pdf_text_limit", "pdf_parse_failed", "pdf_time_limit"}
    def error_code(exc):
        return str(exc) if isinstance(exc, ValueError) and str(exc) in allowed_errors else "source_read_failed"
    def feed(url):
        source = HOSTS[urlsplit(url).hostname]
        try:
            payload, final = _download(url, deadline)
            if final != url:
                raise ValueError("unapproved_redirect")
            return {"source": source, "items": _feed_items(payload, url, now, since), "error": None}
        except Exception as exc:
            return {"source": source, "items": [], "error": error_code(exc)}
    batches = _parallel(list(active_feeds.values()), feed, deadline)
    def stable_order(item):
        # Within one publication day use a deterministic identity order, not a
        # guessed midnight timestamp for releases whose time is unknown.
        rank = fsa_source.priority(item) if item["source"] == "金融庁" else 0
        return (-date.fromisoformat(item["published_date"]).toordinal(), item["source"], rank, item["url"])
    by_source = {source: [] for source in active_feeds}
    report = {source: {"feed_status": "not_completed", "status": "fetch_incomplete", "candidates": 0,
                       "selected": 0, "completed": 0, "accepted": 0, "errors": []} for source in active_feeds}
    for batch in batches:
        row = report[batch["source"]]
        row["feed_status"] = "failed" if batch["error"] else "ok"
        row["status"] = "feed_failed" if batch["error"] else "no_matching_candidates"
        if batch["error"]:
            row["errors"].append(batch["error"])
        for item in batch["items"]:
            by_source[item["source"]].append(item)
        row["candidates"] = len(batch["items"])
    for items in by_source.values():
        items.sort(key=stable_order)
    candidates = [item for pair in zip_longest(*by_source.values()) for item in pair if item is not None]
    seen, selected = set(), []
    for item in candidates:
        key = (item["url"], item["published_date"])
        if key not in seen:
            selected.append(item)
            seen.add(key)
            report[item["source"]]["selected"] += 1
        if len(selected) >= MAX_CANDIDATES:
            break
    def fetch(item):
        try:
            payload, final = _download(item["url"], deadline)
            article = _extract_article(payload, item, final, now, since, observed_at=clock(), deadline=deadline)
            if article is not None:
                verified = clock()
                if (type(verified) not in (int, float) or not math.isfinite(verified) or verified <= 0
                        or verified < article['observed_at']):
                    raise ValueError("invalid_verification_clock")
                article["body_verified_at"] = verified
            return {"item": item, "article": article, "error": None if article else "body_or_date_unverified"}
        except Exception as exc:
            return {"item": item, "article": None, "error": error_code(exc)}
    completed = {}
    for result in _parallel(selected, fetch, deadline):
        item, article = result["item"], result["article"]
        row = report[item["source"]]
        row["completed"] += 1
        if article:
            completed[(item["url"], item["published_date"])] = article
            row["accepted"] += 1
        elif result["error"] not in row["errors"]:
            row["errors"].append(result["error"])
    # Completion order must not determine which publisher survives the return
    # cap. Reapply the fair candidate order before selecting successful records.
    records = [completed[(item["url"], item["published_date"])] for item in selected
               if (item["url"], item["published_date"]) in completed][:MAX_ARTICLES]
    for source, row in report.items():
        if row["selected"]:
            if row["accepted"]:
                row["status"] = ("collected_partial" if row["errors"] or row["completed"] < row["selected"]
                                 else "collected")
            else:
                row["status"] = "fetch_incomplete" if row["completed"] < row["selected"] else "articles_unavailable"
        row["returned"] = sum(record["source"] == source for record in records)
        row["errors"].sort()
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update(report)
    return sorted(records, key=stable_order)
