"""VentureBeat: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

The six category feeds are combined into one output, so a failed request of ONE feed is logged as before and the others
are saved. Until now a run in which every feed failed, or gave no entry, saved nothing and exited 0: the cycle said
``SUCCESS``, and nothing said the source was dead until its file was a day old.

A second defect, found by the agents of that PR: the test that sends a date to the ISO branch was ``"T" in published_raw``,
true for ``Tue`` and ``Thu`` too. An RSS date of those two days took that branch, failed there and stayed raw, with a warning
per entry, while its siblings got an ISO date.

A third (T-381 (27)): the feeds were read through ``cloudscraper``, and the gaming feed, the one behind Cloudflare,
answered 403 to it in most runs. They are read through ``requests`` now, one request each, a second apart.

A fourth (T-390): a date the feed gave as ``GMT`` came out without its zone (``%Z`` drops it) and one given as ``UT``
stayed raw. Both leave as ``+00:00`` now, which moves no entry: every reader takes a stamp without a zone as UTC.

No test reaches the network: ``requests.get`` is replaced, and a run that went back to ``cloudscraper`` fails instead of
asking the site. No test reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

import cloudscraper
import feedparser
import pytest
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news import news_get_venturebeat as etl
from src.services import content_search
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils, file_system
from src.watchers.data_freshness_watcher import newest_item_epoch
from Tests.etl.clocks import madrid_clock

PUBLISHED = "2026-08-28T06:15:13-04:00"
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>VentureBeat</title>
</channel>
</rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def _feed(source: str) -> bytes:
    """One of the six feeds, with one entry named after it."""
    link = f"https://venturebeat.com/{source.replace('_', '-')}/a-story"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>VentureBeat {source}</title>
  <item>
    <title>{source} story</title>
    <link>{link}</link>
    <guid isPermaLink="false">{link}</guid>
    <pubDate>Fri, 28 Aug 2026 06:15:13 -0400</pubDate>
    <description>A plain summary.</description>
  </item>
</channel>
</rss>
""".encode()


ONE_ENTRY_EACH = {url: _feed(source) for source, url in etl.RSS_FEEDS.items()}
FEEDS = list(etl.RSS_FEEDS)


class _Response:
    """What ``requests.get`` hands back: the feed's bytes, and a status that ``raise_for_status`` turns into the error ``requests``
    raises (an ``HTTPError`` that carries the response, so that a reader of the status code finds it)."""

    def __init__(self, content: bytes, status: int = 200) -> None:
        self.content = content
        self.status = status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            response = requests.Response()
            response.status_code = self.status
            raise requests.HTTPError(f"{self.status} Client Error for the feed", response=response)


class _Client:
    """What the module asked: the addresses in order, and the headers and the timeout of each request."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.headers: list[dict] = []
        self.timeouts: list = []

    def get(self, url: str, **kwargs) -> _Response:
        self.asked.append(url)
        self.headers.append(kwargs.get("headers"))
        self.timeouts.append(kwargs.get("timeout"))
        answer = self.answers.get(url, ONE_ENTRY_EACH[url])
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, _Response) else _Response(answer)


def _serve(monkeypatch: pytest.MonkeyPatch, **answers) -> _Client:
    """``answers`` maps an address to feed bytes, a ``_Response`` or an error to raise."""
    client = _Client(answers)
    monkeypatch.setattr(etl.requests, "get", client.get)
    return client


@pytest.fixture(autouse=True)
def no_cloudscraper(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module stopped reading its feeds through ``cloudscraper``: a run that goes back to it fails here, instead of reaching the site."""
    monkeypatch.setattr(cloudscraper, "create_scraper", lambda *args, **kwargs: pytest.fail("the feeds are read through cloudscraper again"))


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses of the run, in seconds: ``time.sleep`` is not waited here."""
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    return slept


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def previous(root: Path) -> Path:
    """The file of the last good run, under the project root the tests use."""
    path = root / "data" / "news" / "venturebeat_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _kept(previous: Path) -> None:
    """The previous file is as it was, and no dated copy of the failed run was written next to it."""
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [previous.name]


def _saved(root: Path) -> list[dict]:
    return json.loads((root / "data" / "news" / "venturebeat_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, previous: Path) -> None:
    """Every feed refuses the connection: nothing was read, so the run ends with an error. Each feed is asked once: a failure is logged and the run goes on, as before."""
    client = _serve(monkeypatch, **{url: requests.ConnectionError(MARK) for url in etl.RSS_FEEDS.values()})
    caplog.set_level(logging.ERROR, logger="VentureBeatETL")

    with pytest.raises(RuntimeError, match="VentureBeat ETL read nothing"):
        etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    lines = [record.getMessage() for record in caplog.records if record.name == "VentureBeatETL"]
    assert lines == [f"Could not fetch or parse feed from {source}: ConnectionError" for source in FEEDS] + ["VentureBeat ETL failed: RuntimeError"]  # said for each feed and for the run, with the type of the error: its message quotes the address (T-397)
    assert not any(MARK in line for line in lines)
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    client = _serve(monkeypatch, **dict.fromkeys(etl.RSS_FEEDS.values(), NO_ENTRIES))

    with pytest.raises(RuntimeError, match="VentureBeat ETL read nothing"):
        etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One entry per feed: the output holds the six, each under its own feed."""
    client = _serve(monkeypatch)

    etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS] and client.timeouts == [etl.REQUEST_TIMEOUT] * len(FEEDS)
    saved = _saved(root)
    assert [(item["title"], item["source"], item["published"]) for item in saved] == [(f"{source} story", source, PUBLISHED) for source in FEEDS]
    first = saved[0]
    assert first["link"] == "https://venturebeat.com/venturebeat-main/a-story" and first["source_category"] == "general"
    assert first["summary"] == "A plain summary." and first["platform"] == "venturebeat" and saved[-1]["source_category"] == "mobile_tech"
    dated = list((root / "data" / "news").glob("venturebeat_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert (root / "data" / "news" / "venturebeat_latest.csv").is_file()


def test_one_feed_failing_is_logged_and_the_others_are_saved(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Five feeds read, one down: a run that reads something is saved and ends well, as before."""
    dead = etl.RSS_FEEDS["venturebeat_security"]
    client = _serve(monkeypatch, **{dead: requests.ConnectionError("network down")})
    caplog.set_level(logging.ERROR, logger="VentureBeatETL")

    etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    assert "Could not fetch or parse feed from venturebeat_security: ConnectionError" in caplog.text  # the type of the error, never its message (T-397)
    assert [item["source"] for item in _saved(root)] == [source for source in FEEDS if source != "venturebeat_security"]


def test_the_feeds_are_read_with_requests_and_the_browser_user_agent(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One request per feed, through ``requests``, with a browser's User-Agent and the timeout of the module (T-381 (27)).

    ``cloudscraper`` read the six feeds until 2026-12-05 and the gaming feed, behind Cloudflare, answered 403 to it in most
    runs. A plain request with this User-Agent got the same feed. It stays: the project's own agent got 429 on each of the
    six feeds on 2026-12-06 (T-406).
    """
    client = _serve(monkeypatch)

    etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    assert client.headers == [{"User-Agent": SCRAPER_DEFAULT_USER_AGENT}] * len(FEEDS)


def test_a_refused_feed_is_asked_once_and_the_others_are_saved(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The gaming feed answers 403: it is not asked again in the run, the line says the type of the error, and the five others are saved.

    A refusal is left alone until the next cycle: the site answers 429 to a burst of requests, so asking again at once
    would cost the run the feeds that come next.
    """
    gaming = etl.RSS_FEEDS["venturebeat_gaming"]
    client = _serve(monkeypatch, **{gaming: _Response(b"", status=403)})
    caplog.set_level(logging.ERROR, logger="VentureBeatETL")

    etl.main()

    assert client.asked == [etl.RSS_FEEDS[source] for source in FEEDS]  # the refused feed once, like the others
    assert "Could not fetch or parse feed from venturebeat_gaming: HTTPError" in caplog.text  # the type of the error: the message says the status (T-397)
    assert [item["source"] for item in _saved(root)] == [source for source in FEEDS if source != "venturebeat_gaming"]


def test_a_pause_separates_two_feeds(root: Path, monkeypatch: pytest.MonkeyPatch, pauses: list[float]) -> None:
    """The site answers 429 to a burst of requests from one address: a second between two feeds, and none after the last."""
    _serve(monkeypatch)

    etl.main()

    assert pauses == [etl.FEED_PAUSE_SECONDS] * (len(FEEDS) - 1)


TUESDAY, WEDNESDAY, THURSDAY = "Tue, 02 Dec 2026 10:00:00 +0000", "Wed, 02 Dec 2026 10:00:00 +0000", "Thu, 03 Dec 2026 10:00:00 +0000"


def _dated_feed(*items: tuple[str, str]) -> bytes:
    """The main feed holding one entry per ``(title, pubDate)`` given."""
    entries = "".join(
        f"""  <item>
    <title>{title}</title>
    <link>https://venturebeat.com/main/{title}</link>
    <guid isPermaLink="false">https://venturebeat.com/main/{title}</guid>
    <pubDate>{pubdate}</pubDate>
  </item>
"""
        for title, pubdate in items
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>VentureBeat main</title>
{entries}</channel>
</rss>
""".encode()


def test_an_entry_dated_on_a_tuesday_or_a_thursday_gets_the_published_of_its_wednesday_sibling(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The test that sends a date to the ISO branch was ``"T" in published_raw``, true for ``Tue`` and ``Thu`` too: an RSS date of those two days failed there and stayed raw, with a warning per entry."""
    main = etl.RSS_FEEDS["venturebeat_main"]
    _serve(monkeypatch, **{main: _dated_feed(("tuesday", TUESDAY), ("wednesday", WEDNESDAY), ("thursday", THURSDAY), ("wednesday-3", "Wed, 03 Dec 2026 10:00:00 +0000"))})
    caplog.set_level(logging.WARNING, logger="VentureBeatETL")

    etl.main()

    published = {item["title"]: item["published"] for item in _saved(root) if item["source"] == "venturebeat_main"}
    assert published["tuesday"] == published["wednesday"] == "2026-12-02T10:00:00+00:00"
    assert published["thursday"] == published["wednesday-3"] == "2026-12-03T10:00:00+00:00"
    assert "Could not parse publication date" not in caplog.text  # nothing stays raw, so no entry is warned about


@pytest.mark.parametrize("pubdate", ["2026-12-02T10:00:00+00:00", "2026-12-02T10:00:00-05:00"])
def test_an_iso_dated_entry_keeps_its_value(root: Path, monkeypatch: pytest.MonkeyPatch, pubdate: str) -> None:
    """A date the feed gives in ISO 8601 with an offset keeps its value, by either half of the test that sends it to the ISO branch."""
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("iso", pubdate))})

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "venturebeat_main"]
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
        (dated, *_) = [path for path in previous.parent.iterdir() if path.name.startswith("venturebeat_2") and path.suffix == ".json"]
        assert [item["source"] for item in json.loads(dated.read_text(encoding="utf-8"))] == FEEDS  # written whole first
    assert not list(previous.parent.glob("*.tmp"))  # the temporary file goes with the failure


def test_an_iso_date_ending_in_z_gives_the_published_of_its_offset_spelling(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A date in ISO 8601 ending in ``Z`` is the same instant as its ``+00:00`` spelling, and it gives the same ``published``.

    The ``Z`` case the ISO branch carried was never reached by such a date: ``Z`` is not an offset, so the date takes the third branch, where
    ``fromisoformat`` reads the ``Z`` itself (Python 3.11+). The case is gone; the instant stays (T-381).
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("zulu", "2026-12-02T10:00:00Z"), ("offset", "2026-12-02T10:00:00+00:00"))})

    etl.main()

    published = {item["title"]: item["published"] for item in _saved(root) if item["source"] == "venturebeat_main"}
    assert published["zulu"] == published["offset"] == "2026-12-02T10:00:00+00:00"


def test_a_date_that_takes_the_iso_branch_and_cannot_be_read_there_stays_raw(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The only strings that reached the dead ``Z`` case were dates that could not be read anyway: they stay as the feed gave them, with a warning per entry."""
    malformed = "2026-12-02T10:00:00-0Z"  # the test of the ISO branch sees a "T" and an offset; fromisoformat does not read that offset
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("malformed", malformed))})
    caplog.set_level(logging.WARNING, logger="VentureBeatETL")

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "venturebeat_main"]
    assert entry["published"] == malformed
    assert f"Could not parse publication date '{malformed}' for entry 'malformed' from venturebeat_main" in caplog.text


def test_the_line_of_a_date_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the date. It names its type: the message quotes the text the feed wrote (T-397)."""

    def unreadable(*_: object) -> str:
        raise ValueError(MARK)

    monkeypatch.setattr(etl, "published_date", unreadable)
    _serve(monkeypatch)
    caplog.set_level(logging.WARNING, logger="VentureBeatETL")

    etl.main()

    warnings = [record.getMessage() for record in caplog.records if record.name == "VentureBeatETL" and record.levelname == "WARNING"]
    assert warnings == [f"Could not parse publication date 'Fri, 28 Aug 2026 06:15:13 -0400' for entry '{source} story' from {source}: ValueError. Using raw value." for source in FEEDS]
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == "VentureBeatETL")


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
    """The shapes of ``pubDate`` and the ``published`` each gives (T-381, T-390), through the one date function of the family (T-392).

    The feeds date most of their entries ``GMT``. A date that names UTC (``GMT``, ``UT``) leaves with the ``+00:00`` it
    means: ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``, which stayed raw with
    a warning per entry. Every reader takes a stamp without a zone as UTC, so no entry moved: only the text says the zone
    now, in the file and in the CSV export of the News tab, which writes the value in its date column.

    A Unix time was read with the clock of the machine and written without its zone: one hour off once every reader took
    the stamp as UTC, on a machine that is not on UTC.

    A date that stays raw is the one ``strptime`` cannot read, and it is warned about.
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("dated", pubdate))})
    caplog.set_level(logging.WARNING, logger="VentureBeatETL")

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "venturebeat_main"]
    assert entry["published"] == stamp
    assert ("Could not parse publication date" in caplog.text) == (stamp == pubdate)  # said for the raw date alone


TEN_GMT, HALF_PAST_NINE = "Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 09:30:00 +0000"


def test_an_entry_dated_gmt_is_the_newer_one_whatever_the_zone_of_the_machine(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry the feed dated ``GMT`` at ten is newer than one dated with an offset at half past nine, for every reader (T-390).

    The search service used to read the stamp of the first one, ``10:00:00`` without a zone, as the local time of the
    process: in the container it was the entry of nine, and ranked after the other. The freshness watcher, which dates
    this file by its newest entry, read it as UTC already.
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("dated half past nine", HALF_PAST_NINE), ("dated ten", TEN_GMT))})

    etl.main()

    path = root / "data" / "news" / "venturebeat_latest.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert {item["title"]: item["published"] for item in saved if item["source"] == "venturebeat_main"} == {"dated half past nine": "2026-12-05T09:30:00+00:00", "dated ten": "2026-12-05T10:00:00+00:00"}
    assert newest_item_epoch(path, "published") == datetime(2026, 12, 5, 10, 0, tzinfo=UTC).timestamp()

    monkeypatch.setattr(datetime_utils, "datetime", madrid_clock(datetime(2026, 12, 6, 12, 0, tzinfo=UTC)))
    results = ContentSearchIndex(data_dir=root / "data").search("dated")

    assert [result["title"] for result in results] == ["dated ten", "dated half past nine"]


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The feed keeps being named by its source, as before, and the run ends as it ended: a feed that did not parse is read all the same.
MADE_UP = "https://example.invalid/feeds/venturebeat/{}.xml"  # made up: the address the error of the parser quotes below, by source; no site answers it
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
