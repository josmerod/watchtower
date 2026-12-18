"""Lemmy: a run that reads nothing fails and keeps the previous file (the T-362 / T-363 rule); one failed community still saves the other.

Two community feeds are merged into one file. A failed community was logged and skipped, as it still is; but when every community
had failed or come back empty, ``main()`` logged a warning and returned: the cycle printed ``SUCCESS`` while nothing was written,
and nothing said the source was dead until its file was a day old.

Now the run fails only when no community could be read: with nothing to save it ends with a ``RuntimeError``. One failed
community is still only logged, and the other is saved, as before.

Since T-519 a community that gives nothing, because its request failed or because it answered with no post, keeps in the file
the posts it had in the previous one, sorted in by their date: until then they went out of it until the community answered
again, and an answer with no post left not even a line.

The tests never touch the network (``requests.get`` is faked) and never read or write a real ``data/``: the project root is
``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import feedparser
import pytest
import requests
import tenacity

from src.etl.news import news_get_lemmy as etl
from src.exceptions.etl import ETLError
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

REFUSED = requests.ConnectionError("the Lemmy feed: connection refused")
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A community</title><link>https://example.test</link><description>Posts of the community</description></channel></rss>
"""
ONE_ENTRY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>A community</title><link>https://example.test</link><description>Posts of the community</description>
<item>
    <title>A post of COMMUNITY</title>
    <link>https://example.test/COMMUNITY/1</link>
    <guid>https://example.test/COMMUNITY/1</guid>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>A self-hosted wiki to try this week.</description>
</item>
</channel></rss>
"""
PREVIOUS = b'[{"title": "yesterday"}]'


class _Response:
    """What ``requests.get`` answers: the bytes of one feed."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retries of the fetch do not wait: the shared policy pauses about 1, 2 and 4 s between attempts."""
    monkeypatch.setattr(etl.fetch_lemmy.retry, "wait", tenacity.wait_none())


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _answer(monkeypatch: pytest.MonkeyPatch, **answers: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer each community as given by its name (the bytes of a feed, or the error to raise); return the URLs asked, in order."""
    by_url = {etl.FEEDS[community]: answer for community, answer in answers.items()}
    calls: list[str] = []

    def fake_get(url: str, **kwargs: object) -> _Response:
        calls.append(url)
        answer = by_url[url]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


def _one_entry(community: str) -> bytes:
    return ONE_ENTRY_FEED.replace(b"COMMUNITY", community.encode("ascii"))


def _previous(root: Path) -> Path:
    """The file of the last good run, as production has it before a failed one."""
    path = root / "data" / "news" / "lemmy_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _saved(root: Path) -> list[dict[str, object]]:
    return json.loads((root / "data" / "news" / "lemmy_latest.json").read_text(encoding="utf-8"))


def test_a_failed_request_of_every_community_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, requests.ConnectionError(MARK)))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())  # each community once: the failures are logged inside the fetch, so nothing propagates to retry
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert lines == [f"Could not fetch the Lemmy {community} feed: ConnectionError" for community in etl.FEEDS] + ["Lemmy ETL failed: RuntimeError"]  # the type of the error: its message quotes the address (T-397)
    assert not any(MARK in record.getMessage() for record in caplog.records if record.name == etl.logger.name)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["lemmy_latest.json"]  # no timestamped copy of a failure


def test_feeds_without_entries_in_every_community_fail_the_run_and_keep_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    previous = _previous(root)
    calls = _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert calls == list(etl.FEEDS.values())
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == ["lemmy_latest.json"]


def test_one_failed_community_costs_only_that_community(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    failed, *others = etl.FEEDS
    calls = _answer(monkeypatch, **{community: _one_entry(community) for community in others}, **{failed: requests.ConnectionError(MARK)})

    etl.main()

    assert calls == list(etl.FEEDS.values())  # the failed community is asked once: the error is logged, not propagated
    assert [(entry["community"], entry["title"]) for entry in _saved(root)] == [(community, f"A post of {community}") for community in others]
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert f"Could not fetch the Lemmy {failed} feed: ConnectionError" in lines  # the type of the error, never its message (T-397); the other community is saved, as before


def test_a_feed_with_one_entry_in_every_community_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    calls = _answer(monkeypatch, **{community: _one_entry(community) for community in etl.FEEDS})

    etl.main()

    assert calls == list(etl.FEEDS.values())
    saved = _saved(root)
    assert [(entry["community"], entry["link"], entry["source"]) for entry in saved] == [(community, f"https://example.test/{community}/1", "lemmy") for community in etl.FEEDS]
    assert [entry["summary"] for entry in saved] == ["A self-hosted wiki to try this week."] * len(etl.FEEDS)
    assert {entry["published"] for entry in saved} == {"2026-12-05T10:00:00+00:00"}
    dated = list((root / "data" / "news").glob("lemmy_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved


# --- The zone of a date that names UTC (T-390) ---

# How a community dates ten o'clock in UTC by the name of the zone. ``strptime`` read ``GMT`` through ``%Z``, which drops the zone, and did not know ``UT``.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _dated_feed(community: str, dated_ten: str) -> bytes:
    """The feed of ``community`` with two posts: one dated half past nine by its offset, and one dated ten as ``dated_ten`` writes the zone."""
    items = ""
    for title, number, pubdate in (("Dated half past nine", 1, "Sat, 05 Dec 2026 09:30:00 +0000"), ("Dated ten", 2, dated_ten)):
        items += f"<item><title>{title}</title><link>https://example.test/{community}/{number}</link><guid>https://example.test/{community}/{number}</guid><pubDate>{pubdate}</pubDate></item>"
    head, _, rest = _one_entry(community).partition(b"<item>")
    _, _, tail = rest.partition(b"</item>")
    return head + items.encode("ascii") + tail


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, root: Path, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """A post the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and for a reader (T-390).

    ``GMT`` gave a stamp without its zone, and ``UT`` stayed as the feed wrote it. The API and the radar tab read a stamp without a zone as UTC (T-390), and
    cannot read the other one at all: that post sorted last. The file keeps the order of the module, which is the one of the dates feedparser read itself.
    """
    community, *others = etl.FEEDS
    _answer(monkeypatch, **{community: _dated_feed(community, dated_ten)}, **dict.fromkeys(others, EMPTY_FEED))
    monkeypatch.setattr(etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the run

    etl.main()

    saved = _saved(root)
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the reader
    assert [entry["title"] for entry in sorted(saved, key=lambda entry: datetime_utils.sortable_date(entry["published"]), reverse=True)] == ["Dated ten", "Dated half past nine"]
    assert [(entry["title"], entry["published"]) for entry in saved] == [("Dated ten", "2026-12-05T10:00:00+00:00"), ("Dated half past nine", "2026-12-05T09:30:00+00:00")]


# --- A feed is named by its community, never by its address (T-446) ---

MADE_UP = "https://example.invalid/feeds/{community}.xml"  # made up: the two feeds are put under it below; no site answers it
TRUNCATED = ONE_ENTRY_FEED.partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _warnings_of_a_feed_that_did_not_parse(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, body: bytes, lost: Exception | None) -> str:
    """Both feeds under made-up addresses, the first one answering ``body``; ``lost`` stands in for the error of the parser when it is given.

    Return what the logger of the module wrote at WARNING.
    """
    community, *others = etl.FEEDS
    for name in etl.FEEDS:
        monkeypatch.setitem(etl.FEEDS, name, MADE_UP.format(community=name))
    _answer(monkeypatch, **{name: _one_entry(name) for name in others}, **{community: body})
    real_parse = feedparser.parse

    def parse(document: bytes) -> Any:
        if lost is not None and document == body:
            return SimpleNamespace(bozo=1, bozo_exception=lost, entries=[])
        return real_parse(document)

    monkeypatch.setattr(etl.feedparser, "parse", parse)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert [(entry["community"], entry["title"]) for entry in etl.fetch_lemmy()] == [(name, f"A post of {name}") for name in others]  # the other community is read, as before
    return "\n".join(record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING)


def test_the_line_of_a_feed_that_did_not_parse_names_the_community_and_the_class_of_an_error_whose_message_quotes_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-446: the line interpolated the address of the feed and the exception of the parser as text. It names the community, as the lines beside it do, and
    says the error the way T-410 says a local one: its class, and its message only when it quotes no address."""
    community, *_ = etl.FEEDS
    address = MADE_UP.format(community=community)

    written = _warnings_of_a_feed_that_did_not_parse(monkeypatch, caplog, b"<rss", ValueError(f"could not parse {address}"))

    assert written == f"Feed parse warning for the Lemmy {community} feed: ValueError"
    assert "example.invalid" not in caplog.text


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    community, *_ = etl.FEEDS

    written = _warnings_of_a_feed_that_did_not_parse(monkeypatch, caplog, TRUNCATED, None)

    assert written.startswith(f"Feed parse warning for the Lemmy {community} feed: SAXParseException: ")
    assert "example.invalid" not in caplog.text


# ---- T-519: the posts of a community that gave nothing stay in the file, whether it could not be read or answered with no post ----

QUIET, ANSWERING = etl.FEEDS  # the community that gives nothing in these runs, and the one that answers
FOLDER = Path("data") / "news"
DAY = "2026-12-05T10:00:00+00:00"  # the date of the post the answering community answers with
NEWER_DAY, OLDER_DAY = "2026-12-05T12:00:00+00:00", "2026-11-01T10:00:00+00:00"  # a kept post newer than it, and an older one
DOWN = requests.ConnectionError("the wire was cut")
GIVES_NOTHING = [(DOWN, "the feed could not be read in this run"), (EMPTY_FEED, "the feed gave no entry in this run")]  # the two ways a community gives nothing, and the words that end its warning
KEPT_TITLES = ["Kept, newer than the post of the run", "Kept, older", "Kept, without a date"]


def _post(community: str, title: str, published: str, number: int = 1) -> dict[str, object]:
    """A post as the module writes it (``test_a_feed_with_one_entry_in_every_community_is_saved_as_before`` pins the shape)."""
    link = f"https://example.test/{community}/{number}"
    return {"source": "lemmy", "source_category": "self_hosting", "community": community, "title": title, "link": link, "published": published, "summary": "A summary", "author": "", "guid": link, "fetched_at": "2026-12-05T18:06:00+00:00", "platform": "lemmy.world", "content_type": "forum_post", "language": "en", "region": "global"}


# What a run before left where both communities answered: three posts of the quiet community (one newer than the post of the runs here, an older one,
# one without a date) and a post of the other.
EVERY_COMMUNITY = [_post(QUIET, "Kept, newer than the post of the run", NEWER_DAY), _post(ANSWERING, "Of the run before", OLDER_DAY), _post(QUIET, "Kept, older", OLDER_DAY, 2), _post(QUIET, "Kept, without a date", "", 3)]


def _write_previous(root: Path, entries: list[dict[str, object]] | bytes) -> bytes:
    """The ``latest`` file of the run before. Returns its bytes: a run that fails must leave them as they are."""
    path = _previous(root)
    path.write_bytes(entries if isinstance(entries, bytes) else json.dumps(entries, indent=2, ensure_ascii=False).encode("utf-8"))
    return path.read_bytes()


def _lines(caplog: pytest.LogCaptureFixture, level: str, start: str = "") -> list[str]:
    """The lines of the module's logger at ``level`` that begin with ``start``."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelname == level and record.getMessage().startswith(start)]


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no post"])
def test_a_community_that_gives_nothing_keeps_its_posts_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, gives: Any, ending: str) -> None:
    """T-519. Until it, the run wrote the posts of the other community alone, ended well, and the posts of that community were gone from the file until
    it answered again; an answer with no post left not even a line. They are kept now, as the previous file holds them, sorted in among the posts of
    the run: the file goes newest first, as every run, and a post without a date sorts last. What the other community answered replaces its own. One
    warning names the community and the count; no warning and no error names an address."""
    previous = _write_previous(root, EVERY_COMMUNITY)
    calls = _answer(monkeypatch, **{ANSWERING: _one_entry(ANSWERING), QUIET: gives})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = _saved(root)
    assert [entry["title"] for entry in saved] == [*KEPT_TITLES[:1], f"A post of {ANSWERING}", *KEPT_TITLES[1:]]
    assert [entry for entry in saved if entry["community"] == QUIET] == [entry for entry in EVERY_COMMUNITY if entry["community"] == QUIET]  # as they were, dates and all
    latest = root / FOLDER / etl.LATEST_FILE
    assert latest.read_bytes() != previous
    (dated,) = [path for path in latest.parent.iterdir() if path.name != etl.LATEST_FILE]
    assert dated.read_bytes() == latest.read_bytes()  # the dated copy of the run holds them too
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept 3 entries of {QUIET} from the previous file: {ending}"]
    assert _lines(caplog, "ERROR") == ([f"Could not fetch the Lemmy {QUIET} feed: ConnectionError"] if gives is DOWN else [])  # the line that says the feed failed, as it was; an answer with no post is no failed request
    assert calls == list(etl.FEEDS.values())  # each community asked once: the failure is logged inside the fetch, so nothing propagates to retry
    assert not any("http" in record.getMessage() for record in caplog.records if record.levelname in ("WARNING", "ERROR"))


@pytest.mark.parametrize(("gives", "ending"), GIVES_NOTHING, ids=["cannot be read", "answers with no post"])
def test_a_first_run_with_a_community_that_gives_nothing_writes_what_it_read_and_says_it(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, gives: Any, ending: str) -> None:
    """No previous file: there is nothing to keep. The run ends well with what it read, and the warning says that nothing was kept, why the community
    gave nothing, and that the previous file held none of its entries (T-438)."""
    _answer(monkeypatch, **{ANSWERING: _one_entry(ANSWERING), QUIET: gives})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    assert [entry["title"] for entry in _saved(root)] == [f"A post of {ANSWERING}"]
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept nothing of {QUIET} from the previous file: {ending}, and the file held none of its entries"]


def test_a_run_where_every_community_answers_writes_what_it_read_and_carries_nothing_of_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The previous file holds an older post of each community and three more of one: the file of the run is what the communities answered, each post
    once, in the order of the dates feedparser read itself, and no line speaks of kept posts."""
    _write_previous(root, EVERY_COMMUNITY)
    _answer(monkeypatch, **{community: _dated_feed(community, "Sat, 05 Dec 2026 10:00:00 GMT") for community in etl.FEEDS})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = _saved(root)
    assert [(entry["community"], entry["title"]) for entry in saved] == [(community, title) for title in ("Dated ten", "Dated half past nine") for community in etl.FEEDS]
    assert _lines(caplog, "WARNING") == []


def test_a_kept_post_that_the_other_community_gives_again_is_left_out(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A story cross-posted to both communities is kept once, as in every run: the copy of the run stays, the kept one goes, and the count of the
    warning is of what stayed. Until T-519 the kept posts were not there to begin with; a kept copy beside the copy of the run would show the story
    twice."""
    _write_previous(root, [_post(QUIET, "Kept, cross-posted since", DAY), _post(QUIET, "Kept, only here", OLDER_DAY, 2)])
    cross_posted = _one_entry(ANSWERING).replace(f"https://example.test/{ANSWERING}/1".encode("ascii"), f"https://example.test/{QUIET}/1".encode("ascii"))
    _answer(monkeypatch, **{ANSWERING: cross_posted, QUIET: DOWN})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.main()

    saved = _saved(root)
    assert [(entry["community"], entry["title"]) for entry in saved] == [(ANSWERING, f"A post of {ANSWERING}"), (QUIET, "Kept, only here")]
    assert _lines(caplog, "WARNING", "Kept ") == [f"Kept 1 entry of {QUIET} from the previous file: the feed could not be read in this run; another feed gives again 1 entry of them"]


def _many(community: str, count: int) -> bytes:
    """The feed of ``community`` with ``count`` posts, a minute apart on the day of the run."""
    items = "".join(
        f"<item><title>Post {number}</title><link>https://example.test/{community}/{number}</link><guid>https://example.test/{community}/{number}</guid><pubDate>Sat, 05 Dec 2026 10:{number:02d}:00 +0000</pubDate></item>"
        for number in range(count)
    )
    head, _, rest = _one_entry(community).partition(b"<item>")
    _, _, tail = rest.partition(b"</item>")
    return head + items.encode("ascii") + tail


def test_the_cap_of_the_run_does_not_cut_the_posts_kept_of_a_community_that_gives_nothing(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``MAX_ITEMS`` caps what a run reads, as before. The posts kept of a community that gives nothing come after the cap, as in Self-Hosted (T-413):
    the file can pass it while that community is down. It does not grow from run to run: a community that gives nothing adds nothing of its own."""
    kept_posts = [_post(QUIET, f"Kept, {number}", OLDER_DAY, number) for number in range(1, 16)]
    _write_previous(root, kept_posts)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    for _ in range(2):
        _answer(monkeypatch, **{ANSWERING: _many(ANSWERING, etl.MAX_ITEMS_PER_FEED), QUIET: DOWN})

        etl.main()

        saved = _saved(root)
        assert len(saved) == etl.MAX_ITEMS_PER_FEED + len(kept_posts) > etl.MAX_ITEMS
        assert [entry["title"] for entry in saved] == [f"Post {number}" for number in reversed(range(etl.MAX_ITEMS_PER_FEED))] + [post["title"] for post in kept_posts]
        assert [entry for entry in saved if entry["community"] == QUIET] == kept_posts  # as they were, dates and all


def test_a_run_where_no_community_gives_a_post_fails_and_the_previous_file_stays(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What was read alone decides whether the run fails. The previous file holds posts of both communities, enough to write a file from: they are not
    written as a run of their own, and no line says that posts were kept."""
    previous = _write_previous(root, EVERY_COMMUNITY)
    _answer(monkeypatch, **dict.fromkeys(etl.FEEDS, EMPTY_FEED))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.main()

    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() == previous
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # no dated copy of a failure
    assert _lines(caplog, "WARNING", "Kept ") == []


DAMAGED = [  # a file of the run before that cannot be read whole, and how the line of the reading says it
    pytest.param(b'[{"title": "half of a post"', "JSONDecodeError:", id="not-JSON"),  # the file of a write that failed, or of a restore cut short
    pytest.param(b'{"entries": []}', "ValueError: the file holds no list of entries", id="not-a-list"),  # JSON, and not the shape of the file
    pytest.param(b'[{"community": "selfhosted", "title": "Kept"}, "a line of text"]', "ValueError: the file holds no list of entries", id="a-record-of-another-kind"),
]


@pytest.mark.parametrize(("previous", "how"), DAMAGED)
def test_a_previous_file_that_cannot_be_read_whole_ends_the_run_with_error_and_leaves_every_file_as_it_is(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, previous: bytes, how: str) -> None:
    """T-496. The previous file is read to keep posts from it: one that is there and cannot be read whole ends the run with ``ETLError`` before anything
    is written. The helper says how in one line at ERROR, the wrapper of the script says the type and raises it, and the file stays as it is."""
    was = _write_previous(root, previous)
    _answer(monkeypatch, **{ANSWERING: _one_entry(ANSWERING), QUIET: DOWN})
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError):
        etl.main()

    said, closed = _lines(caplog, "ERROR")[-2:]
    assert said.startswith(f"The file of the run before could not be read whole ({how}") and said.endswith("): the run ends here and leaves the file as it is")
    assert closed == "Lemmy ETL failed: ETLError"  # the type of the error alone
    assert _lines(caplog, "WARNING", "Kept ") == []  # no community says that nothing was kept: the reading ended first
    assert (root / FOLDER / etl.LATEST_FILE).read_bytes() == was == previous
    assert [path.name for path in (root / FOLDER).iterdir()] == [etl.LATEST_FILE]  # nothing written next to it either
