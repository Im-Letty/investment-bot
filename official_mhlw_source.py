"""Read the inspected 厚生労働省 monthly labour survey release (毎月勤労統計調査 確報).

The RSS item points at the release page. The release itself is the 概況 PDF
linked from that page. A record is accepted only when five independent facts
agree: the RSS calendar day, the year/month in the dated page path, the page's
own release date and heading, the PDF path, and the PDF first page (heading,
one full date and the 厚生労働省 attribution). RSS time is delivery evidence,
not an original release time, so the record is date-only. Only the first PDF
page (the written summary) is read; the numeric tables after it are not.
Other 厚生労働省 pages (councils, notices, corrections) are outside scope.
"""
from datetime import date, datetime, timedelta, timezone
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

SOURCE = "厚生労働省"
FEED_URL = "https://www.mhlw.go.jp/stf/news.rdf"
HOST = "www.mhlw.go.jp"
SCOPE = "official_mhlw_monthly_labour_pdf_v1"
EVIDENCE = "pdf_first_page_date_title_issuer_page_date_url_and_rss_day"
PDF_PAGES = 1
_PAGE = re.compile(r"/toukei/itiran/roudou/monthly/r(\d{2})/(\d{2})(\d{2})r/(\d{2})(\d{2})r\.html")
_PDF = re.compile(r"/toukei/itiran/roudou/monthly/r(\d{2})/(\d{2})(\d{2})r/dl/pdf(\d{2})(\d{2})r\.pdf")
_TITLE = re.compile(r"毎月勤労統計調査ー(\d{4})\(令和(\d{1,2})\)年(1[0-2]|[1-9])月分結果確報")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00")
_JST = timezone(timedelta(hours=9))
_DATE = re.compile(r"(\d{4})\(令和(\d{1,2})\)年(\d{1,2})月(\d{1,2})日")


def _compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def _path_month(path, pattern):
    """(year, month) when the era year, folder and file name all agree."""
    match = pattern.fullmatch(path) if isinstance(path, str) else None
    if match is None:
        return None
    era, folder_year, folder_month, file_year, file_month = map(int, match.groups())
    year = 2000 + folder_year
    if (folder_year, folder_month) != (file_year, file_month) or era != year - 2018 or not 1 <= folder_month <= 12:
        return None
    return year, folder_month


def page_month(path):
    return _path_month(path, _PAGE)


def pdf_month(path):
    return _path_month(path, _PDF)


def article_path(path):
    """Accept only the dated monthly release page and its 概況 PDF."""
    return page_month(path) is not None or pdf_month(path) is not None


def eligible_title(title):
    return title_month(title) is not None


def title_month(title):
    """(year, month) of an exact '毎月勤労統計調査ー…年N月分結果確報' title."""
    match = _TITLE.fullmatch(_compact(title)) if isinstance(title, str) else None
    if match is None:
        return None
    year, era = int(match.group(1)), int(match.group(2))
    return (year, int(match.group(3))) if era == year - 2018 else None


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


def valid_mhlw_record(value):
    """Revalidate the reviewed release scope wherever the record is restored."""
    if not isinstance(value, dict):
        return False
    url, title = value.get("url"), value.get("title")
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
        day = date.fromisoformat(value.get("published_date"))
    except (ValueError, TypeError):
        return False
    return (parsed is not None and parsed.scheme == "https" and parsed.hostname == HOST
            and parsed.port in (None, 443) and not parsed.query and not parsed.fragment
            and page_month(parsed.path) is not None and eligible_title(title)
            and title_month(title) == page_month(parsed.path)
            and (day.year, day.month) >= page_month(parsed.path)
            and value.get("source") == SOURCE and value.get("source_scope") == SCOPE
            and value.get("publication_evidence") == EVIDENCE
            and value.get("publication_precision") == "day" and value.get("published_at") is None
            and isinstance(value.get("evidence_url"), str)
            and pdf_month(urlsplit(value["evidence_url"]).path) == page_month(parsed.path)
            and urlsplit(value["evidence_url"]).hostname == HOST)


def _first_page_matches(body, day, month_key):
    """Heading, exactly one full date equal to the feed day, and the issuer."""
    head = _compact(body[:3000])
    year, month = month_key
    heading = f"毎月勤労統計調査{year}(令和{year - 2018})年{month}月分結果確報"
    dates = {tuple(map(int, found)) for found in _DATE.findall(head)}
    return (heading in head and "厚生労働省" in head
            and dates == {(day.year, day.year - 2018, day.month, day.day)})


def extract_mhlw_article(document, item, original, final, now, since, observed_at,
                         deadline, download, pdf_text):
    """Fail closed unless the page, PDF, PDF first page and RSS day agree."""
    import official_news_sources as sources
    if (original != final or not isinstance(item, dict) or item.get("source") != SOURCE
            or item.get("url") != original or not eligible_title(item.get("title"))
            or item.get("published_at") is not None
            or item.get("publication_precision") != "day"
            or not isinstance(item.get("published_date"), str)):
        return None
    key = title_month(item["title"])
    if key is None or page_month(urlsplit(original).path) != key:
        return None
    try:
        feed_day = date.fromisoformat(item["published_date"])
    except ValueError:
        return None
    contents = [n for n in document.nodes if n.tag == "div" and n.attrs.get("id") == "contents"]
    headings = [n for n in document.nodes if n.tag == "h1" and n.attrs.get("id") == "pageTitle"]
    if len(contents) != 1 or len(headings) != 1 or len([n for n in document.nodes if n.tag == "h1"]) != 1:
        return None
    # The page heading has no 'ー' and a space; the feed title has 'ー' and none.
    if _compact(sources._body_text(headings[0])) != _compact(item["title"]).replace("ー", ""):
        return None
    dated = [_compact(sources._body_text(n)) for n in document.nodes
             if n.tag == "p" and "al-right" in n.attrs.get("class", "").split()
             and sources._descends(n, contents[0])]
    page_dates = [tuple(map(int, _DATE.fullmatch(text).groups())) for text in dated if _DATE.fullmatch(text)]
    if page_dates != [(feed_day.year, feed_day.year - 2018, feed_day.month, feed_day.day)]:
        return None
    links = [n for n in document.nodes if n.tag == "a" and sources._descends(n, contents[0])
             and "ico-pdf" in (n.parent.attrs.get("class", "").split() if n.parent else [])
             and _compact(sources._body_text(n)) == "概況"]
    if len(links) != 1 or not isinstance(links[0].attrs.get("href"), str):
        return None
    target = urlsplit(urljoin(original, links[0].attrs["href"]))
    if (target.scheme != "https" or target.hostname != HOST or target.query or target.fragment
            or target.port not in (None, 443) or pdf_month(target.path) != key):
        return None
    url = "https://" + HOST + target.path
    payload, pdf_final = download(url, deadline)
    if pdf_final != url:
        return None
    body = pdf_text(payload, deadline)
    if not _first_page_matches(body, feed_day, key):
        return None
    publication = sources._publication(feed_day.isoformat())
    record = sources._record(item, original, original, body, publication, observed_at, now, since)
    if record is not None:
        record.update(evidence_url=url, source_scope=SCOPE, publication_evidence=EVIDENCE,
                      attachments_verified=False)
    return record
