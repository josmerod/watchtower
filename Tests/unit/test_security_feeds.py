"""Unit tests for the Security intelligence ETL + tab (T-050)."""

import json
import logging
from pathlib import Path

import feedparser
import pytest
import tenacity

from src.alerts import rules_store
from src.etl.security import security_feeds_etl as etl
from src.utils import retry
from src.web.dashboard.components import security_tab
from Tests.etl import etl_log_types_support as s


class _FakeResponse:
    def __init__(self, payload, content=None):
        self._payload = payload
        self.content = content or b""
        self.status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


_KEV = {
    "cveID": "CVE-2026-1234",
    "product": "SuperSoftware",
    "vendor": "Acme",
    "dateAdded": "2026-08-26",
    "description": "RCE in component",
    "knownRansomwareCampaignUse": "Known",
    "dueDate": "2026-09-15",
    "requiredAction": "Apply updates",
}


def test_kev_normalization(monkeypatch):
    monkeypatch.setattr(etl.requests, "get", lambda *a, **kw: _FakeResponse({"vulnerabilities": [_KEV]}))
    records = etl.fetch_kev()
    r = records[0]
    assert r["source"] == "cisa_kev" and r["severity"] == "known-exploited"
    assert r["link"] == "https://nvd.nist.gov/vuln/detail/CVE-2026-1234"
    assert "ransomware use: Known" in r["summary"] and "Acme" in r["summary"]


def test_kev_sorted_newest_first_and_capped(monkeypatch):
    vulns = [{**_KEV, "cveID": f"CVE-2026-{i:04d}", "dateAdded": f"2026-08-{i % 28 + 1:02d}"} for i in range(80)]
    monkeypatch.setattr(etl.requests, "get", lambda *a, **kw: _FakeResponse({"vulnerabilities": vulns}))
    records = etl.fetch_kev()
    assert len(records) == etl.KEV_ITEMS_KEPT
    dates = [r["published"] for r in records]
    assert dates == sorted(dates, reverse=True)


RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>News A</title><link>https://x/a</link><pubDate>Tue, 26 Aug 2026 10:00:00 +0000</pubDate><description>&lt;p&gt;desc&lt;/p&gt;</description></item>
</channel></rss>"""


def test_rss_feed_normalization(monkeypatch):
    feed = {"url": "https://x/feed", "source": "thehackernews", "platform": "thehackernews"}
    monkeypatch.setattr(etl.requests, "get", lambda *a, **kw: _FakeResponse(None, content=RSS.encode()))
    entries = etl._fetch_rss_feed(feed)
    e = entries[0]
    assert e["title"] == "News A" and e["summary"] == "desc" and e["severity"] == "news"
    assert e["published"].startswith("2026-08-26T10:00:00")


# --- T-362 / T-363: only a run that can read nothing at all fails ---------------------------------
# The feed aggregates four listings (CISA KEV + three RSS feeds): one that fails is logged and skipped so
# the others are still saved. Nothing here reaches a network: ``requests.get`` is faked by URL, the project
# root is ``tmp_path``, and the alert store is stubbed because ``rules_store`` resolves
# ``data/alerts/rules.json`` through its own import of ``get_project_root``.

PREVIOUS = b'{"items": [{"title": "yesterday"}]}\n'  # the file of the last good run, byte for byte
EMPTY_RSS = '<?xml version="1.0"?><rss version="2.0"><channel><title>Quiet</title><link>https://x/</link><description>Nothing yet</description></channel></rss>'
KEV = "CISA KEV"
ROUTES = {KEV: etl.CISA_KEV_URL, **{feed["source"]: feed["url"] for feed in etl.RSS_FEEDS}}  # listing -> the URL it requests
SAVED_ORDER = ["cisa_kev", "thehackernews", "securityweek", "krebs"]  # KEV first, then RSS_FEEDS order
ATTEMPTS_WHEN_ALL_FAIL = {KEV: 4, "thehackernews": 1, "securityweek": 1, "krebs": 1}  # 1 + the 3 retries of @with_retry on fetch_kev; no retry policy on the RSS feeds


def _refusing(monkeypatch):
    """Make ``requests.get`` raise on every call; return the list of the attempts."""
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        raise etl.requests.ConnectionError("connection refused")

    monkeypatch.setattr(etl.requests, "get", get)
    return attempts


def _get_answering(monkeypatch, refusing=frozenset(), empty=frozenset()):
    """Make ``requests.get`` answer each listing by URL; return the attempts per listing.

    A listing in ``refusing`` raises ``ConnectionError``, one in ``empty`` answers well-formed with no
    items, and any other with its items.
    """
    attempts: dict[str, int] = {}

    def get(url, **kwargs):
        listing = next(name for name, route in ROUTES.items() if route == url)
        attempts[listing] = attempts.get(listing, 0) + 1
        if listing in refusing:
            raise etl.requests.ConnectionError(f"connection refused: {url}")
        if listing == KEV:
            return _FakeResponse({"vulnerabilities": [] if listing in empty else [_KEV]})
        return _FakeResponse(None, content=(EMPTY_RSS if listing in empty else RSS).encode())

    monkeypatch.setattr(etl.requests, "get", get)
    return attempts


def _run_hermetic(monkeypatch, tmp_path):
    """Keep a ``main()`` run inside ``tmp_path``: the data root, no retry waits, and no real alert store."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl.fetch_kev.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here
    monkeypatch.setattr(etl, "sync_stack_cve_rules", lambda matches: {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0})


def _with_previous_file(root):
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / "data" / "security" / "security_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _saved(root):
    return json.loads((root / "data" / "security" / "security_latest.json").read_text(encoding="utf-8"))


def test_a_failed_kev_request_is_tried_four_times_and_raises(monkeypatch, caplog):
    """The request's own exception ends the listing: the error ``@with_retry`` retries is the one it lets through."""
    monkeypatch.setattr(etl.fetch_kev.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here
    caplog.set_level(logging.INFO, logger="SecurityFeedsETL")
    attempts = _refusing(monkeypatch)

    with pytest.raises(etl.requests.ConnectionError):
        etl.fetch_kev()

    assert len(attempts) == 4  # 1 + the 3 retries of @with_retry
    assert "Could not fetch CISA KEV: ConnectionError" in caplog.text  # the class of the error, never its message (T-410)


def test_a_failed_rss_request_is_raised_after_logging(monkeypatch, caplog):
    """No retry policy on the RSS feeds: one attempt, one line that names the class of the error, and the error is the caller's."""
    caplog.set_level(logging.INFO, logger="SecurityFeedsETL")
    attempts = _refusing(monkeypatch)

    with pytest.raises(etl.requests.ConnectionError):
        etl._fetch_rss_feed({"url": "https://x/feed", "source": "krebs", "platform": "krebsonsecurity"})

    assert len(attempts) == 1
    assert "Could not fetch krebs: ConnectionError" in caplog.text  # the class of the error, never its message (T-410)


@pytest.mark.parametrize(
    ("refused", "kept", "expected_attempts", "line"),
    [
        ({"CISA KEV"}, SAVED_ORDER[1:], ATTEMPTS_WHEN_ALL_FAIL, "Could not fetch CISA KEV: ConnectionError"),
        ({"krebs"}, SAVED_ORDER[:-1], {listing: 1 for listing in ROUTES}, "Could not fetch krebs: ConnectionError"),
    ],
    ids=["CISA KEV", "one RSS feed"],
)
def test_one_failed_listing_is_skipped_and_the_others_are_saved(monkeypatch, tmp_path, caplog, refused, kept, expected_attempts, line):
    """One failed listing is logged and skipped: the run saves the rest and ends with exit 0."""
    _run_hermetic(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="SecurityFeedsETL")
    attempts = _get_answering(monkeypatch, refusing=refused)

    etl.main()  # no error: the other listings are saved

    assert [item["source"] for item in _saved(tmp_path)["items"]] == kept
    assert attempts == expected_attempts
    assert line in caplog.text  # the class of the error, never its message (T-410)


def test_when_every_listing_fails_the_run_fails_and_keeps_the_previous_file(monkeypatch, tmp_path):
    _run_hermetic(monkeypatch, tmp_path)
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    attempts = _get_answering(monkeypatch, refusing=set(ROUTES))

    with pytest.raises(RuntimeError, match="Security feeds ETL read nothing"):
        etl.main()

    assert attempts == ATTEMPTS_WHEN_ALL_FAIL
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before  # no dated copy of a failure, no empty file


def test_when_every_listing_answers_no_items_the_run_fails_and_keeps_the_previous_file(monkeypatch, tmp_path):
    _run_hermetic(monkeypatch, tmp_path)
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    attempts = _get_answering(monkeypatch, empty=set(ROUTES))

    with pytest.raises(RuntimeError, match="Security feeds ETL read nothing"):
        etl.main()

    assert attempts == {listing: 1 for listing in ROUTES}  # a well-formed answer is not retried
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before


def test_listings_with_items_are_saved_as_before(monkeypatch, tmp_path):
    _run_hermetic(monkeypatch, tmp_path)
    attempts = _get_answering(monkeypatch)

    etl.main()

    saved = _saved(tmp_path)
    assert [item["source"] for item in saved["items"]] == SAVED_ORDER
    assert saved["items"][0]["cve"] == "CVE-2026-1234" and saved["items"][0]["severity"] == "known-exploited"
    assert saved["items"][1]["title"] == "News A" and saved["items"][1]["summary"] == "desc"
    assert set(saved) == {"generated_at", "items", "stack_matches"} and saved["stack_matches"] == []
    assert attempts == {listing: 1 for listing in ROUTES}
    folder = tmp_path / "data" / "security"
    (dated,) = [path for path in folder.glob("security_2*.json")]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the timestamped copy of the same run


def _spy_on_the_alert_store(monkeypatch) -> list[list]:
    """Record what the run hands to the alert store; nothing real is read or written there."""
    handed: list[list] = []
    monkeypatch.setattr(etl, "sync_stack_cve_rules", lambda matches: handed.append(matches) or {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0})
    return handed


def test_a_failed_kev_read_leaves_the_stack_cve_alert_rules_as_they_are(monkeypatch, tmp_path, caplog):
    """KEV could not be read: its matches are unknown, not none. The other listings are saved and no rule is touched.

    Until now the run went on with no KEV entry, matched nothing and handed "no match" to the store, which retires every
    ``stack_cve_`` rule: one refused request of CISA, and the alerts were gone until the next good run.
    """
    _run_hermetic(monkeypatch, tmp_path)
    handed = _spy_on_the_alert_store(monkeypatch)
    caplog.set_level(logging.INFO, logger="SecurityFeedsETL")
    _get_answering(monkeypatch, refusing={KEV})

    etl.main()  # the run ends well: three listings were read

    assert handed == []  # nothing reached the store: no rule created, none retired
    assert [item["source"] for item in _saved(tmp_path)["items"]] == SAVED_ORDER[1:] and _saved(tmp_path)["stack_matches"] == []
    assert "the stack-CVE alert rules are left as they are" in caplog.text


def test_an_empty_kev_answer_is_a_real_answer_and_the_rules_follow_it(monkeypatch, tmp_path):
    """A KEV listing that answers with no entry is read, not failed: its matches are none, and the store hears so."""
    _run_hermetic(monkeypatch, tmp_path)
    handed = _spy_on_the_alert_store(monkeypatch)
    _get_answering(monkeypatch, empty={KEV})

    etl.main()

    assert len(handed) == 1 and handed[0] == []


# --- T-386 (3): the alert rules are half of what the run owes --------------------------------------------
# The store is the real one, under the tmp root: ``rules_store`` resolves ``data/alerts/rules.json`` through its own
# import of ``get_project_root``, which the stand-in of ``_run_hermetic`` for the sync leaves alone.

CORRUPT_STORE = "{not json"
UNREADABLE = "The alert-rule store does not hold a list of rules (JSONDecodeError)"


def _with_a_corrupt_store(monkeypatch, tmp_path) -> Path:
    """Put a store that is not a list of rules under the tmp root, and let the run reach it with the real sync; return the file."""
    monkeypatch.setattr(rules_store, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "sync_stack_cve_rules", rules_store.sync_stack_cve_rules)
    store = tmp_path / "data" / "alerts" / "rules.json"
    store.parent.mkdir(parents=True)
    store.write_text(CORRUPT_STORE, encoding="utf-8")
    return store


def test_a_corrupt_alert_store_fails_the_run_and_is_left_as_it_is(monkeypatch, tmp_path, caplog):
    """The store is not a list of rules: the run ends with that error before anything is saved, and the file stays as it was.

    It used to log the failure, save the feeds of the run and end with exit 0.
    """
    _run_hermetic(monkeypatch, tmp_path)
    store = _with_a_corrupt_store(monkeypatch, tmp_path)
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO, logger="SecurityFeedsETL")
    _get_answering(monkeypatch)

    with pytest.raises(rules_store.RulesStoreCorrupt) as failed:
        etl.main()

    assert str(failed.value) == UNREADABLE
    assert store.read_text(encoding="utf-8") == CORRUPT_STORE
    assert previous.read_bytes() == PREVIOUS and _files(tmp_path) == before  # nothing saved over the previous feeds, no dated copy, no temporary file
    assert f"Security feeds ETL: the stack-CVE alert rules were not synced (RulesStoreCorrupt)" in caplog.text
    assert str(tmp_path) not in caplog.text and CORRUPT_STORE not in caplog.text  # the type alone: no path, no text of the store


# --- T-410 (points 3 and 5): what the lines say of a request that failed ------------------------------------
# The message of a request error repeats the whole address that was asked for, and an address can carry a key in its
# query. The lines say of the error what ``error_text`` says: its class and its status, never its message; a local
# error keeps its class and its message. The address here is made up (https://example.invalid/...) and so is its key.
KEYED = "https://example.invalid/listing?key=NOT-A-REAL-KEY"


@pytest.mark.parametrize(
    ("make_error", "said"),
    [(lambda: s.http_error(KEYED, status=503), "HTTPError 503"), (lambda: s.http_error(KEYED, kind=etl.requests.ConnectionError), "ConnectionError")],
    ids=["a 503", "no answer"],
)
def test_the_lines_of_a_failed_listing_name_the_class_of_the_error_and_its_status_never_its_address(monkeypatch, caplog, make_error, said):
    """KEV is asked four times (the shared policy) and an RSS feed once: every attempt leaves its line, and none names the address. The error is the caller's, as before."""
    monkeypatch.setattr(etl.fetch_kev.retry, "wait", tenacity.wait_none())
    monkeypatch.setattr(etl, "CISA_KEV_URL", KEYED)
    caplog.set_level(logging.WARNING, logger="SecurityFeedsETL")
    caplog.set_level(logging.WARNING, logger=retry.logger.name)

    def get(url, **kwargs):
        raise make_error()

    monkeypatch.setattr(etl.requests, "get", get)
    with pytest.raises(type(make_error())):
        etl.fetch_kev()
    with pytest.raises(type(make_error())):
        etl._fetch_rss_feed({"url": KEYED, "source": "krebs", "platform": "krebsonsecurity"})

    assert s.loud(caplog, "SecurityFeedsETL") == [s.Said("ERROR", f"Could not fetch CISA KEV: {said}", False)] * 4 + [s.Said("ERROR", f"Could not fetch krebs: {said}", False)]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text


def test_the_line_that_closes_a_run_that_read_nothing_keeps_the_class_and_the_message_of_its_error(monkeypatch, tmp_path, caplog):
    """The real flow to the line of ``main``: every listing fails, and the run ends with the error that says it read nothing. The previous file stays."""
    _run_hermetic(monkeypatch, tmp_path)
    previous = _with_previous_file(tmp_path)
    caplog.set_level(logging.WARNING, logger="SecurityFeedsETL")
    _get_answering(monkeypatch, refusing=set(ROUTES))

    with pytest.raises(RuntimeError, match="Security feeds ETL read nothing"):
        etl.main()

    said = "Security feeds ETL failed: RuntimeError: Security feeds ETL read nothing: every source failed or answered with no items (see the errors above); nothing was saved and the previous file is kept"
    assert s.loud(caplog, "SecurityFeedsETL")[-1] == s.Said("ERROR", said, False)
    assert not any(line.traceback for line in s.loud(caplog, "SecurityFeedsETL"))
    assert previous.read_bytes() == PREVIOUS


def test_the_line_that_closes_a_run_names_the_class_and_the_status_of_a_request_error_never_its_address(monkeypatch, caplog):
    """No request error reaches the line of ``main`` today (a failed listing is skipped, and a run that read nothing ends with its own error); the merged feed is replaced by one that raises, to pin what the line says."""

    def refusing():
        raise s.http_error(KEYED, status=503)

    monkeypatch.setattr(etl, "fetch_security_feed", refusing)
    caplog.set_level(logging.WARNING, logger="SecurityFeedsETL")

    with pytest.raises(etl.requests.HTTPError):
        etl.main()

    assert s.loud(caplog, "SecurityFeedsETL") == [s.Said("ERROR", "Security feeds ETL failed: HTTPError 503", False)]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text


# --- T-465: the warning of a feed that did not parse says the error of the parser the way T-410 says one -------------------
# The warning interpolated the exception of the feed parser as text. Its message can carry the address of the feed, and with it what the address
# carries. The line says now what ``error_text`` keeps of the error: its class, and its message only when it quotes no address. The feed keeps
# being named, as before, by its source, and the entries are returned as they were. The address here is made up (https://example.invalid/...).
KREBS = {"url": "https://x/feed", "source": "krebs", "platform": "krebsonsecurity"}
MADE_UP = "https://example.invalid/feeds/security/krebs/feed"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = RSS.partition("<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_with(monkeypatch, lost):
    """The parser reads the document for real and hands it back as one it stopped on, with ``lost`` as its error, as feedparser does when its
    strict parser gives up."""
    real_parse = feedparser.parse

    def parse(document: bytes) -> feedparser.FeedParserDict:
        parsed = real_parse(document)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def _answering(monkeypatch, document: str):
    """The one feed asked for answers with ``document``."""
    monkeypatch.setattr(etl.requests, "get", lambda *a, **kw: _FakeResponse(None, content=document.encode()))


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_and_the_class_of_an_error_whose_message_quotes_its_address(monkeypatch, caplog):
    """T-465: the line interpolated the exception of the parser as text. It names the feed, as before, by its source, and says the error the way
    T-410 says one: its class, and its message only when it quotes no address. The entries are returned, as before."""
    _answering(monkeypatch, RSS)
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))
    caplog.set_level(logging.WARNING, logger="SecurityFeedsETL")

    entries = etl._fetch_rss_feed(KREBS)

    assert [entry["title"] for entry in entries] == ["News A"]  # the entry is returned, as before
    assert s.loud(caplog, "SecurityFeedsETL") == [s.Said("WARNING", "Feed parse warning (krebs): ValueError", False)]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message


def test_the_line_of_a_feed_that_is_not_well_formed_names_the_feed_and_keeps_what_the_parser_said_of_it(monkeypatch, caplog):
    """The error of the parser itself quotes no address: its class and where it stopped are said, and the feed is named, as before, by its source."""
    _answering(monkeypatch, TRUNCATED)
    caplog.set_level(logging.WARNING, logger="SecurityFeedsETL")

    assert etl._fetch_rss_feed(KREBS) == []  # no entry in it, as before

    (said, *others) = s.loud(caplog, "SecurityFeedsETL")
    assert not others and said.level == "WARNING" and said.message.startswith("Feed parse warning (krebs): SAXParseException: ")
    assert "example.invalid" not in caplog.text


def test_tab_renders_sections_with_data(tmp_path, monkeypatch):
    data_dir = tmp_path / "data" / "security"
    data_dir.mkdir(parents=True)
    payload = [
        {"source": "cisa_kev", "title": "🔴 CVE-1 — X", "link": "https://nvd/1", "published": "2026-08-26", "summary": "RCE — vendor: v · ransomware use: Known"},
        {"source": "krebs", "title": "News", "link": "https://k/1", "published": "2026-08-26T00:00:00Z", "summary": "s"},
    ]
    (data_dir / "security_latest.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(security_tab, "get_project_root", lambda: str(tmp_path))
    layout = str(security_tab.render_security_tab())
    assert "Vulnerabilidades explotadas" in layout and "Noticias de seguridad" in layout
    assert "CVE-1" in layout and "News" in layout


def test_tab_registered_in_app():
    from src.web.dashboard.app import _TAB_RENDERERS

    assert _TAB_RENDERERS.get("tab-security") is security_tab.render_security_tab
