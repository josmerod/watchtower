"""RSS feeds ETL: a feed whose request failed is an error, and a run whose every feed failed fails.

feedparser raises nothing when its request fails: an HTTP error comes back as the ``status`` of the feed, and a connection that never opened as ``bozo`` with its exception and no status. Both used to look like a feed without entries (one that answers 404 or 429 with an empty body is not even ``bozo``, so it got no warning), so a dead feed was counted as empty (T-214) and only the third cycle in a row failed. A failed request is an ERROR per feed now: the feed is skipped while the others answer, and when every feed failed the error reaches the base class, which tries ``extract`` four times, records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. A feed that answers with no entry is an empty run as before: that is the rule of T-214 and it is right.

No test touches the network: ``feedparser.parse`` is faked with answers the real library builds over bytes, their ``status`` and ``bozo_exception`` set by hand as feedparser sets them. A redirect that feedparser followed is answered with the status of its first hop, as the real library reports it (301 or 302, whatever the target answered), so a 3xx is a failed request only when no feed came back behind it. None reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py`` gives every ETL test.
"""

import json
import logging
import urllib.error
from collections.abc import Callable

import feedparser
import pytest
from feedparser.util import FeedParserDict

from src.etl.base import ETLError
from src.etl.rss_feeds import rss_feed_etl
from src.etl.rss_feeds.rss_feed_etl import RSSFeedETL

FEEDS = [{"url": "https://alpha.example.com/feed", "name": "Alpha"}, {"url": "https://beta.example.com/feed", "name": "Beta"}]  # two feeds, so one can fail while the other answers
LATEST = "latest.json"
PREVIOUS = b'[{"title": "the entry of yesterday"}]'


def _url(name: str) -> str:
    return f"https://{name.lower()}.example.com/feed"


def _feed(*entries: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``entries``; no entry gives a feed without them."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A blog</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(entries)}</channel></rss>"
    ).encode()


ONE_ENTRY = "<item><title>One entry</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate><description><p>A summary</p></description></item>"
PARSED_BY = feedparser.parse  # the real one, kept before a test replaces it


def _answered(body: bytes, status: int = 200) -> FeedParserDict:
    """A request that was answered with ``body``: a 2xx, or a redirect feedparser followed (it keeps the first hop's status and returns the target's body)."""
    parsed = PARSED_BY(body)
    parsed["status"] = status
    return parsed


def _no_body(status: int) -> FeedParserDict:
    """An answer that carried its status and an empty body: ``status`` is set and ``bozo`` is not, so nothing said it had failed.

    What an HTTP error with an empty body looks like, and what a redirect to one looks like too (the status is the first hop's).
    """
    parsed = PARSED_BY(b"")
    parsed["status"] = status
    return parsed


def _not_connected() -> FeedParserDict:
    """A connection that could not be made: ``bozo`` with the ``URLError`` and no status at all."""
    parsed = PARSED_BY(b"")
    parsed["bozo"] = True
    parsed["bozo_exception"] = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
    return parsed


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, FeedParserDict | Exception]) -> list[str]:
    """Make ``feedparser.parse`` answer each feed URL as ``answers`` says (an exception is raised); returns the URLs asked."""
    asked: list[str] = []

    def fake_parse(url: str) -> FeedParserDict:
        asked.append(url)
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(feedparser, "parse", fake_parse)
    return asked


def _etl() -> RSSFeedETL:
    """An instance on the isolated root over two feeds, with no pause between the retries of the class."""
    etl = RSSFeedETL(feeds=FEEDS)
    etl.retry_delay = 0  # the class waits 5, 10 and 20 s between its attempts in production; nothing here
    return etl


def _summary(etl: RSSFeedETL) -> dict:
    """The summary of the last run, where the base class writes it."""
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def _every_feed(failed: Callable[[], FeedParserDict]) -> dict[str, FeedParserDict]:
    return {_url(feed["name"]): failed() for feed in FEEDS}


@pytest.mark.parametrize(
    ("failed", "reason"),
    [
        (lambda: _no_body(403), "HTTP 403"),
        (lambda: _no_body(429), "HTTP 429"),
        (lambda: _no_body(301), "HTTP 301 and no feed came back"),
        (_not_connected, "URLError"),
    ],
    ids=["HTTP 403", "HTTP 429", "redirect to no feed", "connection refused"],
)
def test_a_run_whose_every_feed_failed_fails_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failed, reason: str):
    """Every feed failed its request: the run fails in this cycle, and each failed feed says why in the log."""
    etl = _etl()
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    asked = _serve(monkeypatch, _every_feed(failed))

    with pytest.raises(ETLError, match="none of the 2 feeds asked could be read"):
        etl.run()

    assert len(asked) == 8  # 2 feeds × 4 attempts of extract (1 + max_retries of the class); the module retries nothing of its own
    assert caplog.text.count(f"Error parsing feed 'Alpha': {reason}") == 4 and caplog.text.count(f"Error parsing feed 'Beta': {reason}") == 4
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.glob("rss_feeds_2*.json")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1


def test_a_run_fails_too_when_feedparser_itself_raises(monkeypatch: pytest.MonkeyPatch):
    """The failures the library does raise (a body that stalls past the socket timeout) come out of feedparser.parse(), and count the same."""
    etl = _etl()
    asked = _serve(monkeypatch, {_url(feed["name"]): TimeoutError("timed out") for feed in FEEDS})

    with pytest.raises(ETLError, match="none of the 2 feeds asked could be read"):
        etl.run()

    assert len(asked) == 8
    assert _summary(etl)["status"] == "failed"


def test_feeds_without_entries_are_an_empty_run_not_a_failure(monkeypatch: pytest.MonkeyPatch):
    etl = _etl()
    asked = _serve(monkeypatch, {_url("Alpha"): _answered(_feed()), _url("Beta"): _answered(_feed())})

    metrics = etl.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert len(asked) == 2  # both feeds answered: nothing to retry
    assert metrics.is_successful is False
    summary = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert etl.circuit_breaker.state.failure_count == 0


def test_feeds_that_answer_with_a_malformed_body_keep_todays_warning_and_are_an_empty_run(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """A 2xx is a request that was answered, whatever the body held: it is not a failed request, and the run stays an empty one."""
    etl = _etl()
    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    _serve(monkeypatch, _every_feed(lambda: _answered(b"not a feed at all")))

    metrics = etl.run()

    assert metrics.is_successful is False
    assert caplog.text.count("returned errors:") == 2 and "Error parsing feed" not in caplog.text
    assert (_summary(etl)["status"], _summary(etl)["empty_streak"]) == ("empty", 1)


def test_feeds_with_entries_are_saved_as_before(monkeypatch: pytest.MonkeyPatch):
    etl = _etl()
    _serve(monkeypatch, {_url("Alpha"): _answered(_feed(ONE_ENTRY)), _url("Beta"): _answered(_feed(ONE_ENTRY))})

    metrics = etl.run()

    assert metrics.is_successful is True
    summary = _summary(etl)
    assert (summary["status"], summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == ("ok", 2, 2, 2)
    saved = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert [entry["source"] for entry in saved] == ["RSS (Alpha)", "RSS (Beta)"]
    assert saved[0] == {
        "title": "One entry",
        "url": "https://example.com/one",
        "description": "A summary",
        "published_at": "2026-12-04T10:00:00",
        "source": "RSS (Alpha)",
        "author": "Alpha",
    }
    dated = [path for path in etl.output_dir.glob("rss_feeds_2*.json")]
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved  # the dated copy of the run


def test_a_failed_feed_is_skipped_and_the_other_one_is_loaded(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """One feed fails and another answers with entries: the run goes on, as before, and the failure is an ERROR now."""
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    asked = _serve(monkeypatch, {_url("Alpha"): _no_body(403), _url("Beta"): _answered(_feed(ONE_ENTRY))})

    metrics = etl.run()

    assert metrics.is_successful is True
    assert len(asked) == 2  # the run succeeded on its first attempt
    assert caplog.text.count("Error parsing feed 'Alpha': HTTP 403") == 1
    saved = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert [entry["source"] for entry in saved] == ["RSS (Beta)"]
    assert _summary(etl)["status"] == "ok"


def test_a_feed_behind_a_redirect_is_read_only_when_a_feed_came_back(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """feedparser follows a redirect and keeps the status of the first hop, whatever the target answered: the feed itself says whether one came back."""
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    _serve(monkeypatch, {_url("Alpha"): _answered(_feed(ONE_ENTRY), status=301), _url("Beta"): _no_body(301)})

    assert etl.run().is_successful is True

    assert caplog.text.count("Error parsing feed 'Beta': HTTP 301 and no feed came back") == 1
    assert "Error parsing feed 'Alpha'" not in caplog.text
    assert [entry["source"] for entry in json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))] == ["RSS (Alpha)"]


@pytest.mark.parametrize(
    ("feed", "failure"),
    [
        (_no_body(404), "HTTP 404"),
        (_no_body(429), "HTTP 429"),
        (_no_body(500), "HTTP 500"),
        (_not_connected(), "URLError"),
        (_answered(_feed(ONE_ENTRY)), None),
        (_answered(_feed()), None),
        (_answered(b"not a feed at all"), None),  # a 2xx whose body is malformed: answered, and today's warning says so
        (_answered(b""), None),
        (_answered(_feed(ONE_ENTRY), status=301), None),  # a redirect to a feed: read
        (_answered(_feed(), status=302), None),  # a redirect to a feed without entries: answered
        (_no_body(301), "HTTP 301 and no feed came back"),  # what a redirect to a 404, a 429 or a 410 with an empty body looks like
        (_answered(b"not a feed at all", status=301), "HTTP 301 and no feed came back"),
        (_no_body(304), "HTTP 304 and no feed came back"),
    ],
    ids=["HTTP 404", "HTTP 429", "HTTP 500", "connection refused", "200 with entries", "200 without entries", "200 malformed", "200 empty", "301 to a feed", "302 to a feed without entries", "301 to no feed", "301 to a malformed body", "304"],
)
def test_what_counts_as_a_failed_request(feed: FeedParserDict, failure: str | None):
    assert rss_feed_etl._request_failure(feed) == failure
