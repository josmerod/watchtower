"""The scavenging RSS ETL fails when a keyed run reads nothing, and still skips a source without its tokens (T-362 / T-363).

The feeds are opt-in: ``scavenging.json`` expands ``${IPT_USER_ID}`` and ``${IPT_PASSKEY}`` into the address of its two
listings, so without both nothing is asked and the run ends well, as it always did. With them, a run that read nothing
exited 0 until T-362: a tracker that answered with an HTTP error, or refused the connection, never reached the ``except``
of the fetch, because feedparser keeps those two failures in the feed it returns. The run saw two categories without
entries. (The failures the library does raise are covered in ``Tests/unit/test_audit_quick_wins.py``.)

No network and no real credential here. ``feedparser.parse`` is replaced with what the library returns for each kind of
answer (shapes taken from it on 2026-12-05, against a local server), and the two variables hold made-up values.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.error import URLError

import feedparser
import pytest

import src.etl.goldigging.goldigging_scavenging_etl as scavenging_etl

OUTPUT = Path("data") / "goldigging_scavenging" / "output"
CATEGORIES = ("audiobooks", "courses")
# The two listings of the configuration, by the category id in their address.
AUDIOBOOKS, COURSES = ";64;", ";95;"

# A listing of a tracker as RSS 2.0, with one torrent, and the same channel without any.
ONE_ENTRY = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>tracker.example</title>
    <link>https://tracker.example/</link>
    <description>listings</description>
    <item>
      <title>Course one</title>
      <link>https://tracker.example/t/1</link>
      <pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate>
      <description>s</description>
    </item>
  </channel>
</rss>
"""
NO_ENTRY = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>tracker.example</title>
    <link>https://tracker.example/</link>
    <description>listings</description>
  </channel>
</rss>
"""
# What a tracker answers to an address it does not serve: a page, not a feed.
PAGE = b"<!doctype html><html><body>Just a moment...</body></html>"
# A feed address as the configuration expands it: the query is the account, so neither the log nor an error may carry it.
FEED_URL = "https://tracker.example/t.rss?u=not-a-real-user;tp=not-a-real-key"
PUBLIC_URL = "https://tracker.example/t.rss"
# How the ETL shows the address of its two listings once expanded: host and path, the query left out.
TRACKER = "https://iptorrents.com/t.rss"


# --- What feedparser returns ---

# The library's own ``parse``, kept before any test replaces it: the answers below are built with the real one.
PARSE = feedparser.parse


def _answered(body: bytes, status: int = 200) -> Any:
    """A request that was answered with ``status`` and ``body``: the body parsed for real, and the status. An HTTP error is not raised."""
    feed = PARSE(body)
    feed["status"] = status
    return feed


def _not_answered() -> Any:
    """A request that never got an answer: a bozo feed, no status, no entries. The error is kept in the feed, not raised."""
    feed = PARSE(b"")
    feed["status"] = None
    feed["bozo"] = 1
    feed["bozo_exception"] = URLError(ConnectionRefusedError(10061, "refused"))
    return feed


def _feedparser_answers(monkeypatch: pytest.MonkeyPatch, answer: Callable[[str], Any]) -> list[str]:
    """Replace ``feedparser.parse``: ``answer(url)`` is what the feed at ``url`` returns. Returns the addresses asked, one per attempt."""
    asked: list[str] = []

    def fake_parse(url: str) -> Any:
        asked.append(url)
        return answer(url)

    monkeypatch.setattr(scavenging_etl.feedparser, "parse", fake_parse)
    return asked


# --- The run ---


def _with_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both tokens set, to values no tracker ever issued."""
    monkeypatch.setenv("IPT_USER_ID", "not-a-real-user")
    monkeypatch.setenv("IPT_PASSKEY", "not-a-real-key")


@pytest.fixture()
def run_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A run of ``main()`` under ``tmp_path``, with neither token in the environment unless a test sets its own made-up ones."""
    for name in ("IPT_USER_ID", "IPT_PASSKEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(scavenging_etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _files(root: Path) -> dict[str, bytes]:
    """Every file under ``root``, by path, as bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _previous_outputs(root: Path) -> dict[str, bytes]:
    """Write the files of the last good run of both categories and return what ``root`` holds, to compare with after a run."""
    output = root / OUTPUT
    output.mkdir(parents=True)
    for category in CATEGORIES:
        (output / f"{category}_rss_entries.json").write_bytes(f'[{{"title": "from the last good run of {category}"}}]'.encode())
        (output / f"{category}_rss_entries.csv").write_bytes(b"title\r\nfrom the last good run\r\n")
    return _files(root)


def _nothing_new_was_written(root: Path, before: dict[str, bytes]) -> bool:
    return _files(root) == before


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every line the ETL's logger wrote, as messages, whatever their level."""
    return [record.getMessage() for record in caplog.records if record.name == "ScavengingETL"]


SKIP_LINE = "Skipping source ipt in category {0}: missing env vars ['IPT_USER_ID', 'IPT_PASSKEY'] (set them in .env, e.g. IPT_USER_ID / IPT_PASSKEY)"
NONE_LINE = "No entries fetched for category '{0}'"


def test_without_the_tokens_no_feed_is_asked_and_the_run_ends_well(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The opt-in, exactly as it always was: a source without its tokens is skipped with its warning, nothing is asked or written, and no error."""
    asked = _feedparser_answers(monkeypatch, lambda url: pytest.fail("a feed was asked without its tokens"))
    caplog.set_level(logging.INFO, logger="ScavengingETL")

    scavenging_etl.main()

    assert asked == []
    assert _files(run_root) == {} and (run_root / OUTPUT).is_dir()  # the output folder is made, as before; no file in it
    assert _lines(caplog) == ["Starting Scavenging RSS ETL"] + [line for category in CATEGORIES for line in (SKIP_LINE.format(category), NONE_LINE.format(category))] + ["Scavenging RSS ETL completed"]
    assert [record.levelno for record in caplog.records if record.name == "ScavengingETL"] == [logging.INFO] + [logging.WARNING] * (2 * len(CATEGORIES)) + [logging.INFO]  # warnings only: nothing failed, no error


def test_a_keyed_run_that_reads_the_listings_saves_their_entries(monkeypatch: pytest.MonkeyPatch, run_root: Path) -> None:
    """A good keyed run writes what it wrote before: per listing and per category, in JSON and CSV."""
    _with_tokens(monkeypatch)
    asked = _feedparser_answers(monkeypatch, lambda url: _answered(ONE_ENTRY))

    scavenging_etl.main()

    assert len(asked) == 2 and all(url.startswith("https://iptorrents.com/t.rss?u=not-a-real-user;tp=not-a-real-key;") for url in asked)  # one request per listing, no retry
    output = run_root / OUTPUT
    for category in CATEGORIES:
        records = json.loads((output / f"{category}_rss_entries.json").read_text(encoding="utf-8"))
        assert [(record["title"], record["link"], record["category"], record["source"]) for record in records] == [("Course one", "https://tracker.example/t/1", category, "ipt")]
        assert (output / f"{category}_rss_entries.csv").is_file() and (output / category / "ipt_entries.json").is_file()


@pytest.mark.parametrize(("answer", "why"), [(partial(_answered, PAGE, status=403), "HTTP 403"), (_not_answered, "URLError")], ids=["forbidden", "no answer"])
def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], Any], why: str) -> None:
    """Neither listing can be read: an HTTP error for the first kind of answer, a connection never answered for the second. feedparser keeps both in the feed it returns, so until T-362 the run logged two feeds it called malformed, wrote nothing and exited 0."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    asked = _feedparser_answers(monkeypatch, lambda url: answer())
    caplog.set_level(logging.INFO, logger="ScavengingETL")

    with pytest.raises(RuntimeError, match="read nothing") as caught:
        scavenging_etl.main()

    assert len(asked) == 2  # one attempt per listing: no retry
    assert _lines(caplog) == ["Starting Scavenging RSS ETL"] + [line for category in CATEGORIES for line in (f"Fetching {category}/ipt -> {TRACKER}", f"Failed fetching {TRACKER}: {why}", NONE_LINE.format(category))]  # each request's own line, then the warning of its category
    assert [record.levelno for record in caplog.records if record.name == "ScavengingETL"] == [logging.INFO] + [logging.INFO, logging.ERROR, logging.WARNING] * len(CATEGORIES)
    assert "nothing was saved and the previous file is kept" in str(caught.value) and f"({len(CATEGORIES)} of their requests failed)" in str(caught.value)
    assert "not-a-real-user" not in caplog.text + str(caught.value) and "not-a-real-key" not in caplog.text + str(caught.value)  # neither the log nor the error names the account
    assert _nothing_new_was_written(run_root, before)


@pytest.mark.parametrize("body", [NO_ENTRY, PAGE], ids=["no entries", "not a feed"])
def test_a_listing_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, run_root: Path, body: bytes) -> None:
    """Both listings answer 200: a well-formed feed with no entry, or a page that is not a feed. Nothing is read, so nothing is saved."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    asked = _feedparser_answers(monkeypatch, lambda url: _answered(body))

    with pytest.raises(RuntimeError, match="read nothing"):
        scavenging_etl.main()

    assert len(asked) == 2 and _nothing_new_was_written(run_root, before)


def test_one_listing_failing_costs_its_own_files_and_the_other_is_saved(monkeypatch: pytest.MonkeyPatch, run_root: Path) -> None:
    """The clause of a run of several listings: one that cannot be read costs its own files only, and the run saves the other and ends well.

    It holds before T-362 too, with another line for the failing listing (``Malformed feed``, a warning): the exact line is pinned at the request level below.
    """
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    asked = _feedparser_answers(monkeypatch, lambda url: _answered(PAGE, status=403) if AUDIOBOOKS in url else _answered(ONE_ENTRY))

    scavenging_etl.main()

    assert len(asked) == 2
    output = run_root / OUTPUT
    assert json.loads((output / "courses_rss_entries.json").read_text(encoding="utf-8"))[0]["title"] == "Course one"
    assert (output / "courses" / "ipt_entries.json").is_file()
    assert {path.relative_to(run_root).as_posix(): path.read_bytes() for path in output.iterdir() if path.is_file() and "audiobooks" in path.name} == {name: content for name, content in before.items() if "audiobooks" in name}  # its files as the last good run left them
    assert not (output / "audiobooks").exists()


def test_a_listing_behind_a_redirect_is_read_when_a_feed_came_back(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """feedparser follows a redirect and keeps the status of the first hop, whatever the target answered: the feed itself says whether one
    came back. Until now the 301 of the first hop made the run count the listing as failed, and a tracker that moved its feed read nothing."""
    _with_tokens(monkeypatch)
    caplog.set_level(logging.INFO, logger="ScavengingETL")
    asked = _feedparser_answers(monkeypatch, lambda url: _answered(ONE_ENTRY, status=301) if AUDIOBOOKS in url else _no_body(301))

    scavenging_etl.main()

    assert len(asked) == 2  # one request per listing: no retry
    output = run_root / OUTPUT
    assert json.loads((output / "audiobooks_rss_entries.json").read_text(encoding="utf-8"))[0]["title"] == "Course one"  # the feed behind the redirect
    assert not (output / "courses_rss_entries.json").exists()  # the redirect that led to nothing: its own line, and no file
    assert _lines(caplog).count(f"Failed fetching {TRACKER}: HTTP 301 and no feed came back") == 1
    assert f"Failed fetching {TRACKER}: HTTP 301" not in _lines(caplog)


# --- The request ---


def _no_body(status: int) -> Any:
    """An answer that carried its status and an empty body: ``status`` is set and ``bozo`` is not, so nothing says it failed.

    What an HTTP error with an empty body looks like, and what a redirect to one looks like too (feedparser keeps the status of the first hop).
    """
    return _answered(b"", status=status)


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (partial(_no_body, 404), "HTTP 404"),
        (partial(_no_body, 429), "HTTP 429"),
        (partial(_no_body, 500), "HTTP 500"),
        (_not_answered, "URLError"),
        (partial(_answered, ONE_ENTRY), None),
        (partial(_answered, NO_ENTRY), None),
        (partial(_answered, PAGE), None),  # a 2xx whose body is not a feed: answered, and the warning of the fetch says so
        (partial(_no_body, 200), None),
        (partial(_answered, ONE_ENTRY, status=301), None),  # a redirect to a feed: read
        (partial(_answered, NO_ENTRY, status=302), None),  # a redirect to a feed without entries: answered
        (partial(_no_body, 301), "HTTP 301 and no feed came back"),  # what a redirect to a 404, a 429 or a 410 with an empty body looks like
        (partial(_answered, PAGE, status=301), "HTTP 301 and no feed came back"),
        (partial(_no_body, 304), "HTTP 304 and no feed came back"),
    ],
    ids=["HTTP 404", "HTTP 429", "HTTP 500", "no answer", "200 with an entry", "200 without entries", "200 not a feed", "200 empty", "301 to a feed", "302 to a feed without entries", "301 to no feed", "301 to a page", "304"],
)
def test_what_counts_as_a_failed_request(answer: Callable[[], Any], failure: str | None) -> None:
    """The rule every feed of the wave follows: 400 or more is a failed request, a 3xx is one only when no feed came back, no status and
    ``bozo`` is the class of the error, and anything else was answered."""
    assert scavenging_etl._request_failure(answer()) == failure


@pytest.mark.parametrize(("answer", "why"), [(partial(_answered, PAGE, status=403), "HTTP 403"), (partial(_answered, PAGE, status=429), "HTTP 429"), (_not_answered, "URLError")], ids=["forbidden", "rate-limited", "no answer"])
def test_a_failed_request_is_named_and_raises_without_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer: Callable[[], Any], why: str) -> None:
    """A failed request is read off the answer: its status, or the class of the error when none came. The address is the account, so neither the line nor the error carries it.

    The error is checked by name, not with ``pytest.raises(FeedFetchError)``, so that before the change the test fails on the behaviour (no error raised) and not on a missing name.
    """
    caplog.set_level(logging.WARNING, logger="ScavengingETL")
    _feedparser_answers(monkeypatch, lambda url: answer())

    with pytest.raises(Exception) as caught:
        scavenging_etl.fetch_rss_entries(FEED_URL)

    assert type(caught.value).__name__ == "FeedFetchError" and str(caught.value) == why
    assert _lines(caplog) == [f"Failed fetching {PUBLIC_URL}: {why}"]  # the one line of the failure
    assert [record.levelno for record in caplog.records if record.name == "ScavengingETL"] == [logging.ERROR]
    assert "not-a-real-user" not in caplog.text + str(caught.value) and "not-a-real-key" not in caplog.text + str(caught.value)


def test_a_page_answered_as_the_feed_is_not_a_failed_request_and_holds_no_entry(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A 200 that is not a feed: the request succeeded, so nothing raises here; the feed gives nothing, and its warning stays."""
    caplog.set_level(logging.WARNING, logger="ScavengingETL")
    _feedparser_answers(monkeypatch, lambda url: _answered(PAGE))

    assert scavenging_etl.fetch_rss_entries(FEED_URL) == []

    (line,) = _lines(caplog)
    assert line.startswith(f"Malformed feed at {PUBLIC_URL}: ")
