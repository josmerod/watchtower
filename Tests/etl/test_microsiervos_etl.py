"""Microsiervos ETL: a failed request fails the run; an empty answer is still an empty run.

A request that failed was logged and replaced by an empty list, so the base class counted the run as empty (T-214): the cycle said ``SUCCESS`` for two more cycles and only the third in a row failed. The error of the request reaches the class now, which tries ``extract`` four times, records the failure in the circuit breaker and raises ``ETLError`` in that same cycle. A feed that answers with no post is an empty run as before: that is the rule of T-214 and it is right.

No test touches the network: the session the ETL asks is faked. None reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py`` gives every ETL test.
"""

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime

import feedparser
import pytest
import requests

from src.etl.base import ETLError
from src.etl.news import microsiervos_etl
from src.etl.news.microsiervos_etl import MicrosiervosETL, RSS_URL
from src.services.content_search import ContentSearchIndex
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

LATEST = "microsiervos_latest.json"
PREVIOUS = b'[{"title": "the post of yesterday"}]'


def _feed(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; no item gives a feed without posts."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


ONE_POST = "<item><title>One post</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate><description><p>A summary</p></description></item>"


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


class _Session:
    """Answers every request alike, or raises; counts the requests."""

    def __init__(self, answer: bytes | Exception) -> None:
        self.answer = answer
        self.requests = 0
        self.closed = False

    def get(self, url: str, timeout: int) -> _Response:
        assert url == RSS_URL and timeout == 30
        self.requests += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Response(self.answer)

    def close(self) -> None:
        self.closed = True


def _etl(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception) -> tuple[MicrosiervosETL, _Session]:
    """An instance on the isolated root that asks ``answer`` through a faked session, with no pause between the retries of the class."""
    etl = MicrosiervosETL()
    etl.retry_delay = 0  # the class waits 5, 10 and 20 s between its attempts in production; nothing here
    monkeypatch.setattr(etl.proxy_manager, "proxies", [])  # so http_session hands out the session it keeps
    session = _Session(answer)
    etl._http_session = session
    return etl, session


def _summary(etl: MicrosiervosETL) -> dict:
    """The summary of the last run, where the base class writes it."""
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the module's logger wrote. The lines of the base class are ``src/etl/base.py``'s: another logger."""
    return [record.getMessage() for record in caplog.records if record.name == microsiervos_etl.logger.name]


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    etl, session = _etl(monkeypatch, requests.exceptions.ConnectionError(MARK))
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.ERROR, logger=microsiervos_etl.logger.name)

    with pytest.raises(ETLError, match="ETL process 'microsiervos' failed"):  # the message of the error raised is the base class's (src/etl/base.py)
        etl.run()

    assert session.requests == 4  # extract is tried 1 + max_retries (3) times by the class; the module retries nothing of its own
    assert [line for line in _lines(caplog) if line.startswith("Failed to fetch feed: ")] == ["Failed to fetch feed: ConnectionError"] * 4  # the type of the error alone (T-397), once per attempt
    assert not any(MARK in line for line in _lines(caplog))
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.glob("microsiervos_2*.json")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1
    assert session.closed is True


def test_the_line_of_an_entry_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """An entry the reader cannot process is left out, as before. The line that says so interpolated the error."""

    def lost(text: object) -> str:
        raise TypeError(MARK)

    etl, _ = _etl(monkeypatch, _feed(ONE_POST))
    monkeypatch.setattr(microsiervos_etl, "html_to_text", lost)
    caplog.set_level(logging.ERROR, logger=microsiervos_etl.logger.name)

    assert etl.extract() == []

    assert _lines(caplog) == ["Error processing entry One post: TypeError"]


def test_a_feed_without_posts_is_an_empty_run_not_a_failure(monkeypatch: pytest.MonkeyPatch):
    etl, session = _etl(monkeypatch, _feed())

    metrics = etl.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert session.requests == 1  # the feed answered: nothing to retry
    assert metrics.is_successful is False
    summary = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert etl.circuit_breaker.state.failure_count == 0


def test_a_feed_with_posts_is_saved_as_before(monkeypatch: pytest.MonkeyPatch):
    etl, session = _etl(monkeypatch, _feed(ONE_POST))

    metrics = etl.run()

    assert metrics.is_successful is True
    summary = _summary(etl)
    assert (summary["status"], summary["records_extracted"], summary["records_loaded"]) == ("ok", 1, 1)
    (post,) = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert post == {
        "source": "microsiervos",
        "id": "https://example.com/one",
        "title": "One post",
        "url": "https://example.com/one",
        "published_at": "2026-12-04T10:00:00+00:00",
        "description": "A summary",
        "author": "Microsiervos",
        "tags": [],
    }
    dated = [path for path in etl.output_dir.glob("microsiervos_2*.json")]
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == [post]  # the dated copy of the run


def test_the_latest_file_is_written_whole_as_the_helper_writes_it(monkeypatch: pytest.MonkeyPatch):
    """The latest file, the one the News tab reads, was written onto the previous one with ``write_text`` (T-391); it goes through
    ``write_json_whole`` now: UTF-8, and the characters outside ASCII kept as they are."""
    etl, _ = _etl(monkeypatch, _feed(ONE_POST.replace("One post", "Una niña — café")))

    etl.run()

    text = (etl.output_dir / LATEST).read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False) and "ñ" in text and "\\u" not in text


def test_a_latest_file_whose_dump_fails_halfway_keeps_the_previous_one(monkeypatch: pytest.MonkeyPatch):
    """The disk gets full once the start of the text is out: the latest file is the previous one, whole, and no temporary file stays.

    The dated copy that ``SimpleETL.load`` writes first is not this module's (``src/etl/base.py``): it goes through the same
    helper, so the disk here gets full under the latest file alone.
    """
    etl, _ = _etl(monkeypatch, _feed(ONE_POST))
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    real_dump, dumps = json.dump, []

    def dump(data: object, file: object, **kwargs: object) -> None:
        dumps.append(file)
        if len(dumps) == 1:  # the dated copy of the base class
            real_dump(data, file, **kwargs)
            return
        file.write("[{")  # type: ignore[attr-defined]
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(json, "dump", dump)
    with pytest.raises(OSError, match="No space left"):
        etl.load(etl.extract())

    assert len(dumps) == 2  # the dated copy went through, and the disk got full under the latest file
    assert previous.read_bytes() == PREVIOUS
    assert not list(etl.output_dir.glob("*.tmp"))


# --- The zone of a date that names UTC (T-390) ---

# How the feed dates ten o'clock in UTC by the name of the zone. ``GMT`` went through ``%Z`` and came out with its zone by the ``replace`` that follows; ``UT``
# and ``Z`` stayed as the feed wrote them.
TEN_UTC = [pytest.param("Sat, 05 Dec 2026 10:00:00 GMT", id="GMT"), pytest.param("Sat, 05 Dec 2026 10:00:00 UT", id="UT")]
CLOCKS = [pytest.param(madrid_clock, id="madrid"), pytest.param(utc_clock, id="utc")]  # the zone of the machine: the container's, and the runner of CI's
THE_DAY_AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _post(title: str, slug: str, pubdate: str) -> str:
    return (
        f'<item><title>{title}</title><link>https://example.test/{slug}</link><guid isPermaLink="false">https://example.test/{slug}</guid>'
        f"<pubDate>{pubdate}</pubDate><description><p>A summary</p></description></item>"
    )


def _dated_feed(dated_ten: str) -> bytes:
    """The feed with two posts: one dated half past nine by its offset, and one dated ten as ``dated_ten`` writes the zone."""
    return _feed(_post("Dated half past nine", "half-past-nine", "Sat, 05 Dec 2026 09:30:00 +0000"), _post("Dated ten", "ten", dated_ten))


@pytest.mark.parametrize("clock", CLOCKS)
@pytest.mark.parametrize("dated_ten", TEN_UTC)
def test_an_entry_dated_gmt_or_ut_keeps_its_zone_and_is_the_newer_one_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, clock: Callable[[datetime], type[datetime]], dated_ten: str) -> None:
    """A post the feed dated ten in UTC by the name of the zone is newer than one dated with an offset at half past nine, in its stamp and in a search (T-390).

    ``UT`` stayed as the feed wrote it, and the search service cannot read it at all: that post ranked last. ``GMT`` came out with its zone by the ``replace`` that
    followed ``%Z``, and reads the same now.
    """
    etl, _ = _etl(monkeypatch, _dated_feed(dated_ten))
    monkeypatch.setattr(microsiervos_etl, "datetime", clock(THE_DAY_AFTER))  # the clock of the reader of the feed

    etl.load(etl.extract())

    saved = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    monkeypatch.setattr(datetime_utils, "datetime", clock(THE_DAY_AFTER))  # the clock of the search service
    assert [result["title"] for result in ContentSearchIndex(data_dir=etl.data_dir.parent).search("dated")] == ["Dated ten", "Dated half past nine"]
    assert [(post["title"], post["published_at"]) for post in saved] == [("Dated half past nine", "2026-12-05T09:30:00+00:00"), ("Dated ten", "2026-12-05T10:00:00+00:00")]


# --- The error of the parser is said as T-410 says an error, never as it is (T-465) ---
# The warning of a feed that did not parse interpolated the exception of the parser as text. Its message can carry the address of the feed, and
# with it what the address carries. The line says now what error_text keeps of the error: its class, and its message only when it quotes no
# address. The line names no feed, as before, and the run ends as it ended.
MADE_UP = "https://example.invalid/feeds/microsiervos/feed.xml"  # made up: the address the error of the parser quotes below; no site answers it
TRUNCATED = _feed(ONE_POST).partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _parser_that_stops_with(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    """The parser reads each feed for real and hands it back as one it stopped on, with ``lost`` as its error, as feedparser does when its
    strict parser gives up."""
    real_parse = feedparser.parse

    def parse(body: bytes) -> feedparser.FeedParserDict:
        parsed = real_parse(body)
        parsed["bozo"] = 1
        parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(microsiervos_etl.feedparser, "parse", parse)


def test_the_line_of_a_feed_that_did_not_parse_says_the_class_of_an_error_whose_message_quotes_an_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-465: the line interpolated the exception of the parser as text. It says the error the way T-410 says one: its class, and its message
    only when it quotes no address. The posts are returned, as before."""
    _parser_that_stops_with(monkeypatch, ValueError(f"could not parse {MADE_UP}"))
    etl, _ = _etl(monkeypatch, _feed(ONE_POST))
    caplog.set_level(logging.WARNING, logger=microsiervos_etl.logger.name)

    assert [post["title"] for post in etl.extract()] == ["One post"]  # the post is returned, as before

    assert _lines(caplog) == ["Error parsing feed: ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    etl, _ = _etl(monkeypatch, TRUNCATED)
    caplog.set_level(logging.WARNING, logger=microsiervos_etl.logger.name)

    assert etl.extract() == []  # nothing was read of it, as before

    (line, *others) = _lines(caplog)
    assert not others and line.startswith("Error parsing feed: SAXParseException: ")
    assert "example.invalid" not in caplog.text
