"""Read the inspected Cabinet Office monthly economic report (月例経済報告).

The RSS item points at a rolling index page. The report itself is the dated
PDF linked from that page. A record is accepted only when four independent
facts agree: the RSS calendar day, the dated PDF path, the index row for the
same month, and the PDF first page (month, full date and 内閣府 attribution).
RSS time is delivery evidence, not an original release time, so the record is
date-only. Other Cabinet Office pages (meetings, committees, statistics
indexes) are outside this source scope.
"""
from datetime import date, datetime, timedelta, timezone
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

SOURCE = "内閣府"
FEED_URL = "https://www.cao.go.jp/rss/news.rdf"
FEED_HOST = "www.cao.go.jp"
ARTICLE_HOST = "www5.cao.go.jp"
INDEX_PATH = "/keizai3/getsurei/getsurei-index.html"
INDEX_URL = "https://" + ARTICLE_HOST + INDEX_PATH
SCOPE = "official_cao_getsurei_pdf_v1"
EVIDENCE = "pdf_first_page_date_issuer_index_row_url_and_rss_day"
_PDF_PATH = re.compile(r"/keizai3/getsurei/(\d{4})/(\d{2})(\d{2})getsurei/main\.pdf")
_TITLE = re.compile(r"月例経済報告（(1[0-2]|[1-9])月）")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00")
_JST = timezone(timedelta(hours=9))
_REIWA = r"令和(\d{1,2})年(\d{1,2})月(\d{1,2})日"


def _compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def article_path(path):
    """Accept only the fixed index page and dated monthly report PDFs."""
    if path == INDEX_PATH:
        return True
    match = _PDF_PATH.fullmatch(path) if isinstance(path, str) else None
    if match is None:
        return False
    try:
        date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return False
    return True


def pdf_path_day(path):
    match = _PDF_PATH.fullmatch(path) if isinstance(path, str) else None
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def eligible_title(title):
    return isinstance(title, str) and _TITLE.fullmatch(title) is not None


def title_month(title):
    match = _TITLE.fullmatch(title) if isinstance(title, str) else None
    return int(match.group(1)) if match else None


def feed_publication(value):
    """Return only the Japan calendar day of the feed's JST delivery time."""
    if not isinstance(value, str) or not _ISO.fullmatch(value.strip()):
        return None
    try:
        day = datetime.fromisoformat(value.strip()).astimezone(_JST).date()
    except ValueError:
        return None
    return {"published_at": None, "published_date": day.isoformat(),
            "publication_precision": "day"}


def valid_cao_record(value):
    """Revalidate the reviewed PDF scope wherever the record is restored."""
    if not isinstance(value, dict):
        return False
    url, title = value.get("url"), value.get("title")
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
        day = date.fromisoformat(value.get("published_date"))
    except (ValueError, TypeError):
        return False
    return (parsed is not None and parsed.scheme == "https" and parsed.hostname == ARTICLE_HOST
            and parsed.port in (None, 443) and not parsed.query and not parsed.fragment
            and pdf_path_day(parsed.path) == day and eligible_title(title)
            and title_month(title) == day.month
            and value.get("source") == SOURCE and value.get("source_scope") == SCOPE
            and value.get("publication_evidence") == EVIDENCE
            and value.get("publication_precision") == "day" and value.get("published_at") is None
            and value.get("evidence_url") == url)


def _first_page_matches(body, day, month):
    """Month heading, one full date matching the feed day, and issuer line."""
    head = _compact(body[:900])
    reiwa = day.year - 2018
    # NFKC folds the full-width parentheses and digits of the PDF to ASCII.
    heading = re.match(r"\(令和(\d{1,2})年(\d{1,2})月\)", head)
    if (heading is None or int(heading.group(1)) != reiwa or int(heading.group(2)) != month
            or day.month != month):
        return False
    dates = re.findall(_REIWA, head)
    return (len(dates) == 1 and tuple(map(int, dates[0])) == (reiwa, day.month, day.day)
            and re.search(_REIWA + "内閣府", head) is not None)


def _index_links(document, sources):
    """Month-row links to dated report PDFs: [(row heading, href), ...]."""
    found = []
    for row in (n for n in document.nodes if n.tag == "tr"):
        cells = [c for c in row.children if not isinstance(c, str) and c.tag in ("th", "td")]
        if len(cells) < 2 or cells[0].tag != "th" or cells[1].tag != "td":
            continue
        links = [n for n in document.nodes if n.tag == "a" and sources._descends(n, cells[1])]
        if len(links) == 1 and isinstance(links[0].attrs.get("href"), str):
            found.append((_compact(sources._body_text(cells[0])), links[0].attrs["href"]))
    return found


def extract_cao_article(document, item, original, final, now, since, observed_at,
                        deadline, download, pdf_text):
    """Fail closed unless the index row, PDF path, PDF page and RSS day agree."""
    import official_news_sources as sources
    if (original != INDEX_URL or final != INDEX_URL or not isinstance(item, dict)
            or item.get("source") != SOURCE or item.get("url") != INDEX_URL
            or not eligible_title(item.get("title"))
            or item.get("published_at") is not None
            or item.get("publication_precision") != "day"
            or not isinstance(item.get("published_date"), str)):
        return None
    try:
        feed_day = date.fromisoformat(item["published_date"])
    except ValueError:
        return None
    month = title_month(item["title"])
    mains = [n for n in document.nodes if n.tag == "main" and n.attrs.get("id") == "contents"]
    headings = [n for n in document.nodes if n.tag == "h1" and mains and sources._descends(n, mains[0])]
    if (len(mains) != 1 or len(headings) != 1
            or _compact(sources._body_text(headings[0])) != "月例経済報告"):
        return None
    wanted = []
    for heading, href in _index_links(document, sources):
        target = urlsplit(urljoin(INDEX_URL, href))
        if (target.scheme == "https" and target.hostname == ARTICLE_HOST and not target.query
                and pdf_path_day(target.path) == feed_day):
            wanted.append((heading, target.path))
    if len(wanted) != 1 or wanted[0][0] != f"{month}月":
        return None
    url = "https://" + ARTICLE_HOST + wanted[0][1]
    payload, pdf_final = download(url, deadline)
    if pdf_final != url:
        return None
    body = pdf_text(payload, deadline)
    if not _first_page_matches(body, feed_day, month):
        return None
    publication = sources._publication(feed_day.isoformat())
    record = sources._record(item, url, url, body, publication, observed_at, now, since)
    if record is not None:
        record.update(source_scope=SCOPE, publication_evidence=EVIDENCE, attachments_verified=False)
    return record
