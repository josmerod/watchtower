"""VentureBeat: a run that reads nothing ends with an error and keeps the previous file (the rule of T-362 and T-363).

The six category feeds are combined into one output, so a failed request of ONE feed is logged as before and the others
are saved. Until now a run in which every feed failed, or gave no entry, saved nothing and exited 0: the cycle said
``SUCCESS``, and nothing said the source was dead until its file was a day old.

A second defect, found by the agents of that PR: the test that sends a date to the ISO branch was ``"T" in published_raw``,
true for ``Tue`` and ``Thu`` too. An RSS date of those two days took that branch, failed there and stayed raw, with a warning
per entry, while its siblings got an ISO date.

No test reaches the network: the scraper ``cloudscraper.create_scraper()`` hands back is replaced. No test reads or
writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import cloudscraper
import pytest
import requests

from src.etl.news import news_get_venturebeat as etl

PUBLISHED = "2026-08-28T06:15:13-04:00"
NO_ENTRIES = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>VentureBeat</title>
</channel>
</rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'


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
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


class _Scraper:
    """What ``cloudscraper.create_scraper()`` hands back: ``get`` answers every address with its own entry, except those told."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.timeouts: list = []

    def get(self, url: str, timeout=None) -> _Response:
        self.asked.append(url)
        self.timeouts.append(timeout)
        answer = self.answers.get(url, ONE_ENTRY_EACH[url])
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)


def _serve(monkeypatch: pytest.MonkeyPatch, **answers) -> _Scraper:
    """``answers`` maps an address to feed bytes or to an error to raise."""
    scraper = _Scraper(answers)
    monkeypatch.setattr(cloudscraper, "create_scraper", lambda *args, **kwargs: scraper)
    return scraper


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
    """Every feed refuses the connection: nothing was read, so the run ends with an error."""
    scraper = _serve(monkeypatch, **{url: requests.ConnectionError("network down") for url in etl.RSS_FEEDS.values()})
    caplog.set_level(logging.ERROR, logger="VentureBeatETL")

    with pytest.raises(RuntimeError, match="VentureBeat ETL read nothing"):
        etl.main()

    assert scraper.asked == [etl.RSS_FEEDS[source] for source in FEEDS]  # every feed once: one failure is logged and skipped, as before
    assert caplog.text.count("Could not fetch or parse feed from") == len(FEEDS)  # said for each feed, as before
    _kept(previous)


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(root: Path, monkeypatch: pytest.MonkeyPatch, previous: Path) -> None:
    scraper = _serve(monkeypatch, **dict.fromkeys(etl.RSS_FEEDS.values(), NO_ENTRIES))

    with pytest.raises(RuntimeError, match="VentureBeat ETL read nothing"):
        etl.main()

    assert scraper.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    _kept(previous)


def test_a_feed_with_one_entry_is_saved_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One entry per feed: the output holds the six, each under its own feed."""
    scraper = _serve(monkeypatch)

    etl.main()

    assert scraper.asked == [etl.RSS_FEEDS[source] for source in FEEDS] and scraper.timeouts == [30] * len(FEEDS)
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
    scraper = _serve(monkeypatch, **{dead: requests.ConnectionError("network down")})
    caplog.set_level(logging.ERROR, logger="VentureBeatETL")

    etl.main()

    assert scraper.asked == [etl.RSS_FEEDS[source] for source in FEEDS]
    assert "Could not fetch or parse feed from venturebeat_security: network down" in caplog.text
    assert [item["source"] for item in _saved(root)] == [source for source in FEEDS if source != "venturebeat_security"]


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

    monkeypatch.setattr(etl.json, "dump", dump)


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


SHAPES = [  # (the pubDate on the wire, the "published" it gives today)
    ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # a numeric offset: kept
    ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00"),  # a named zone: parsed, without its offset
    ("Sat, 05 Dec 2026 10:00:00 UT", "Sat, 05 Dec 2026 10:00:00 UT"),  # a zone strptime does not know: the raw value
    ("2026-12-05T10:00:00Z", "2026-12-05T10:00:00+00:00"),  # ISO 8601
]


@pytest.mark.parametrize("pubdate, stamp", SHAPES, ids=["numeric offset", "GMT", "UT", "ISO"])
def test_a_date_keeps_the_stamp_of_today_while_the_zone_stays_lost(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pubdate: str, stamp: str) -> None:
    """The four shapes of ``pubDate`` and the ``published`` each gives today (T-381).

    The feeds date most of their entries ``GMT``. Giving those dates their ``+00:00``, which the entries dated with a numeric
    offset already carry, would change what two readers return. The search service (``src/services/content_search.py``,
    ``_sortable_date``) calls ``timestamp()`` on the parsed stamp, which takes one without offset as the local time of the
    process (``Europe/Madrid`` in the container): an entry dated ``GMT`` would move one hour forward (two in summer) against
    an entry dated with an offset in the order of its answers, and the ``published`` string of each answer would change. The
    CSV export of the News tab writes the raw value in its date column. The loader (the News tab and the API through it) and
    the freshness watcher take a stamp without offset as UTC and would show the same time.

    A date that stays raw is the one ``strptime`` cannot read, and it is warned about.
    """
    _serve(monkeypatch, **{etl.RSS_FEEDS["venturebeat_main"]: _dated_feed(("dated", pubdate))})
    caplog.set_level(logging.WARNING, logger="VentureBeatETL")

    etl.main()

    (entry,) = [item for item in _saved(root) if item["source"] == "venturebeat_main"]
    assert entry["published"] == stamp
    assert ("Could not parse publication date" in caplog.text) == (stamp == pubdate)  # said for the raw date alone
