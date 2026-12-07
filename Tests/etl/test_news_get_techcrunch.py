"""TechCrunch: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

The six category feeds are combined into one output, so a failed request of ONE feed is logged as before and the others
are saved. Until now a run in which every feed failed, or gave no entry, saved nothing and exited 0: the cycle said
``SUCCESS``, and nothing said the source was dead until its file was a day old.

A second defect, found by the agents of that PR: the test that sends a date to the ISO branch was ``"T" in published_raw``,
true for ``Tue`` and ``Thu`` too. An RSS date of those two days took that branch, failed there and stayed raw, with a warning
per entry, while its siblings got an ISO date.

A third defect (T-381): ``@with_retry`` sat on the function that loops over the six feeds, and the error of a failed feed was
caught inside that loop, so none ever reached the decorator and a failing feed was asked once. The decorator is on the request
of ONE feed now: a transient failure is asked again, a feed that still fails is counted, and the run ends with an error only
when no feed could be read, as before. How many attempts the shared policy makes is not pinned here, only that it was reached.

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

from src.etl.news import news_get_techcrunch as etl
from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils import file_system

PUBLISHED = "2026-08-28T06:15:13-04:00"
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>TechCrunch</title>
</channel>
</rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def _feed(source: str) -> bytes:
    """One of the six feeds, with one entry named after it."""
    link = f"https://techcrunch.com/2026/08/28/{source.replace('_', '-')}/"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>TechCrunch {source}</title>
  <item>
    <title>{source} story</title>
    <link>{link}</link>
    <guid isPermaLink="false">{link}?post=1</guid>
    <pubDate>Fri, 28 Aug 2026 06:15:13 -0400</pubDate>
    <description>A plain summary.</description>
  </item>
</channel>
</rss>
""".encode()


ONE_ENTRY_EACH = {url: _feed(source) for source, url in etl.RSS_FEEDS.items()}
FEEDS = list(etl.RSS_FEEDS)


class _Response:
    """What ``requests.get`` hands back: the feed's bytes, and a status that ``raise_for_status`` turns into the error ``requests`` raises
    (an ``HTTPError`` that carries the response, so that a reader of the status code finds it)."""

    def __init__(self, content: bytes, status: int = 200) -> None:
        self.content = content
        self.status = status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            response = requests.Response()
            response.status_code = self.status
            raise requests.HTTPError(f"{self.status} Server Error for the feed", response=response)


def _serve(monkeypatch: pytest.MonkeyPatch, **answers) -> list[str]:
    """Make ``requests.get`` answer every feed with its own entry, except the addresses in ``answers`` (feed bytes, a ``_Response`` or an error to raise).

    Returns the addresses asked, in order.
    """
    asked: list[str] = []

    def get(url: str, **kwargs) -> _Response:
        asked.append(url)
        answer = answers.get(url, ONE_ENTRY_EACH[url])
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, _Response) else _Response(answer)

    monkeypatch.setattr(etl.requests, "get", get)
    return asked


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def previous(root: Path) -> Path:
    """The file of the last good run, under the project root the tests use."""
    path = root / "data" / "news" / "techcrunch_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared retry policy waits between the attempts of ``with_retry``; not here."""
    monkeypatch.setattr(etl.fetch_techcrunch_feed.retry, "wait", tenacity.wait_none())


def _kept(previous: Path) -> None:
    """The previous file is as it was, and no dated copy of the failed run was written next to it."""
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [previous.name]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "news" / "techcrunch_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, previous: Path) -> None:
    """Every feed refuses the connection: nothing was read, so the run ends with an error. Each failure reached ``with_retry``, which asked again."""
    asked = _serve(monkeypatch, **{url: requests.ConnectionError(MARK) for url in etl.RSS_FEEDS.values()})
    caplog.set_level(logging.ERROR, logger="TechCrunchETL")

    with pytest.raises(RuntimeError, match="TechCrunch ETL read nothing"):
        etl.main()

    assert list(dict.fromkeys(asked)) == [etl.RSS_FEEDS[source] for source in FEEDS]  # every feed, in order
    assert min(asked.count(url) for url in asked) >= 2  # asked again by with_retry, every one (how many times is the policy's)
    lines = [record.getMessage() for record in caplog.records if record.name == "TechCrunchETL"]  # the lines of the retry policy are src/utils/retry.py's
    assert lines == [f"Could not fetch or parse feed from {source}: ConnectionError" for source in FEEDS] + ["Could not read 6 of the 6 feeds; feeds read: 0", "TechCrunch ETL failed: RuntimeError"]  # said once for each feed and for the run, with the type of the error: its message quotes the address (T-397)
    assert not any(MARK in line for line in lines)
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    asked = _serve(monkeypatch, **dict.fromkeys(etl.RSS_FEEDS.values(), NO_ENTRIES))

    with pytest.raises(RuntimeError, match="TechCrunch ETL read nothing"):
        etl.main()

    assert asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One entry per feed: the output holds the six, each under its own feed."""
    asked = _serve(monkeypatch)

    etl.main()

    assert asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    saved = _saved(root)
    assert [(item["title"], item["source"], item["published"]) for item in saved] == [(f"{source} story", source, PUBLISHED) for source in FEEDS]
    first = saved[0]
    assert first["link"] == "https://techcrunch.com/2026/08/28/techcrunch-main/" and first["source_category"] == "general"
    assert first["summary"] == "A plain summary." and first["platform"] == "techcrunch" and saved[-1]["source_category"] == "ai"
    dated = list((root / "data" / "news").glob("techcrunch_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert (root / "data" / "news" / "techcrunch_latest.csv").is_file()


def test_one_feed_failing_is_logged_and_the_others_are_saved(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Five feeds read, one down: a run that reads something is saved and ends well, as before."""
    dead = etl.RSS_FEEDS["techcrunch_ai"]
    asked = _serve(monkeypatch, **{dead: requests.ConnectionError("network down")})
    caplog.set_level(logging.ERROR, logger="TechCrunchETL")

    etl.main()

    assert list(dict.fromkeys(asked)) == [etl.RSS_FEEDS[source] for source in FEEDS]  # every feed, in order
    assert asked.count(dead) >= 2  # the failure left the decorated function and reached with_retry, which asked again
    assert caplog.text.count("Could not fetch or parse feed from techcrunch_ai") == 1  # said once, after its last attempt
    assert "Could not fetch or parse feed from techcrunch_ai: ConnectionError" in caplog.text  # the type of the error, never its message (T-397)
    assert "Could not read 1 of the 6 feeds; feeds read: 5" in caplog.text
    assert [item["source"] for item in _saved(root)] == [source for source in FEEDS if source != "techcrunch_ai"]


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (requests.ConnectionError("network down"), "a connection error"),
        (requests.Timeout("read timed out"), "a timeout"),
        (_Response(b"", status=429), "an HTTP 429"),
        (_Response(b"", status=503), "an HTTP 5xx"),
    ],
    ids=["connection error", "timeout", "HTTP 429", "HTTP 503"],
)
def test_a_transient_failure_of_one_feed_reaches_with_retry_and_is_asked_again(root: Path, monkeypatch: pytest.MonkeyPatch, answer, failure: str) -> None:
    """Each failure the retry policy asks again for (a connection error, a timeout, a 429, a 5xx) leaves the request of the feed and
    reaches ``with_retry``: the feed is asked more than once. Until T-381 the error was caught inside the decorated loop and the feed was
    asked once, whatever the failure."""
    dead = etl.RSS_FEEDS["techcrunch_funding"]
    asked = _serve(monkeypatch, **{dead: answer})

    etl.main()

    assert asked.count(dead) >= 2, f"{failure} was asked once: it never reached with_retry"
    assert list(dict.fromkeys(asked)) == [etl.RSS_FEEDS[source] for source in FEEDS]  # every feed, in order
    assert [item["source"] for item in _saved(root)] == [source for source in FEEDS if source != "techcrunch_funding"]


TUESDAY, WEDNESDAY, THURSDAY = "Tue, 02 Dec 2026 10:00:00 +0000", "Wed, 02 Dec 2026 10:00:00 +0000", "Thu, 03 Dec 2026 10:00:00 +0000"


def _dated_feed(*items: tuple[str, str]) -> bytes:
    """The main feed holding one entry per ``(title, pubDate)`` given."""
    entries = "".join(
        f"""  <item>
    <title>{title}</title>
    <link>https://techcrunch.com/2026/12/02/{title}/</link>
    <guid isPermaLink="false">https://techcrunch.com/2026/12/02/{title}/?post=1</guid>
    <pubDate>{pubdate}</pubDate>
  </item>
"""
        for title, pubdate in items
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>TechCrunch main</title>
{entries}</channel>
</rss>
""".encode()


def test_an_entry_dated_on_a_tuesday_or_a_thursday_gets_the_published_of_its_wednesday_sibling(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The test that sends a date to the ISO branch was ``"T" in published_raw``, true for ``Tue`` and ``Thu`` too: an RSS date of those two days failed there and stayed raw, with a warning per entry."""
    main = etl.RSS_FEEDS["techcrunch_main"]
    _serve(monkeypatch, **{main: _dated_feed(("tuesday", TUESDAY), ("wednesday", WEDNESDAY), ("thursday", THURSDAY), ("wednesday-3", "Wed, 03 Dec 2026 10:00:00 +0000"))})
    caplog.set_level(logging.WARNING, logger="TechCrunchETL")

    etl.main()

    published = {item["title"]: item["published"] for item in _saved(root) if item["source"] == "techcrunch_main"}
    assert published["tuesday"] == published["wednesday"] == "2026-12-02T10:00:00+00:00"
    assert published["thursday"] == published["wednesday-3"] == "2026-12-03T10:00:00+00:00"
    assert "Could not parse publication date" not in caplog.text  # nothing stays raw, so no entry is warned about


@pytest.mark.parametrize("pubdate", ["2026-12-02T10:00:00+00:00", "2026-12-02T10:00:00-05:00"])
def test_an_iso_dated_entry_keeps_its_value(root: Path, monkeypatch: pytest.MonkeyPatch, pubdate: str) -> None:
    """A date the feed gives in ISO 8601 with an offset keeps its value, by either half of the test that sends it to the ISO branch."""
    _serve(monkeypatch, **{etl.RSS_FEEDS["techcrunch_main"]: _dated_feed(("iso", pubdate))})

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "techcrunch_main"]
    assert entry["published"] == pubdate


def _run_out_of_space(monkeypatch: pytest.MonkeyPatch, writes_before: int) -> None:
    """Make ``json.dump`` write ``writes_before`` files whole and fail on the next, as a full disk does, once the start of the text is out."""
    real_dump = json.dump
    written = 0

    def dump(entries: object, file: object, **kwargs: object) -> None:
        nonlocal written
        written += 1
        if written <= writes_before:
            real_dump(entries, file, **kwargs)  # type: ignore[arg-type]
            return
        file.write("[{")  # type: ignore[attr-defined]
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(file_system.json, "dump", dump)  # the helper dumps: write_json_whole, of src/utils/file_system


@pytest.mark.parametrize("failing", ["the dated copy", "the latest file"])
def test_a_json_write_that_fails_halfway_leaves_no_half_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path, failing: str) -> None:
    """The two JSON files were written in place, the dated copy first and then the latest file, and ``open(..., "w")`` empties a file before the
    first byte of its new text is there: a run that died mid-write (a full disk, here) left the start of the new text in place of the file it
    was writing, half a dated copy or the latest file gone.

    Each now goes to a temporary file next to it that then replaces it: a file is either the previous one or the whole new one, the run
    fails with the error of the disk, and the temporary file goes (T-381). The CSV copies are still written in place.
    """
    _serve(monkeypatch)
    _run_out_of_space(monkeypatch, writes_before=0 if failing == "the dated copy" else 1)

    with pytest.raises(OSError, match="No space left"):
        etl.main()

    if failing == "the dated copy":
        _kept(previous)  # the latest file was never opened for writing
    else:
        assert previous.read_bytes() == PREVIOUS  # the latest file is the previous one, whole: the run failed before anything replaced it
        (dated, *_) = [path for path in previous.parent.iterdir() if path.name.startswith("techcrunch_2") and path.suffix == ".json"]
        assert [item["source"] for item in json.loads(dated.read_text(encoding="utf-8"))] == FEEDS  # written whole first
    assert not list(previous.parent.glob("*.tmp"))  # the temporary file goes with the failure


def test_an_iso_date_ending_in_z_gives_the_published_of_its_offset_spelling(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A date in ISO 8601 ending in ``Z`` is the same instant as its ``+00:00`` spelling, and it gives the same ``published``.

    The ``Z`` case the ISO branch carried was never reached by such a date: ``Z`` is not an offset, so the date takes the third branch, where
    ``fromisoformat`` reads the ``Z`` itself (Python 3.11+). The case is gone; the instant stays (T-381).
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["techcrunch_main"]: _dated_feed(("zulu", "2026-12-02T10:00:00Z"), ("offset", "2026-12-02T10:00:00+00:00"))})

    etl.main()

    published = {item["title"]: item["published"] for item in _saved(root) if item["source"] == "techcrunch_main"}
    assert published["zulu"] == published["offset"] == "2026-12-02T10:00:00+00:00"


def test_a_date_that_takes_the_iso_branch_and_cannot_be_read_there_stays_raw(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The only strings that reached the dead ``Z`` case were dates that could not be read anyway: they stay as the feed gave them, with a warning per entry."""
    malformed = "2026-12-02T10:00:00-0Z"  # the test of the ISO branch sees a "T" and an offset; fromisoformat does not read that offset
    _serve(monkeypatch, **{etl.RSS_FEEDS["techcrunch_main"]: _dated_feed(("malformed", malformed))})
    caplog.set_level(logging.WARNING, logger="TechCrunchETL")

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "techcrunch_main"]
    assert entry["published"] == malformed
    assert f"Could not parse publication date '{malformed}' for entry 'malformed' from techcrunch_main" in caplog.text


def test_the_line_of_a_date_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the date. It names its type: the message quotes the text the feed wrote (T-397)."""

    def unreadable(*_: object) -> str:
        raise ValueError(MARK)

    monkeypatch.setattr(etl, "published_date", unreadable)
    _serve(monkeypatch)
    caplog.set_level(logging.WARNING, logger="TechCrunchETL")

    etl.main()

    warnings = [record.getMessage() for record in caplog.records if record.name == "TechCrunchETL" and record.levelname == "WARNING"]
    assert warnings == [f"Could not parse publication date 'Fri, 28 Aug 2026 06:15:13 -0400' for entry '{source} story' from {source}: ValueError. Using raw value." for source in FEEDS]
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == "TechCrunchETL")


SHAPES = [  # (the pubDate on the wire, the "published" it gives)
    ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # a numeric offset: kept
    ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00+00:00"),  # a named zone: kept, as the offset it names
    ("Sat, 05 Dec 2026 10:00:00 UT", "2026-12-05T10:00:00+00:00"),  # a zone strptime does not know: UTC all the same
    ("2026-12-05T10:00:00Z", "2026-12-05T10:00:00+00:00"),  # ISO 8601
    ("Sat, 05 Dec 2026 10:00:00 XX", "Sat, 05 Dec 2026 10:00:00 XX"),  # a zone nobody reads: the raw value
    ("1796464800", "2026-12-05T10:00:00+00:00"),  # a Unix time: the instant it names, in UTC
]


@pytest.mark.parametrize("pubdate, stamp", SHAPES, ids=["numeric offset", "GMT", "UT", "ISO", "unknown zone", "Unix time"])
def test_a_date_gives_its_stamp_with_its_zone(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pubdate: str, stamp: str) -> None:
    """The shapes of ``pubDate`` and the ``published`` each gives: the ones of VentureBeat, because both read a date through the one
    function of the family now (T-392).

    A date that names UTC (``GMT``, ``UT``) leaves with the ``+00:00`` it means. Here ``GMT`` came out without its zone and
    ``UT`` stayed raw with a warning per entry. Every reader takes a stamp without a zone as UTC, so no entry moved: only
    the text says the zone now, in the file and in the CSV export of the News tab.

    A Unix time was read with the clock of the machine and written without its zone: one hour off once every reader took
    the stamp as UTC, on a machine that is not on UTC.
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["techcrunch_main"]: _dated_feed(("dated", pubdate))})
    caplog.set_level(logging.WARNING, logger="TechCrunchETL")

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "techcrunch_main"]
    assert entry["published"] == stamp
    assert ("Could not parse publication date" in caplog.text) == (stamp == pubdate)  # said for the raw date alone


def test_the_request_carries_the_user_agent_of_watchtower(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-396: every feed is asked under the name of Watchtower, the descriptive agent of T-336, as the readers of the family."""
    _serve(monkeypatch)
    served = etl.requests.get
    seen: list[object] = []

    def spy(url: str, **kwargs: object) -> _Response:
        seen.append(kwargs["headers"])
        return served(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", spy)

    etl.main()

    assert seen == [{"User-Agent": WATCHTOWER_USER_AGENT}] * len(FEEDS)


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The feed keeps being named by its source, as before, and the run ends as it ended: a feed that did not parse is read all the same.
MADE_UP = "https://example.invalid/feeds/techcrunch/{}.xml"  # made up: the address the error of the parser quotes below, by source; no site answers it
STUCK = FEEDS[0]  # the source of the feed the tests below make the parser stop on
STUCK_BODY = ONE_ENTRY_EACH[etl.RSS_FEEDS[STUCK]]
TRUNCATED = STUCK_BODY.partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_on(monkeypatch: pytest.MonkeyPatch, body: bytes, lost: Exception) -> None:
    """The parser reads every feed for real and hands back as one it stopped on the feed whose bytes are ``body``, with ``lost`` as its error, as
    feedparser does when its strict parser gives up."""
    real_parse = feedparser.parse

    def parse(document: bytes, *args: object, **options: object) -> feedparser.FeedParserDict:
        parsed = real_parse(document, *args, **options)
        if document == body:
            parsed["bozo"] = 1
            parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of WARNING of the module's logger."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == "WARNING"]


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_by_its_source_and_the_class_of_an_error_whose_message_quotes_the_address(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-465: the line interpolated the exception of the parser as text. It names the feed, as before, by its source, and says the error the way
    T-410 says one: its class, and its message only when it quotes no address. The feed is read all the same, as before."""
    _serve(monkeypatch)
    _parser_that_stops_on(monkeypatch, STUCK_BODY, ValueError(f"could not parse {MADE_UP.format(STUCK)}"))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()  # ends well: every feed was read, the one that did not parse included

    assert _warnings(caplog) == [f"Error parsing feed from {STUCK}: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message
    assert [item["title"] for item in _saved(root)] == [f"{source} story" for source in FEEDS]  # the entry of every feed, the one that did not parse included


def test_the_line_of_a_feed_that_is_not_well_formed_names_the_feed_and_keeps_what_the_parser_said_of_it(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said, and the feed is named by its source. The run
    ends well with what the other feeds gave, as before."""
    _serve(monkeypatch, **{etl.RSS_FEEDS[STUCK]: TRUNCATED})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    (line, *others) = _warnings(caplog)
    assert not others and line.startswith(f"Error parsing feed from {STUCK}: SAXParseException: ")
    assert "example.invalid" not in caplog.text
    assert [item["title"] for item in _saved(root)] == [f"{source} story" for source in FEEDS if source != STUCK]
