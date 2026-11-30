"""External wake/check only. No secrets, AI calls, LINE endpoints or Git writes."""
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sys
import time
import unicodedata
from urllib.parse import urlsplit
from urllib.request import urlopen

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from news_copy_policy import COPY_LENGTH_POLICY, summary_bounds

BASE = 'https://investment-bot-ta24.onrender.com'
JST = timezone(timedelta(hours=9))
# Mirrored from the public format without importing server/SDK dependencies.
LEAD_OTHER_NEWS_STRUCTURE = 'lead-plus-other-news-v1'
PUBLICATION_STATES = frozenset(('starting', 'waiting', 'disabled', 'collecting', 'freezing',
    'source_empty', 'source_unavailable', 'waiting_for_writer', 'prepared', 'ready',
    'generating', 'generation_failed', 'daily_limit', 'storage_unavailable',
    'cache_unavailable', 'unavailable', 'invalid_edition', 'configuration_unavailable'))
OFFICIAL_SOURCE_HOSTS = {'総務省統計局': 'www.stat.go.jp', '財務省': 'www.mof.go.jp',
                         '日本銀行': 'www.boj.or.jp', '金融庁': 'www.fsa.go.jp',
                         '内閣府': 'www5.cao.go.jp', '厚生労働省': 'www.mhlw.go.jp'}


def valid_official_delivery(data, now):
    """Check the public frozen-source contract with stdlib only (CI has no SDKs)."""
    try:
        digest = data['digest']
        if digest.get('lang') != 'ja':
            return False
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        previous = day - timedelta(days=1)
        number = lambda v: type(v) in (int, float) and math.isfinite(v)
        window = digest['source_window']
        if not isinstance(window, dict) or type(window.get('version')) is not int:
            return False
        intraday = window['version'] == 2
        if intraday:
            cutoff = window.get('cutoff_at')
            if not number(cutoff) or cutoff <= 0:
                return False
            cutoff_day = datetime.fromtimestamp(cutoff, JST)
            expected = {'version': 2, 'kind': 'intraday', 'edition_date': day.date().isoformat(),
                        'window_start': day.replace(hour=7, minute=30).timestamp(),
                        'cutoff_at': cutoff}
            if cutoff_day.date() != day.date() or not 9 <= cutoff_day.hour < 23:
                return False
        else:
            expected = {'version': 1, 'edition_date': day.date().isoformat(),
                        'window_start': previous.replace(hour=8).timestamp(),
                        'carryover_start': previous.replace(hour=7, minute=30).timestamp(),
                        'cutoff_at': day.replace(hour=7, minute=30).timestamp()}
            if window['version'] == 3:
                snapshot = window.get('snapshot_at')
                if (not number(snapshot) or not expected['cutoff_at'] <= snapshot <= now.timestamp()
                        or datetime.fromtimestamp(snapshot, JST).date() != day.date()):
                    return False
                expected.update(version=3, kind='morning', snapshot_at=snapshot)
        if window != expected:
            return False
        reviewed, release = digest.get('reviewed_at'), digest.get('publish_at')
        if (not number(reviewed) or not number(release)
                or not expected.get('snapshot_at', expected['cutoff_at']) <= reviewed <= release <= now.timestamp()
                or release < day.replace(hour=8).timestamp()):
            return False
        refs, details = digest['article_refs'], digest['article_summaries']
        if not isinstance(refs, list) or len(refs) != len(data['news']) or not isinstance(details, list) or len(details) != len(refs):
            return False
        policy = digest.get('copy_length_policy')
        if 'copy_length_policy' in digest and policy != COPY_LENGTH_POLICY:
            return False
        structure = digest.get('reading_structure')
        if 'reading_structure' in digest and (structure != LEAD_OTHER_NEWS_STRUCTURE
                or policy != COPY_LENGTH_POLICY):
            return False
        for role, text in [('overview', digest)] + [('article', item) for item in details]:
            minimum, maximum = summary_bounds(role, policy)
            if (not isinstance(text, dict) or not isinstance(text.get('headline'), str)
                    or not 1 <= len(text['headline'].strip()) <= 80
                    or not isinstance(text.get('summary'), str) or not minimum <= len(text['summary'].strip()) <= maximum):
                return False
        fields = ('source', 'title', 'url', 'published_at', 'published_date',
                  'publication_precision', 'body_sha256', 'body_verified_at', 'selection_route',
                  'deferred_from', 'deferred_reason')
        identity = lambda ref: tuple(ref.get(key) for key in fields)
        if (len({ref['url'] for ref in refs}) != len(refs)
                or sorted(map(repr, map(identity, data['news']))) != sorted(map(repr, map(identity, refs)))
                or sorted(map(repr, map(identity, details))) != sorted(map(repr, map(identity, refs)))):
            return False
        if structure is not None and any(detail.get('url') != ref.get('url')
                                         for detail, ref in zip(details, refs)):
            return False
        for ref in refs:
            if not isinstance(ref.get('title'), str) or not 1 <= len(ref['title'].strip()) <= 1000:
                return False
            url = urlsplit(ref['url'])
            host = OFFICIAL_SOURCE_HOSTS.get(ref['source'])
            verified = ref['body_verified_at']
            if (not host or url.scheme != 'https' or url.hostname != host or url.username or url.password
                    or url.port not in (None, 443) or url.query
                    or not number(verified) or not 0 < verified <= expected.get('snapshot_at', expected['cutoff_at'])
                    or not re.fullmatch('[a-f0-9]{64}', ref['body_sha256'])):
                return False
            if ref['source'] == '日本銀行' and not re.fullmatch(
                    r'/mopo/mpmdeci/(?:state_\d{4}/k\d{6}[a-z]?\.html?|mpr_\d{4}/k\d{6}[a-z]?\.pdf)', url.path):
                return False
            pubday = datetime.strptime(ref['published_date'], '%Y-%m-%d').date()
            if pubday.isoformat() != ref['published_date'] or pubday > datetime.fromtimestamp(verified, JST).date():
                return False
            if ref['source'] == '金融庁':
                # Match the reviewed HTML-only adapter and browser contract.
                # RSS delivery time is not an original publication timestamp.
                fsa_path = re.fullmatch(
                    r'/news/r[1-9]\d?/(?:hoken|sonota|shouken|ginkou)/'
                    r'(?:(\d{8})/)?(\d{8})(?:_[a-z0-9]+|[a-z]+)?\.html', url.path)
                if (not fsa_path or fsa_path.group(2) != pubday.strftime('%Y%m%d')
                        or fsa_path.group(1) not in (None, pubday.strftime('%Y%m%d'))
                        or ref['publication_precision'] != 'day' or ref['published_at'] is not None
                        or not re.search(r'金融|保険|預貯金|口座|証券|銀行|信用|資産運用|NISA|サイバーセキュリティ', ref['title'])
                        or re.search(r'予定|募集|入札|採用|調達|公募|開催|会議|会合|連絡会|議事|'
                                     r'パブリックコメント|意見募集|訂正|正誤表|更新しました|差替|差し替|取消|取り消し',
                                     ref['title'])):
                    return False
            if ref['source'] == '内閣府':
                # Match the reviewed PDF adapter: dated path, month title, date-only.
                cao_path = re.fullmatch(r'/keizai3/getsurei/(\d{4})/(\d{2})(\d{2})getsurei/main\.pdf', url.path)
                if (not cao_path or ''.join(cao_path.groups()) != pubday.strftime('%Y%m%d')
                        or ref['publication_precision'] != 'day' or ref['published_at'] is not None
                        or not re.fullmatch(r'月例経済報告（(?:1[0-2]|[1-9])月）', ref['title'])):
                    return False
            if ref['source'] == '厚生労働省':
                # Match the reviewed monthly-labour release scope: dated page path,
                # NFKC title for the same month, and date-only precision.
                mhlw_path = re.fullmatch(
                    r'/toukei/itiran/roudou/monthly/r(\d{2})/(\d{2})(\d{2})r/(\d{2})(\d{2})r\.html', url.path)
                mhlw_title = re.fullmatch(r'毎月勤労統計調査ー(\d{4})\(令和(\d{1,2})\)年(1[0-2]|[1-9])月分結果確報',
                                          re.sub(r'\s+', '', unicodedata.normalize('NFKC', ref['title'])))
                if (not mhlw_path or mhlw_path.group(2, 3) != mhlw_path.group(4, 5) or not mhlw_title
                        or int(mhlw_title.group(1)) != 2000 + int(mhlw_path.group(2))
                        or int(mhlw_title.group(2)) != int(mhlw_title.group(1)) - 2018
                        or int(mhlw_path.group(1)) != int(mhlw_title.group(2))
                        or int(mhlw_title.group(3)) != int(mhlw_path.group(3))
                        or (pubday.year, pubday.month) < (int(mhlw_title.group(1)), int(mhlw_title.group(3)))
                        or ref['publication_precision'] != 'day' or ref['published_at'] is not None):
                    return False
            route, stamp = ref['selection_route'], ref['published_at']
            if intraday and (route != 'intraday' or pubday != day.date()
                    or verified < expected['window_start']
                    or 'deferred_from' in ref or 'deferred_reason' in ref):
                return False
            deferred = route == 'deferred'
            if deferred and (ref.get('deferred_from') != previous.date().isoformat()
                    or ref.get('deferred_reason') not in ('late_verification', 'review_failed', 'omitted')
                    or (ref.get('deferred_reason') == 'late_verification' and verified <= expected['carryover_start'])):
                return False
            if not deferred and ('deferred_from' in ref or 'deferred_reason' in ref):
                return False
            if ref['publication_precision'] == 'day':
                allowed_days = ((day.date(),) if intraday else
                    ((previous - timedelta(days=1)).date(), previous.date()) if deferred else
                    (previous.date(), day.date()))
                if (stamp is not None or pubday not in allowed_days
                        or not intraday and not deferred and route != 'date_only'):
                    return False
            elif ref['publication_precision'] == 'second':
                if (not number(stamp) or stamp > verified
                        or datetime.fromtimestamp(stamp, JST).date() != pubday):
                    return False
                if intraday:
                    valid = expected['window_start'] <= stamp <= expected['cutoff_at']
                elif deferred:
                    valid = expected['window_start'] - 86400 <= stamp <= expected['carryover_start']
                elif route == 'main':
                    valid = expected['window_start'] <= stamp <= expected['cutoff_at']
                elif route == 'carryover':
                    valid = expected['carryover_start'] < stamp < expected['window_start']
                else:
                    valid = False
                if not valid:
                    return False
            else:
                return False
        return True
    except (KeyError, TypeError, ValueError, OverflowError, OSError, AttributeError):
        return False


def check_window_seconds(now):
    """Cover early preparation through 08:20, with a bounded late retry window."""
    release_grace = now.replace(hour=8, minute=20, second=0, microsecond=0)
    maximum = 240 * 60 if 4 <= now.hour < 7 else 100 * 60
    return min(maximum, max(65 * 60, (release_grace - now).total_seconds()))


def publication_observation(state, data, now):
    """Log only dated delivery metadata, including an actual pre-release leak."""
    def safe_day(value):
        if not isinstance(value, str) or len(value) != 10:
            return None
        try:
            parsed = date.fromisoformat(value)
            return value if parsed.isoformat() == value else None
        except ValueError:
            return None

    state = state if isinstance(state, dict) else {}
    data = data if isinstance(data, dict) else {}
    digest = data.get('digest')
    digest = digest if isinstance(digest, dict) else {}
    status = state.get('status')
    delivery = data.get('delivery')
    public_day = safe_day(data.get('edition_date'))
    digest_day = safe_day(digest.get('edition_date'))
    articles = data.get('news')
    summary = digest.get('summary')
    visible = (delivery == 'published' and digest.get('publication_mode') == 'curated'
               and isinstance(articles, list) and bool(articles)
               and isinstance(summary, str) and bool(summary.strip()))
    before_release = now < now.replace(hour=8, minute=0, second=0, microsecond=0)
    return {'event': 'publication_observation', 'edition_date': now.date().isoformat(),
            'checked_at': now.isoformat(timespec='seconds'),
            'edition_kind': edition_kind(digest),
            'status': status if isinstance(status, str) and status in PUBLICATION_STATES else 'unknown',
            'public_edition_date': public_day,
            'public_delivery': delivery if delivery in ('published', 'headlines') else 'unknown',
            'digest_edition_date': digest_day,
            'public_curated_summary': visible,
            'before_scheduled_release': before_release,
            'current_edition_visible_before_release': (before_release and visible
                and now.date().isoformat() in (public_day, digest_day))}


def edition_kind(digest):
    """Identify daytime publication without attesting a reserved morning run."""
    window = digest.get('source_window') if isinstance(digest, dict) else None
    if not isinstance(window, dict) or type(window.get('version')) is not int:
        return 'unknown'
    if window['version'] == 2 and window.get('kind') == 'intraday':
        return 'intraday'
    if window['version'] == 1 or (window['version'] == 3 and window.get('kind') == 'morning'):
        return 'morning'
    return 'unknown'


def current_delivery(data, now):
    """A dated headline fallback is usable, but never a successful AI edition."""
    today = now.date().isoformat()
    if (now.hour < 8 or not isinstance(data, dict) or data.get('policy_version') != 4
            or 'error' in data
            or data.get('edition_date') != today or data.get('selection_status') != 'ready'
            or data.get('lang') != 'ja'):
        return None
    articles = data.get('news')
    if not isinstance(articles, list) or not 1 <= len(articles) <= 3:
        return None
    digest = data.get('digest')
    if isinstance(digest, dict) and 'source_window' in digest:
        if (data.get('delivery') == 'published' and digest.get('publication_mode') == 'curated'
                and digest.get('edition_date') == today and valid_official_delivery(data, now)):
            return 'published'
        return None
    for article in articles:
        if not isinstance(article, dict):
            return None
        stamp = article.get('published_at')
        if (type(stamp) not in (float, int) or not math.isfinite(stamp)
                or stamp > now.timestamp() or article.get('published_date') != today):
            return None
        try:
            if datetime.fromtimestamp(stamp, JST).date().isoformat() != today:
                return None
            url = urlsplit(article.get('url', ''))
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
                return None
        except (TypeError, ValueError, OverflowError, OSError):
            return None
    if (data.get('delivery') == 'published' and isinstance(digest, dict)
            and digest.get('publication_mode') == 'curated' and digest.get('edition_date') == today):
        return 'published'
    fetched = data.get('fetched_at')
    if (data.get('delivery') == 'headlines' and data.get('digest') is None
            and data.get('fallback_reason') == 'current_edition_unavailable'
            and type(fetched) in (int, float) and math.isfinite(fetched)
            and 0 <= now.timestamp() - fetched < 900 and not data.get('stale')):
        return 'headlines'
    return None


def healthy_quiet_response(data, now):
    """A quiet source window cannot hide a broken public response."""
    if (not isinstance(data, dict) or 'error' in data or data.get('policy_version') != 4
            or data.get('lang') != 'ja' or not isinstance(data.get('news'), list)):
        return False
    try:
        day = datetime.strptime(data['edition_date'], '%Y-%m-%d').replace(tzinfo=JST)
        if day.date().isoformat() != data['edition_date'] or day.date() > now.date():
            return False
        if data.get('delivery') == 'published':
            asof = now if day.date() == now.date() else day.replace(hour=23, minute=59, second=59)
            return current_delivery(data, asof) == 'published'
        return (data['edition_date'] == now.date().isoformat() and not data['news']
                and data.get('digest') is None
                and data.get('selection_status') in ('empty_today', 'unavailable'))
    except (KeyError, ValueError, TypeError):
        return False


def main():
    started = time.monotonic()
    initial = datetime.now(JST)
    expected = initial.date().isoformat()
    window = check_window_seconds(initial)
    headlines_seen = False
    pre_release_observed = False
    while time.monotonic() - started < window:
        now = datetime.now(JST)
        if now.date().isoformat() != expected:
            raise SystemExit('Japan date changed before publication')
        try:
            # Inbound traffic wakes a sleeping instance; the server handles the
            # actual job with persistent per-day attempt limits.
            with urlopen(BASE + '/api/news-publication', timeout=60) as response:
                state = json.load(response)
            # Warm the public feed even when AI is disabled or has used its
            # daily attempts. Keep waking until 08:00; exiting at 07:30 would
            # otherwise leave a sleeping site with only yesterday's edition.
            with urlopen(BASE + '/api/morning-news?lang=ja', timeout=45) as response:
                published = json.load(response)
            # A slow wake/request can cross 08:00 or midnight. Attest what was
            # actually observed after the responses, not the request start.
            now = datetime.now(JST)
            if now.date().isoformat() != expected:
                raise SystemExit('Japan date changed before publication')
            observation = publication_observation(state, published, now)
            print(json.dumps(observation,
                ensure_ascii=False), flush=True)
            if observation['current_edition_visible_before_release']:
                raise SystemExit('Current curated edition was publicly visible before 08:00 JST')
            if observation['before_scheduled_release'] and healthy_quiet_response(published, now):
                pre_release_observed = True
            delivery = current_delivery(published, now)
            if delivery == 'published':
                kind = edition_kind(published.get('digest'))
                if kind == 'intraday':
                    print(json.dumps({'event': 'intraday_edition_first_observed',
                        'edition_date': expected, 'edition_kind': kind,
                        'observed_at': now.isoformat(timespec='seconds'),
                        'timing_note': 'Observed intraday availability; not evidence of the reserved morning run.'},
                        ensure_ascii=False), flush=True)
                    print('Current reviewed intraday edition is publicly available.', flush=True)
                    return 0
                release = now.replace(hour=8, minute=0, second=0, microsecond=0)
                print(json.dumps({'event': 'current_edition_first_observed',
                    'edition_date': expected, 'edition_kind': kind,
                    'observed_at': now.isoformat(timespec='seconds'),
                    'seconds_since_scheduled_release': round((now - release).total_seconds(), 3),
                    'pre_release_observed': pre_release_observed,
                    'timing_note': 'First observed availability; not proof of exact 08:00 release.'},
                    ensure_ascii=False), flush=True)
                print('Current Japan edition is publicly available.', flush=True)
                return 0
            if (now.hour >= 8 and isinstance(state, dict) and state.get('status') == 'source_empty'
                    and state.get('edition_date') == expected and state.get('source_mode') == 'official'
                    and state.get('sources') == list(OFFICIAL_SOURCE_HOSTS)
                    and state.get('cutoff_at') == now.replace(hour=7, minute=30, second=0, microsecond=0).timestamp()
                    and state.get('last_error') is None and healthy_quiet_response(published, now)):
                print('No eligible new announcements in the checked sources; previous edition retains its actual date. No AI edition was generated.', flush=True)
                return 0
            if delivery == 'headlines':
                if not headlines_seen:
                    print('::warning::AI summary is unavailable; verified current-day headlines are publicly available. Waiting for the reviewed summary.', flush=True)
                    headlines_seen = True
        except (OSError, ValueError) as error:
            print('Website not ready yet: ' + type(error).__name__, flush=True)
        # Requests before the preparation window keep the web worker awake.
        time.sleep(60)
    if headlines_seen:
        raise SystemExit('Current AI summary was not published within the check window; only headlines were confirmed')
    raise SystemExit('Current daily edition was not confirmed within the check window')


if __name__ == '__main__':
    raise SystemExit(main())
