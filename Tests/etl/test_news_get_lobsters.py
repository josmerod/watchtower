"""Lobsters: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

Until now a failed request was logged inside the fetch, which answered an empty list, so ``@with_retry`` never retried
and the run exited 0: the cycle said ``SUCCESS``, and nothing said the source was dead until its file was a day old.

No test reaches the network: ``requests.get`` is replaced at the module's namespace. No test reads or writes a real
``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import feedparser
import pytest
import requests
import tenacity

from src.etl.news import news_get_lobsters as etl

TITLE = "Changes to SourceHut's terms of service"
LINK = "https://sourcehut.org/blog/2026-08-27-tos-changes/"
PUBLISHED = "2026-08-27T03:37:19-05:00"
ONE_ENTRY = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Lobsters</title>
  <item>
    <title>{TITLE}</title>
    <link>{LINK}</link>
    <guid>{LINK}</guid>
    <pubDate>Thu, 27 Aug 2026 03:37:19 -0500</pubDate>
    <description>&lt;p&gt;some &lt;b&gt;markup&lt;/b&gt; in the summary&lt;/p&gt;</description>
    <category>legal</category>
  </item>
</channel>
</rss>
""".encode()
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Lobsters</title>
</channel>
</rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


class _Response:
    """What ``requests.get`` hands back: the feed's bytes and the status ``raise_for_status`` reads."""

    def __init__(self, content: bytes, status: int = 200) -> None:
        self.content = content
        self.status = status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status} Server Error for the feed")


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def previous(root: Path) -> Path:
    """The file of the last good run, under the project root the tests use."""
    path = root / "data" / "news" / "lobsters_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared retry policy waits about 1 s, 2 s and 4 s between attempts; not here."""
    monkeypatch.setattr(etl.fetch_lobsters.retry, "wait", tenacity.wait_none())


def _kept(previous: Path) -> None:
    """The previous file is as it was, and no dated copy of the failed run was written next to it."""
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [previous.name]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "news" / "lobsters_latest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("answer", "error"), [("connection error", requests.ConnectionError), ("HTTP 503", requests.HTTPError)])
def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(
    root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, no_wait: None, previous: Path, answer: str, error: type[Exception]
) -> None:
    attempts = []

    def get(url: str, **kwargs) -> _Response:
        attempts.append(url)
        if answer == "HTTP 503":
            return _Response(b"", status=503)
        raise requests.ConnectionError(MARK)

    monkeypatch.setattr(etl.requests, "get", get)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(error):
        etl.main()

    assert attempts == [etl.FEED_URL] * 4  # 1 + 3 retries: with_retry retries what reaches it
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]  # the lines of the retry policy are src/utils/retry.py's
    assert lines == [f"Failed to fetch Lobsters RSS: {error.__name__}"] * 4  # said on every attempt, as before: the type of the error alone (T-397)
    assert MARK not in "\n".join(lines)
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, previous: Path) -> None:
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(NO_ENTRIES))
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="Lobsters ETL read nothing"):
        etl.main()

    assert "nothing was saved and the previous file is kept" in caplog.text  # the reason reaches the common log
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(ONE_ENTRY))

    etl.main()

    saved = _saved(root)
    assert [(item["title"], item["link"], item["published"]) for item in saved] == [(TITLE, LINK, PUBLISHED)]
    assert saved[0]["source"] == "lobsters" and saved[0]["source_category"] == "developer_community" and saved[0]["platform"] == "lobsters"
    assert "<" not in saved[0]["summary"] and "some markup in the summary" in saved[0]["summary"]
    assert saved[0]["categories"] == ["legal"]
    dated = list((root / "data" / "news").glob("lobsters_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert (root / "data" / "news" / "lobsters_latest.csv").is_file()


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The feed is named as before, by its name, and the run ends as it ended.
MADE_UP = "https://example.invalid/feeds/lobsters/feed.xml"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = ONE_ENTRY.partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_with(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The parser reads the feed for real and hands it back as one it stopped on, with ``lost`` as its error, as feedparser does when its strict
    parser gives up."""
    real_parse = feedparser.parse

    def parse(body: bytes) -> feedparser.FeedParserDict:
        parsed = real_parse(body)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module's logger wrote."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name]


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_and_the_class_of_an_error_whose_message_quotes_the_address(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-465: the line interpolated the exception of the parser as text. It names the feed, as before, and says the error the way T-410 says one:
    its class, and its message only when it quotes no address. The entry is returned, as before."""
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(ONE_ENTRY))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [entry["title"] for entry in etl.fetch_lobsters()] == [TITLE]  # the entry is returned, as before

    assert _lines(caplog) == ["Lobsters feed parse warning: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(TRUNCATED))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl.fetch_lobsters() == []  # no entry in it, as before

    (line, *others) = _lines(caplog)
    assert not others and line.startswith("Lobsters feed parse warning: SAXParseException: ")
    assert "example.invalid" not in caplog.text
