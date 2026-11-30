"""Shared public RSS snapshots; slow feeds never block an existing snapshot."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Condition, Thread
import gzip
import io
import json
import logging
import math
import os
import re
import time
import unicodedata
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

import feedparser
from news_copy_policy import COPY_LENGTH_POLICY, summary_bounds

logger = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
MAX_FEED_ENTRIES = 40


NEWS_FEEDS = {
    "NHK経済": "https://www.nhk.or.jp/rss/news/cat5.xml",
    "NHK株・企業": "https://www.nhk.or.jp/rss/news/cat4.xml",
    "ロイター経済": "https://feeds.reuters.com/reuters/businessNews",
    "ロイター米国株": "https://feeds.reuters.com/reuters/companyNews",
}
WEB_NEWS_SOURCES = ("NHK経済", "ロイター経済")
OFFICIAL_NEWS_SOURCES = ("総務省統計局", "財務省", "日本銀行", "金融庁", "内閣府", "厚生労働省")
PUBLISHED_NEWS_SOURCES = WEB_NEWS_SOURCES + OFFICIAL_NEWS_SOURCES


def _safe_url(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(ord(char) < 33 or ord(char) == 127 for char in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            return None
        # Accessing port also rejects malformed ports before exposing a link.
        parsed.port
        return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(),
                           parsed.path or "/", parsed.query, ""))
    except ValueError:
        return None


def _publication_time(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    try:
        published = datetime.fromtimestamp(value, timezone.utc)
        published.astimezone(JST)
        return published
    except (ValueError, OverflowError, OSError):
        return None


def _feed_record(entry):
    # FeedParserDict aliases a missing published key to updated. A plain dict
    # prevents an article's edit time being mistaken for its original date.
    entry = dict(entry)
    title = str(entry.get("title") or "").strip()[:1000]
    if not title:
        return None
    links = entry.get("links") or []
    candidates = [link.get("href") for link in links if link.get("rel") == "canonical"]
    candidates.extend((entry.get("canonical"), entry.get("link")))
    candidates.extend(link.get("href") for link in links if link.get("rel") == "alternate")
    url = next((safe for candidate in candidates if (safe := _safe_url(candidate))), None)
    published = None
    raw_date = entry.get("published")
    if isinstance(raw_date, str):
        # Feedparser normalizes impossible ISO dates (for example February 30).
        # Validate the original RSS/Atom date strictly and require its timezone.
        try:
            try:
                published = datetime.fromisoformat(raw_date.strip().replace("Z", "+00:00"))
            except ValueError:
                published = parsedate_to_datetime(raw_date)
            published = published.astimezone(timezone.utc) if published.tzinfo else None
        except (TypeError, ValueError, OverflowError):
            published = None
    if published:
        published = _publication_time(published.timestamp())
    return {"title": title, "url": url,
            "published_at": published.timestamp() if published else None,
            "published_date": published.astimezone(JST).date().isoformat() if published else None}


def fetch_feed(url):
    # Parse bytes so feedparser cannot make an unbounded network request.
    deadline = time.monotonic() + 10
    request = Request(url, headers={"User-Agent": feedparser.USER_AGENT,
                                   "Accept-Encoding": "identity"})
    # Keep the original feedparser urllib transport and feed client identity.
    # read1 returns available buffered bytes without filling a large chunk or
    # paying Python iteration overhead for every byte on a small server.
    with urlopen(request, timeout=8) as response:
        content = bytearray()
        while True:
            if time.monotonic() > deadline:
                raise ValueError("RSS response exceeded its time budget")
            chunk = response.read1(64 * 1024)
            content.extend(chunk)
            if len(content) > 2_000_000 or time.monotonic() > deadline:
                raise ValueError("RSS response exceeded its size/time budget")
            if not chunk:
                break
        # identity was requested, but tolerate a server returning gzip anyway.
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(content)) as compressed:
                content = compressed.read(2_000_001)
            if len(content) > 2_000_000:
                raise ValueError("RSS response exceeded its decoded size budget")
    parsed = feedparser.parse(bytes(content))
    records = tuple(record for entry in parsed.entries[:MAX_FEED_ENTRIES]
                    if (record := _feed_record(entry)))
    if not records and not parsed.get("version"):
        raise ValueError("RSS response contained no usable headlines")
    return records


class NewsCache:
    def __init__(self, feeds=None, fetcher=fetch_feed, *, ttl=120,
                 max_stale=900, retry_after=30, cold_wait=4, clock=time.time):
        self.feeds = dict(NEWS_FEEDS if feeds is None else feeds)
        self.fetcher = fetcher
        self.ttl, self.max_stale = ttl, max_stale
        self.retry_after, self.cold_wait = retry_after, cold_wait
        self.clock = clock
        self._condition = Condition()
        self._values = {}
        self._source_status = {label: "pending" for label in self.feeds}
        self._pending_sources = set()
        self._refreshing = False
        self._next_attempt = 0

    def _snapshot(self):
        now, items, times = self.clock(), [], {}
        for label in self.feeds:
            records, fetched_at = self._values.get(label, ((), 0))
            if label in self._values and 0 <= now - fetched_at <= self.max_stale:
                items.extend({**deepcopy(record), "source": label} for record in records)
                times[label] = fetched_at
        fetched_at = min(times.values()) if times else None
        statuses = {label: ("expired" if status in ("ok", "empty") and label not in times else status)
                    for label, status in self._source_status.items()}
        return {"news": items, "fetched_at": fetched_at,
                "source_fetched_at": times, "refreshing": self._refreshing,
                "source_status": statuses,
                "source_stale": {label: now - stamp >= self.ttl for label, stamp in times.items()},
                "source_refreshing": {label: label in self._pending_sources for label in self.feeds},
                "stale": any(now - stamp >= self.ttl for stamp in times.values())}

    def snapshot(self, *, wait=True):
        with self._condition:
            if not self._refreshing and self.clock() >= self._next_attempt:
                self._refreshing = True
                self._pending_sources = set(self.feeds)
                try:
                    Thread(target=self._refresh, daemon=True).start()
                except Exception:
                    self._refreshing = False
                    self._pending_sources.clear()
                    self._next_attempt = self.clock() + self.retry_after
                    self._condition.notify_all()
            # A cold visitor can use the first completed feed. Other visitors
            # immediately receive a copy of the most recent usable snapshot.
            if wait and not self._snapshot()["news"] and self._refreshing:
                self._condition.wait_for(
                    lambda: bool(self._snapshot()["news"]) or not self._refreshing,
                    timeout=self.cold_wait)
            return self._snapshot()

    def _refresh(self):
        successes = 0
        try:
            with ThreadPoolExecutor(max_workers=max(1, len(self.feeds))) as pool:
                pending = {pool.submit(self.fetcher, url): label
                           for label, url in self.feeds.items()}
                for future in as_completed(pending):
                    try:
                        records = []
                        for item in future.result()[:MAX_FEED_ENTRIES]:
                            # Test fetchers and older integrations may still
                            # provide title strings; their raw report remains usable.
                            record = deepcopy(item) if isinstance(item, dict) else {"title": item}
                            record["title"] = str(record.get("title") or "").strip()[:1000]
                            if record["title"]:
                                records.append(record)
                    except Exception as error:
                        logger.warning("RSS refresh failed source=%s error=%s status=%s",
                                       pending[future], type(error).__name__,
                                       getattr(error, "code", "-"))
                        with self._condition:
                            self._source_status[pending[future]] = "error"
                            self._pending_sources.discard(pending[future])
                        continue
                    with self._condition:
                        self._values[pending[future]] = (tuple(records), self.clock())
                        self._source_status[pending[future]] = "ok" if records else "empty"
                        self._pending_sources.discard(pending[future])
                        successes += 1
                        self._condition.notify_all()
        finally:
            with self._condition:
                delay = self.ttl if successes == len(self.feeds) else self.retry_after
                self._next_attempt = self.clock() + delay
                self._refreshing = False
                self._pending_sources.clear()
                self._condition.notify_all()


news_cache = NewsCache()


def load_reviewed_supplements(path=None):
    """Read explicit editorial approvals; missing or invalid files approve none."""
    try:
        approvals = json.loads(Path(path or Path(__file__).with_name("news-supplements.json")).read_text(encoding="utf-8"))
        if not isinstance(approvals, list) or any(
                not isinstance(item, dict) or not _safe_url(item.get("url"))
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()
                for item in approvals):
            return []
        return [{"url": _safe_url(item["url"]), "reason": item["reason"].strip()[:1000]}
                for item in approvals]
    except (OSError, ValueError, TypeError):
        return []


def _official_window(value, edition):
    """Every official edition has explicit, validated JST source boundaries."""
    try:
        day = datetime.strptime(edition, "%Y-%m-%d").replace(tzinfo=JST)
        if day.date().isoformat() != edition or not isinstance(value, dict):
            return None
        if type(value.get('version')) is int and value['version'] == 3:
            from morning_news_window import RECOVERY_WINDOW_FIELDS, manifest_window
            if set(value) != set(RECOVERY_WINDOW_FIELDS) or value.get('edition_date') != edition:
                return None
            try:
                return manifest_window(value)
            except ValueError:
                return None
        if type(value.get("version")) is int and value["version"] == 2:
            fields = {"version", "kind", "edition_date", "window_start", "cutoff_at"}
            if (set(value) != fields or value["kind"] != "intraday" or value["edition_date"] != edition
                    or any(_publication_time(value[k]) is None or value[k] <= 0
                           for k in ("window_start", "cutoff_at"))):
                return None
            cutoff = datetime.fromtimestamp(value["cutoff_at"], JST)
            if (cutoff.date() != day.date() or not 9 <= cutoff.hour < 23
                    or value["window_start"] != day.replace(hour=7, minute=30).timestamp()):
                return None
            return deepcopy(value)
        previous = day - timedelta(days=1)
        expected = {"version": 1, "edition_date": edition,
                    "window_start": previous.replace(hour=8).timestamp(),
                    "carryover_start": previous.replace(hour=7, minute=30).timestamp(),
                    "cutoff_at": day.replace(hour=7, minute=30).timestamp()}
        if (set(value) != set(expected) or type(value["version"]) is not int
                or any(_publication_time(value[k]) is None for k in
                       ("window_start", "carryover_start", "cutoff_at")) or value != expected):
            return None
        return expected
    except (ValueError, TypeError, OverflowError):
        return None


def _official_ref(ref, window):
    """Keep date precision and verified-version provenance in public references."""
    if not isinstance(ref, dict):
        return None
    source, title, url = ref.get("source"), ref.get("title"), _safe_url(ref.get("url"))
    if not isinstance(source, str):
        return None
    expected_host = {"総務省統計局": "www.stat.go.jp", "財務省": "www.mof.go.jp",
                     "日本銀行": "www.boj.or.jp", "金融庁": "www.fsa.go.jp",
                     "内閣府": "www5.cao.go.jp", "厚生労働省": "www.mhlw.go.jp"}.get(source)
    try:
        parsed = urlsplit(url or "")
        allowed_url = (parsed.scheme == "https" and parsed.hostname == expected_host
                       and parsed.port in (None, 443) and not parsed.query)
        if source == "日本銀行":
            allowed_url = allowed_url and bool(re.fullmatch(
                r"/mopo/mpmdeci/(?:state_\d{4}/k\d{6}[a-z]?\.html?|mpr_\d{4}/k\d{6}[a-z]?\.pdf)", parsed.path))
        if source == "金融庁":
            from official_fsa_source import article_path, eligible_title
            allowed_url = allowed_url and article_path(parsed.path) and eligible_title(title)
        if source == "内閣府":
            from official_cao_source import eligible_title as cao_title, pdf_path_day
            allowed_url = allowed_url and pdf_path_day(parsed.path) is not None and cao_title(title)
        if source == "厚生労働省":
            from official_mhlw_source import page_month, title_month as mhlw_title_month
            allowed_url = (allowed_url and page_month(parsed.path) is not None
                           and mhlw_title_month(title) == page_month(parsed.path))
    except ValueError:
        return None
    if (not expected_host or not isinstance(title, str) or not title.strip() or len(title) > 1000
            or not url or not allowed_url):
        return None
    published_at, verified_at = ref.get("published_at"), ref.get("body_verified_at")
    stamp, verified = _publication_time(published_at), _publication_time(verified_at)
    digest = ref.get("body_sha256")
    if (verified is None or verified_at > window.get("snapshot_at", window["cutoff_at"])
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        return None
    try:
        published_day = datetime.strptime(ref.get("published_date", ""), "%Y-%m-%d").date()
        if published_day.isoformat() != ref["published_date"]:
            return None
    except (ValueError, TypeError):
        return None
    if source == "内閣府" and (ref.get("publication_precision") != "day"
            or ref.get("published_at") is not None
            or pdf_path_day(parsed.path) != published_day):
        return None
    if source == "厚生労働省" and (ref.get("publication_precision") != "day"
            or ref.get("published_at") is not None
            or (published_day.year, published_day.month) < page_month(parsed.path)):
        return None
    if source == "金融庁" and (ref.get("publication_precision") != "day"
            or ref.get("published_at") is not None
            or not re.search(r"/" + published_day.strftime("%Y%m%d") +
                             r"(?:_[a-z0-9]+|[a-z]+)?\.html$", parsed.path)):
        return None
    edition_day = datetime.fromtimestamp(window["cutoff_at"], JST).date()
    previous_day = edition_day - timedelta(days=1)
    precision, route = ref.get("publication_precision"), ref.get("selection_route")
    intraday = window.get("kind") == "intraday"
    if intraday and (route != "intraday" or published_day != edition_day or "published_at" not in ref
            or verified_at < window["window_start"]
            or "deferred_from" in ref or "deferred_reason" in ref):
        return None
    deferred = route == "deferred"
    if deferred:
        if (ref.get("deferred_from") != previous_day.isoformat()
                or ref.get("deferred_reason") not in ("late_verification", "review_failed", "omitted")
                or (ref.get("deferred_reason") == "late_verification"
                    and verified_at <= window["carryover_start"])):
            return None
    elif "deferred_from" in ref or "deferred_reason" in ref:
        return None
    if precision == "day":
        if (ref.get("published_at") is not None or published_day > verified.astimezone(JST).date()
                or (not intraday and not deferred
                    and (route != "date_only" or published_day not in (previous_day, edition_day)))
                or (deferred and not previous_day - timedelta(days=1) <= published_day <= previous_day)):
            return None
    elif precision == "second":
        if (stamp is None or stamp.astimezone(JST).date() != published_day
                or published_at > verified_at or published_at > window["cutoff_at"]):
            return None
        if intraday:
            if not window["window_start"] <= published_at <= window["cutoff_at"]:
                return None
        elif deferred:
            if not window["window_start"] - 86400 <= published_at <= window["carryover_start"]:
                return None
        elif route == "main":
            if not window["window_start"] <= published_at <= window["cutoff_at"]:
                return None
        elif route == "carryover":
            if not window["carryover_start"] < published_at < window["window_start"]:
                return None
        else:
            return None
    else:
        return None
    # Datetimes validate calendar dates, but only retain microsecond precision.
    # Preserve the validated numeric provenance and compare its exact values.
    result = {"source": source, "title": title, "url": url,
              "published_at": published_at,
              "published_date": published_day.isoformat(), "publication_precision": precision,
              "body_sha256": digest, "body_verified_at": verified_at, "selection_route": route}
    if deferred:
        result.update(deferred_from=ref["deferred_from"], deferred_reason=ref["deferred_reason"])
    return result


LEAD_OTHER_NEWS_STRUCTURE = "lead-plus-other-news-v1"


def _validated_digest(value):
    """Validate authored Japanese copy and the original articles it summarizes."""
    if not isinstance(value, dict) or value.get("lang") != "ja":
        return None
    edition, headline, summary = (value.get(field) for field in ("edition_date", "headline", "summary"))
    refs = value.get("article_refs")
    mode = value.get("publication_mode")
    if mode not in (None, "curated"):
        return None
    curated = mode == "curated"
    policy = value.get("copy_length_policy")
    if "copy_length_policy" in value and policy != COPY_LENGTH_POLICY:
        return None
    try:
        overview_min, overview_max = summary_bounds("overview", policy)
        article_min, article_max = summary_bounds("article", policy)
    except ValueError:
        return None
    window = _official_window(value.get("source_window"), edition) if "source_window" in value else None
    if "source_window" in value and (window is None or not curated):
        return None
    structure = value.get("reading_structure")
    if "reading_structure" in value and (structure != LEAD_OTHER_NEWS_STRUCTURE
            or not window or not curated or policy != COPY_LENGTH_POLICY
            or "article_summaries" not in value):
        return None
    if (not isinstance(edition, str) or not isinstance(headline, str)
            or not 1 <= len(headline.strip()) <= 80 or not isinstance(summary, str)
            or not overview_min <= len(summary.strip()) <= overview_max
            or not isinstance(refs, list) or not 1 <= len(refs) <= 3):
        return None
    articles, identities = [], set()
    for ref in refs:
        if not isinstance(ref, dict):
            return None
        source, title = ref.get("source"), ref.get("title")
        url, published = _safe_url(ref.get("url")), _publication_time(ref.get("published_at"))
        official = _official_ref(ref, window) if window else None
        if window:
            if official is None:
                return None
        elif (source not in WEB_NEWS_SOURCES or not isinstance(title, str)
                or not title.strip() or len(title) > 1000 or not url or published is None
                or published.astimezone(JST).date().isoformat() != edition):
            return None
        identity = (source, url, official["published_at"] if official is not None
                    else published.timestamp() if published else None, title)
        if identity in identities:
            return None
        identities.add(identity)
        articles.append(official or dict(zip(("source", "url", "published_at", "title"), identity)))
    result = {"edition_date": edition, "lang": "ja", "headline": headline.strip(),
              "summary": summary.strip(), "article_refs": articles}
    if policy is not None:
        result["copy_length_policy"] = policy
    if window:
        result["source_window"] = window
    if "article_summaries" in value:
        details = value["article_summaries"]
        if not isinstance(details, list) or len(details) != len(articles):
            return None
        validated, covered = [], set()
        for detail in details:
            if not isinstance(detail, dict):
                return None
            source, title = detail.get("source"), detail.get("title")
            url = _safe_url(detail.get("url"))
            published = _publication_time(detail.get("published_at"))
            heading, body = detail.get("headline"), detail.get("summary")
            if (not isinstance(source, str) or not isinstance(title, str)
                    or not url or (published is None and not window) or not isinstance(heading, str)
                    or not 1 <= len(heading.strip()) <= 80 or not isinstance(body, str)
                    or not article_min <= len(body.strip()) <= article_max):
                return None
            normalized = _official_ref(detail, window) if window else None
            if window and normalized is None:
                return None
            identity = (source, url, normalized["published_at"] if window
                        else published.timestamp() if published else None, title)
            if identity not in identities or identity in covered:
                return None
            covered.add(identity)
            normalized = normalized if window else dict(zip(("source", "url", "published_at", "title"), identity))
            if window and normalized not in articles:
                return None
            validated.append({**normalized,
                              "headline": heading.strip(), "summary": body.strip()})
        # Equal lengths plus unique exact identities require complete coverage.
        # The new reading structure binds the lead to the first reference and
        # the other independent stories to the same reviewed order. Older saved
        # editions retain their existing coverage-only contract.
        if structure is not None and any(
                detail["url"] != ref["url"] for detail, ref in zip(validated, articles)):
            return None
        result["article_summaries"] = validated
    if structure is not None:
        result["reading_structure"] = structure
    if curated:
        reviewed_at = value.get("reviewed_at")
        reviewed = _publication_time(reviewed_at)
        titles = {" ".join(unicodedata.normalize("NFKC", ref["title"]).casefold().split())
                  for ref in articles}
        if (reviewed is None or reviewed.astimezone(JST).date().isoformat() != edition
                or reviewed_at < max(ref.get("body_verified_at", ref["published_at"]) for ref in articles)
                or (window and reviewed_at < window.get("snapshot_at", window["cutoff_at"]))
                or len({ref["url"] for ref in articles}) != len(articles)
                or len(titles) != len(articles)):
            return None
        result.update(publication_mode="curated", reviewed_at=reviewed_at)
        if window and "publish_at" not in value:
            return None
        if "publish_at" in value:
            release = _publication_time(value["publish_at"])
            earliest_release = (window["cutoff_at"] + (0 if window.get("kind") == "intraday" else 1800)
                                if window else None)
            if (release is None or value["publish_at"] < reviewed_at
                    or release.astimezone(JST).date().isoformat() != edition
                    or (window and value["publish_at"] < earliest_release)):
                return None
            result["publish_at"] = value["publish_at"]
    return result


def _read_digest_file(path):
    try:
        values = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(values, list):
            return []
        digests = [_validated_digest(value) for value in values]
        return digests if all(digest is not None for digest in digests) else []
    except (OSError, ValueError, TypeError):
        return []


def load_reviewed_digests(path=None):
    """Merge committed editions with privately persisted scheduled publications.

    Reading never starts a network request. Broken runtime data cannot remove
    the deployed last-good edition. Explicit paths keep CLI/test behavior.
    """
    if path is not None:
        return _read_digest_file(path)
    baseline = _read_digest_file(Path(__file__).with_name("news-digests.json"))
    runtime = _read_digest_file(os.environ.get("NEWS_RUNTIME_PATH", "/tmp/kn-daily-news.json"))
    by_date = {item["edition_date"]: item for item in baseline}
    for item in runtime:
        previous = by_date.get(item["edition_date"])
        if previous is None or item.get("reviewed_at", 0) > previous.get("reviewed_at", 0):
            by_date[item["edition_date"]] = item
    return sorted(by_date.values(), key=lambda item: item["edition_date"])[-30:]


def _select_reviewed_digest(news, edition, reviewed_digests):
    # A changing feed must never attach yesterday's copy, or a summary of only
    # part of the selected news, to a new set of articles. Match before translation.
    if not news or not reviewed_digests or any(not isinstance(item.get("source"), str) for item in news):
        return None
    fields = ("source", "url", "published_at", "title")
    selected = {tuple(item[field] for field in fields) for item in news}
    matches = []
    for value in reviewed_digests:
        digest = _validated_digest(value)
        if (digest is None or digest.get("publication_mode") == "curated"
                or digest["edition_date"] != edition):
            continue
        refs = {tuple(ref[field] for field in fields) for ref in digest["article_refs"]}
        if refs == selected and len(digest["article_refs"]) == len(news):
            matches.append(digest)
    # Multiple matching reviews are ambiguous rather than an implicit override.
    return matches[0] if len(matches) == 1 else None


def _select_curated_digest(news, edition, now, reviewed_digests):
    """Keep an explicitly published edition independent of an RSS list window.

    Editorial review records the original source facts, including articles a
    feed no longer exposes. Absence from a feed is not a contradiction. An
    observed change to a referenced article's identity does require re-review.
    """
    candidates = []
    for value in reviewed_digests:
        digest = _validated_digest(value)
        if (digest is not None and digest.get("publication_mode") == "curated"
                and digest["edition_date"] <= edition and digest["reviewed_at"] <= now
                and digest.get("publish_at", digest["reviewed_at"]) <= now):
            candidates.append(digest)
    if not candidates:
        return None, False
    # Keep a last published issue available through midnight or a missed update.
    # The caller can prefer today's verified headlines after the release time.
    # A prepared issue enters the selection only at its explicit release time.
    latest = max((item["edition_date"], item.get("publish_at", item["reviewed_at"])) for item in candidates)
    candidates = [item for item in candidates
                  if (item["edition_date"], item.get("publish_at", item["reviewed_at"])) == latest]
    if len(candidates) != 1:
        return None, True
    digest = candidates[0]
    by_url = {ref["url"]: ref for ref in digest["article_refs"]}
    for item in news:
        ref = by_url.get(_safe_url(item.get("url")))
        if ref is not None:
            if digest.get("source_window"):
                if (_official_ref(item, digest["source_window"]) != ref):
                    return None, True
                continue
            published = _publication_time(item.get("published_at"))
            if (item.get("source") != ref["source"] or item.get("title") != ref["title"]
                    or published is None or published.timestamp() != ref["published_at"]):
                return None, True
    return digest, False


def select_daily_news(snapshot, now=None, *, reviewed_supplements=(), max_items=3,
                      max_supplements=1, allowed_sources=None, reviewed_digests=()):
    """Select today's original publications in JST, plus explicit dated reviews.

    ``now`` accepts a Unix timestamp or datetime (naive datetimes mean UTC).
    Approvals contain an obtained article URL and a nonempty editorial reason;
    approvals cannot supply or override an article's title or publication date.
    An unmarked reviewed digest must cover exactly the live selection. An
    explicitly curated edition publishes its own reviewed two or three current
    articles, retaining source-fetch diagnostics separately from publication.
    """
    if isinstance(now, datetime):
        now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
        now = now.timestamp()
    now = time.time() if now is None else now
    current = _publication_time(now)
    if current is None:
        raise ValueError("now must be a valid publication timestamp")
    snapshot = deepcopy(snapshot)
    if allowed_sources is not None:
        allowed_sources = set(allowed_sources)
        snapshot["news"] = [item for item in snapshot.get("news", []) if item.get("source") in allowed_sources]
        for field in ("source_status", "source_fetched_at", "source_stale", "source_refreshing"):
            snapshot[field] = {label: value for label, value in snapshot.get(field, {}).items()
                               if label in allowed_sources}
        snapshot["fetched_at"] = min(snapshot["source_fetched_at"].values(), default=None)
        snapshot["stale"] = any(snapshot["source_stale"].values())
        snapshot["refreshing"] = any(snapshot["source_refreshing"].values())
    local = current.astimezone(JST)
    edition = local.date()
    counts = dict(received=0, valid_dated=0, today=0, older=0,
                  unknown_date=0, future_date=0, invalid_url=0)
    today, earlier = [], []
    for original in snapshot.get("news", []):
        counts["received"] += 1
        item = deepcopy(original)
        url = _safe_url(item.get("url"))
        if not url:
            counts["invalid_url"] += 1
            continue
        published = _publication_time(item.get("published_at"))
        if published is None:
            counts["unknown_date"] += 1
            continue
        if published > current:
            counts["future_date"] += 1
            continue
        counts["valid_dated"] += 1
        published_date = published.astimezone(JST).date()
        item.update(url=url, published_at=published.timestamp(), published_date=published_date.isoformat())
        if published_date == edition:
            counts["today"] += 1
            today.append(item)
        else:
            counts["older"] += 1
            if timedelta(0) < edition - published_date <= timedelta(days=7):
                earlier.append(item)

    seen_urls, seen_titles = set(), set()
    def unique(items, limit):
        selected = []
        for item in sorted(items, key=lambda item: item["published_at"], reverse=True):
            title_key = " ".join(unicodedata.normalize("NFKC", item["title"]).casefold().split())
            if not title_key or item["url"] in seen_urls or title_key in seen_titles:
                continue
            seen_urls.add(item["url"])
            seen_titles.add(title_key)
            if len(selected) < limit:
                selected.append(item)
        return selected

    news = unique(today, max(0, min(3, max_items)))
    approvals = {}
    for approval in reviewed_supplements:
        if not isinstance(approval, dict):
            continue
        url, reason = _safe_url(approval.get("url")), approval.get("reason")
        if url and isinstance(reason, str) and reason.strip():
            approvals[url] = reason.strip()[:1000]
    reviewed = [{**item, "is_supplement": True, "editorial_reason": approvals[item["url"]]}
                for item in earlier if item["url"] in approvals]
    supplements = unique(reviewed, max(0, min(1, max_supplements)))
    source_status = snapshot.get("source_status", {})
    if news or supplements:
        status = "ready"
    elif counts["received"] or any(value in ("ok", "empty") for value in source_status.values()):
        status = "empty_today"
    elif snapshot.get("refreshing"):
        status = "refreshing"
    else:
        status = "unavailable"
    result = {**deepcopy(snapshot), "news": news, "supplements": supplements,
              "policy_version": 4, "edition_date": edition.isoformat(),
              "digest": _select_reviewed_digest(news, edition.isoformat(), reviewed_digests),
              "selection_status": status, "selection_counts": counts}
    curated, revoked = _select_curated_digest(snapshot.get("news", []), edition.isoformat(), now, reviewed_digests)
    if revoked:
        result["publication_revoked"] = True
    eligible_curated = (curated is not None
                       and len(curated["article_refs"]) <= max(0, min(3, max_items))
                       and (allowed_sources is None or all(ref["source"] in allowed_sources
                                                           for ref in curated["article_refs"])))
    current_headlines_available = local.hour >= 8 and bool(news)
    use_current_headlines = (eligible_curated and current_headlines_available
                            and curated["edition_date"] < edition.isoformat())
    if eligible_curated and not use_current_headlines:
        # These articles were checked for publication, not obtained by this RSS
        # request. Retain source-level fetch diagnostics without fabricating a
        # combined retrieval timestamp or saving this as a fresh feed snapshot.
        result.update(delivery="published", fetched_at=None, stale=False,
                      edition_date=curated["edition_date"],
                      news=[{**deepcopy(ref), "published_date": ref.get("published_date") or datetime.fromtimestamp(ref["published_at"], JST).date().isoformat()}
                            for ref in curated["article_refs"]],
                      digest=curated, selection_status="ready")
        if curated["edition_date"] != edition.isoformat():
            # Today's contextual approvals are not part of an earlier issue.
            result["supplements"] = []
    if current_headlines_available and result["digest"] is None:
        # A failed daily writer must not freeze current, independently verified
        # RSS headlines behind an older summary. No summary or publication time
        # is invented; source dates and the actual feed retrieval time survive.
        result.update(delivery="headlines", fallback_reason="current_edition_unavailable")
        if use_current_headlines:
            result["previous_edition_date"] = curated["edition_date"]
    return result


class HeadlineTranslations:
    """Show current headlines immediately while missing translations finish."""
    def __init__(self, translate, clock=time.time):
        self.translate, self.clock = translate, clock
        self._condition = Condition()
        self._cache = {lang: {} for lang in ("en", "ko", "zh")}
        self._pending = set()

    def snapshot(self, items, lang):
        if lang not in self._cache:
            return [dict(item) for item in items], False
        with self._condition:
            cache, now = self._cache[lang], self.clock()
            fields = ("title", "editorial_reason")
            texts = list(dict.fromkeys(item[field] for item in items for field in fields
                                       if isinstance(item.get(field), str) and item[field].strip()))
            missing = [text for text in texts
                       if text not in cache or cache[text][1] <= now]
            if missing and lang not in self._pending:
                self._pending.add(lang)
                try:
                    Thread(target=self._translate, args=(missing, lang), daemon=True).start()
                except Exception:
                    self._pending.discard(lang)
            result = [{**item, **{field: cache.get(item[field], (item[field], 0))[0]
                                 for field in fields if isinstance(item.get(field), str)}}
                      for item in items]
            return result, bool(missing)

    def _translate(self, texts, lang):
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                pending = {pool.submit(self.translate, text, lang): text for text in texts}
                for future in as_completed(pending):
                    title = pending[future]
                    try:
                        result = str(future.result() or title)[:2000]
                    except Exception:
                        result = title
                    with self._condition:
                        cache = self._cache[lang]
                        cache[title] = (result, self.clock() + (3600 if result != title else 120))
                        while len(cache) > 64:
                            del cache[next(iter(cache))]
        finally:
            with self._condition:
                self._pending.discard(lang)
                self._condition.notify_all()
