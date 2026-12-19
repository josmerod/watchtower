"""The helpers the news feeds share (``src/etl/news/_feed.py``): the date of an entry, how an answer is told from a feed, and what a run keeps from the previous file for a feed that gave nothing.

No test reaches the network: an answer is built here as ``requests`` would hand it back. No test reads or writes the real ``data/``: the previous file is a file of ``tmp_path``.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
import feedparser.http
import pytest

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import _feed
from src.etl.news import news_get_gooddevs, news_get_kdnuggets, news_get_thenewstack
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.utils.datetime_utils import zone_name_as_offset

RFC = "%a, %d %b %Y %H:%M:%S %z"
FEED = "https://www.example.com/feed"
RSS = {"Content-Type": "application/rss+xml; charset=utf-8"}
HTML = {"Content-Type": "text/html; charset=utf-8"}
CLOUDFLARE = {"cf-mitigated": "challenge", "Content-Type": "text/html"}

# A legitimate feed whose first entry is titled like Cloudflare's interstitial. Until T-392 the modules of the family
# refused any answer whose first 4,000 bytes held "<title>Just a moment": this feed was never read.
JUST_A_MOMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Notes of a quiet week</title><link>https://www.example.com/</link><description>news</description>
<item><title>Just a moment of quiet among the headlines</title><link>https://www.example.com/a/quiet-moment/</link><pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>A story</title><link>https://www.example.com/a/story/</link><pubDate>Fri, 04 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""
FIRST = ("Just a moment of quiet among the headlines", "https://www.example.com/a/quiet-moment/", "Sat, 05 Dec 2026 10:00:00 GMT")

TEN_UTC = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


def test_a_date_that_names_utc_is_written_with_its_offset():
    """``GMT``, ``UT``, ``UTC`` and ``Z`` at the end of a date are the offset ``+00:00``, in any case and with or without a space before.

    Only the name is replaced: the rest of the date stays as the feed wrote it, space included. The helper lives in ``src/utils/datetime_utils.py`` since T-482, with the table of the zone names; ``Tests/unit/test_zone_names.py`` reads the table.
    """
    for text in ("Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 10:00:00 UT", "Sat, 05 Dec 2026 10:00:00 UTC ", "Sat, 05 Dec 2026 10:00:00 gmt"):
        assert zone_name_as_offset(text) == "Sat, 05 Dec 2026 10:00:00 +00:00", text
    assert zone_name_as_offset("Sat, 05 Dec 2026 10:00:00Z") == "Sat, 05 Dec 2026 10:00:00+00:00"
    assert zone_name_as_offset("2026-12-05T10:00:00Z") == "2026-12-05T10:00:00+00:00"


def test_the_offset_is_one_strptime_reads_with_the_zone_it_names():
    """The point of it: ``%z`` reads the date and keeps its zone, where ``%Z`` read ``GMT`` without it and ``UT`` not at all."""
    for text in ("Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 10:00:00 UT"):
        assert datetime.strptime(zone_name_as_offset(text), RFC).isoformat() == "2026-12-05T10:00:00+00:00", text


def test_a_date_that_names_no_zone_of_the_table_is_untouched():
    """The offset of another zone, a zone name that is not in the table and a word that only ends like one stay as they are."""
    for text in ("Sat, 05 Dec 2026 10:00:00 -0500", "2026-12-05T10:00:00+00:00", "2026-12-05T10:00:00-05:00", "Sat, 05 Dec 2026 10:00:00 EST", "Sat, 05 Dec 2026 10:00:00 XX", "Sat, 05 Dec 2026 10:00:00 CUT", "2026-12-05T10:00:00", "", "GMT+1"):
        assert zone_name_as_offset(text) == text, text


SHAPES = [  # (the date on the wire, the stamp it gives; ``None`` when it cannot be read and the caller keeps the raw value)
    ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # an RSS date with a numeric offset: kept
    ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00+00:00"),  # a named zone: the offset it names (T-390)
    ("Sat, 05 Dec 2026 10:00:00 UT", "2026-12-05T10:00:00+00:00"),  # a zone strptime does not know: UTC all the same
    ("Sat, 05 Dec 2026 10:00:00 CET", "2026-12-05T10:00:00+01:00"),  # a zone of Europe: its offset, on every machine (T-482)
    ("Sun, 05 Jul 2026 10:00:00 CEST", "2026-07-05T10:00:00+02:00"),  # and in summer, two
    ("Sat, 05 Dec 2026 10:00:00 EST", None),  # a zone name with more than one meaning: not read here
    ("Sat, 05 Dec 2026 10:00:00 XX", None),  # a zone nobody reads
    ("2026-12-05T10:00:00Z", "2026-12-05T10:00:00+00:00"),  # ISO 8601
    ("2026-12-05T10:00:00-05:00", "2026-12-05T10:00:00-05:00"),
    ("2026-12-05T10:00:00", "2026-12-05T10:00:00"),  # ISO 8601 without a zone: as it is; every reader takes it as UTC
    ("2026-12-05T10:00:00-0Z", None),  # takes the ISO branch and cannot be read there
    (str(int(TEN_UTC.timestamp())), "2026-12-05T10:00:00+00:00"),  # a Unix time: the instant it names, in UTC
    ("1e400", None),  # a number no date can hold: the one a Unix time gives when it is out of range
    ("yesterday", None),
    ("", None),
]


@pytest.mark.parametrize("date_text, stamp", SHAPES, ids=["numeric offset", "GMT", "UT", "CET", "CEST", "EST", "unknown zone", "ISO", "ISO with another offset", "ISO without a zone", "malformed ISO", "Unix time", "out of range", "a word", "empty"])
def test_a_date_gives_its_stamp(date_text: str, stamp: str | None) -> None:
    """The one date block of TechCrunch and VentureBeat (T-392): what each shape of ``pubDate`` gives.

    A Unix time was read with the clock of the machine and written without its zone: one hour off once every reader took
    the stamp as UTC, on a machine that is not on UTC. It is the instant it names now, with its zone.
    """
    if stamp is None:
        # what the two modules catch to keep the raw value with a warning; which of the four depends on the platform for the
        # number no date can hold
        with pytest.raises((ValueError, OverflowError, OSError)):
            _feed.published_date(date_text)
        return
    assert _feed.published_date(date_text) == stamp


def test_a_date_that_is_not_text_cannot_be_read():
    with pytest.raises(TypeError):
        _feed.published_date(None)  # type: ignore[arg-type]


class _Answer:
    """What ``requests.get`` hands back: a status, the document in bytes, the headers of the answer and the address asked."""

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None, url: str = FEED) -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else RSS
        self.url = url


# A web page where the feed was expected. Its title is whatever it is: no title is read.
PAGE = b"<html><head><title>A page, not a feed</title></head><body><p>Nothing to read here.</p></body></html>"
ATOM = {"Content-Type": "application/atom+xml; charset=utf-8"}
ANSWERS = [  # (status, headers, body: what ``refusal`` answers, the cause and whether another attempt may get the feed, or nothing)
    (403, CLOUDFLARE, JUST_A_MOMENT, ("HTTP 403, Cloudflare challenge", False)),  # Cloudflare's header on a 4xx: the body is a feed here, and it changes nothing
    (503, CLOUDFLARE, b"", ("HTTP 503, Cloudflare challenge", False)),  # on a 5xx, which the status alone would have tried again
    (429, CLOUDFLARE, b"", ("HTTP 429, Cloudflare challenge", False)),  # on a rate limit, the same
    (200, HTML, PAGE, ("HTTP 200, Cloudflare challenge", False)),  # a 2xx that says it is an HTML page and holds no entry: the feed answered nothing
    (403, HTML, PAGE, ("HTTP 403", False)),  # an error page without the header is its status, and nothing more
    (500, HTML, PAGE, ("HTTP 500", True)),
    (429, HTML, PAGE, ("HTTP 429, rate limited", True)),
    (200, ATOM, JUST_A_MOMENT, None),  # a feed
    (200, {"content-type": "TEXT/HTML; charset=iso-8859-1"}, PAGE, ("HTTP 200, Cloudflare challenge", False)),  # as any server may write the type
    (304, HTML, PAGE, None),  # a final 3xx may still be the feed (T-399)
    (200, HTML, JUST_A_MOMENT, None),  # a feed a server labelled as a page: what the parser reads as a feed is one
    (200, RSS | {"cf-mitigated": "challenge"}, JUST_A_MOMENT, None),  # the header of a challenge counts on an error status alone: a 2xx that is a feed is read
]


@pytest.mark.parametrize("status, headers, body, expected", ANSWERS, ids=["403 with the header", "503 with the header", "429 with the header", "200 HTML page", "403 HTML page", "500 HTML page", "429 HTML page", "200 Atom", "200 HTML as written", "304 HTML", "200 HTML feed", "200 feed with the header"])
def test_a_challenge_page_is_known_by_its_status_and_its_headers(status: int, headers: dict[str, str], body: bytes, expected: tuple[str, bool] | None) -> None:
    """The title of the body plays no part (T-392): only the status and the headers are read, and a page is told from a feed by
    whether the parser finds an entry in it. A challenge is never tried again: no attempt gets a plain client past it."""
    assert _feed.refusal(_Answer(body, status, headers)) == expected


def test_no_title_makes_a_feed_a_challenge_page() -> None:
    """The first entry of this feed is titled like Cloudflare's interstitial, and the feed is read: title, link and date."""
    answer = _Answer(JUST_A_MOMENT)

    assert _feed.refusal(answer) is None
    (first, *_) = _feed.parse(answer).entries
    assert (first.title, first.link, first.published) == FIRST


def test_the_host_is_what_a_failure_names() -> None:
    """A failed request names the server, never the address."""
    assert _feed.host(FEED) == "www.example.com"
    assert _feed.host("not an address") == "?"


def test_the_document_is_read_with_what_the_answer_says_of_it() -> None:
    """As when feedparser makes the request itself: the headers of the answer settle the character set, and where the document came
    from completes a relative link. Given the bytes alone, feedparser leaves the link as it is."""
    document = '<?xml version="1.0"?><rss version="2.0"><channel><title>Noticias</title><link>/</link><item><title>Café y niña</title><link>/a/story/</link></item></channel></rss>'.encode("utf-8")

    (entry,) = _feed.parse(_Answer(document, headers=RSS)).entries

    assert (entry.title, entry.link) == ("Café y niña", "https://www.example.com/a/story/")


def test_the_request_carries_the_user_agent_of_watchtower() -> None:
    """T-396: the descriptive user agent of T-336, and the other headers as feedparser made them while it fetched the feeds itself.

    ``HEADERS`` carried the user agent of ``feedparser`` until now, left so that the answer would not change in the change
    that made ``requests`` ask (T-374). Every module of the family sends these headers: the test of each reads them on its request.
    """
    assert _feed.HEADERS == {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
    assert WATCHTOWER_USER_AGENT.startswith("Watchtower/") and "https://github.com/josmerod/watchtower" in WATCHTOWER_USER_AGENT
    for module in (news_get_kdnuggets, news_get_thenewstack):
        assert module.HEADERS is _feed.HEADERS


def test_good_devs_keeps_the_user_agent_of_feedparser() -> None:
    """T-396: a feed that is never asked to try another agent stays as it was.

    One of the addresses of Good Devs is the user's to answer for (T-384), so the reader is not run to compare agents: it asks
    under ``FEEDPARSER_HEADERS``, as production has always read it. KDnuggets and The New Stack refused the agent of the scrapers
    on 2026-12-06 (403 each) and answered to the name of Watchtower as they had answered to the one of feedparser.
    """
    assert _feed.FEEDPARSER_HEADERS == _feed.HEADERS | {"User-Agent": feedparser.USER_AGENT}
    assert _feed.FEEDPARSER_HEADERS["User-Agent"] == feedparser.USER_AGENT != WATCHTOWER_USER_AGENT
    assert news_get_gooddevs.HEADERS is _feed.FEEDPARSER_HEADERS


# ---- What a run keeps of a feed that gave nothing (T-413, T-438) ----

LOG = logging.getLogger("news_feed.test.kept")  # a logger of the test: the helper writes through the logger it is given

THE_ETLS = {  # the two ETLs that keep what a feed had in the previous file, by the word they give one record: the plural they give more, and the words of their lines
    "entry": {"records": "entries", "why": "the feed could not be read in this run"},
    "episode": {"records": "episodes", "why": "the feed gave no episode in this run"},
}

HOW_MANY = [  # how many records of the feed the previous file holds, and the warning that says what was kept of it
    (1, "Kept 1 {record} of A feed from the previous file: {why}"),
    (2, "Kept 2 {records} of A feed from the previous file: {why}"),
    (0, "Kept nothing of A feed from the previous file: {why}, and the file held none of its {records}"),
]


def _record(feed: str, number: int) -> dict[str, Any]:
    """A record of a previous file: the helper reads of it the field that names its feed, here under both names the two ETLs give it."""
    return {"title": f"{number} of {feed}", "source": feed, "platform": feed, "published": "Fri, 04 Dec 2026 09:00:00 GMT", "published_at": "Fri, 04 Dec 2026 09:00:00 GMT"}


def _previous_file(tmp_path: Path, content: bytes | object) -> Path:
    """The previous file under ``tmp_path``: the bytes given, or ``content`` as JSON."""
    path = tmp_path / "previous.json"
    path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode("utf-8"))
    return path


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines the helper wrote through the logger of the test."""
    return [record.getMessage() for record in caplog.records if record.name == LOG.name]


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as refused:
        json.loads(text)
    return str(refused.value)


def _keep(missing: dict[str, str], path: Path, record: str, caplog: pytest.LogCaptureFixture) -> dict[str, list[dict[str, Any]]]:
    """Call the helper as the ETL that says ``record`` calls it, and keep every line it writes."""
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        return _feed.kept_of_missing_feeds(missing, path, by="source", record=record, records=THE_ETLS[record]["records"], logger=LOG)


def test_the_previous_file_is_not_read_while_no_feed_is_missing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Nothing missing: nothing is kept, and the file is not opened. A folder stands for it: opened, it would fail, and the reading would end with an error."""
    assert _keep({}, tmp_path, "episode", caplog) == {}
    assert _lines(caplog) == []


def test_each_missing_feed_gets_what_the_previous_file_holds_of_it_as_it_is_there(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The records of each feed of ``missing`` as the file holds them, dates and all. They come back by feed, in the order of ``missing``, each feed of it with
    its key, and one warning per feed says what was kept and why the feed gave nothing."""
    holds = [_record("A feed", 1), _record("Another feed", 1), _record("A feed", 2)]

    kept = _keep({"A feed": "why it gave nothing", "Another feed": "why it gave nothing too", "A feed never seen": "why"}, _previous_file(tmp_path, holds), "episode", caplog)

    assert kept == {"A feed": [holds[0], holds[2]], "Another feed": [holds[1]], "A feed never seen": []}
    assert _lines(caplog) == [
        "Kept 2 episodes of A feed from the previous file: why it gave nothing",
        "Kept 1 episode of Another feed from the previous file: why it gave nothing too",
        "Kept nothing of A feed never seen from the previous file: why, and the file held none of its episodes",
    ]


@pytest.mark.parametrize("record", sorted(THE_ETLS))
def test_a_previous_file_that_holds_a_record_of_another_kind_among_the_rest_ends_the_reading(tmp_path: Path, caplog: pytest.LogCaptureFixture, record: str) -> None:
    """T-496. A list with a string among its records is not the file an ETL of this project writes. Until 2026-12-09 such an entry gave nothing and the rest was read."""
    words = THE_ETLS[record]
    held = json.dumps([_record("A feed", 1), "a line of text", None, 3, _record("A feed", 2)]).encode("utf-8")
    path = _previous_file(tmp_path, held)

    with pytest.raises(ETLError) as caught:
        _keep({"A feed": words["why"]}, path, record, caplog)

    reason = f"The file of the run before could not be read whole (ValueError: the file holds no list of {words['records']}): the run ends here and leaves the file as it is"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert _lines(caplog) == [reason]  # one line at ERROR, and no feed says that nothing was kept
    assert path.read_bytes() == held


@pytest.mark.parametrize("record", sorted(THE_ETLS))
@pytest.mark.parametrize(("held", "line"), HOW_MANY, ids=["one record", "two records", "no record of the feed"])
def test_the_line_of_a_feed_says_one_of_two_things(tmp_path: Path, caplog: pytest.LogCaptureFixture, record: str, held: int, line: str) -> None:
    """How many were kept and why the feed gave nothing, when the previous file holds some of it; and when it holds none, that nothing was kept and that the file held
    none of it. Until T-438 the second case was written like the first, with a count of zero (T-438). The file holds records of another feed here: they are not kept."""
    words = THE_ETLS[record]
    path = _previous_file(tmp_path, [_record("Another feed", number) for number in (1, 2)] + [_record("A feed", number) for number in range(1, held + 1)])

    kept = _keep({"A feed": words["why"]}, path, record, caplog)

    assert kept == {"A feed": [_record("A feed", number) for number in range(1, held + 1)]}
    assert _lines(caplog) == [line.format(record=record, records=words["records"], why=words["why"])]


@pytest.mark.parametrize("record", sorted(THE_ETLS))
def test_with_no_previous_file_nothing_is_kept_and_the_line_says_that_there_was_nothing_to_keep(tmp_path: Path, caplog: pytest.LogCaptureFixture, record: str) -> None:
    """The first run, or a file gone. The one warning is the one that says that nothing was kept: nothing says that a file could not be read."""
    words = THE_ETLS[record]

    kept = _keep({"A feed": words["why"]}, tmp_path / "previous.json", record, caplog)

    assert kept == {"A feed": []}
    assert _lines(caplog) == [f"Kept nothing of A feed from the previous file: {words['why']}, and the file held none of its {words['records']}"]


@pytest.mark.parametrize("record", sorted(THE_ETLS))
@pytest.mark.parametrize("cut", [b'[{"title": "half of a'], ids=["not JSON"])
def test_a_previous_file_that_cannot_be_read_ends_the_reading_with_an_error_before_any_feed_is_answered(tmp_path: Path, caplog: pytest.LogCaptureFixture, record: str, cut: bytes) -> None:
    """T-496. The file of the run before is cut where a run died while writing, or holds JSON that is no list of records. Until 2026-12-09 it gave nothing, a
    warning said so, and the run went on: the records a feed had in the file were left out of the next one until the feed gave some again. The reading ends
    with ``ETLError``: one line at ERROR says how, no feed says that nothing was kept, and the file stays as it is."""
    words = THE_ETLS[record]
    for held, how in ((cut, f"JSONDecodeError: {_what_the_decoder_says(cut.decode('utf-8'))}"), (json.dumps({"records": []}).encode("utf-8"), f"ValueError: the file holds no list of {words['records']}")):
        path = _previous_file(tmp_path, held)
        caplog.clear()

        with pytest.raises(ETLError) as caught:
            _keep({"A feed": words["why"]}, path, record, caplog)

        reason = f"The file of the run before could not be read whole ({how}): the run ends here and leaves the file as it is"
        assert error_text(caught.value) == f"ETLError: {reason}"
        assert _lines(caplog) == [reason]
        assert path.read_bytes() == held


# ---- T-519: the readers that merge feeds outside ``news`` keep through the helper too: a file that keeps its records under a key, a feed that
# the file names otherwise, a record the run gives again through another feed, the error of a class of the base class, and the place of each feed ----

ENVELOPE = {"generated_at": "2026-12-18T10:00:00+00:00", "items": [_record("A feed", 1), _record("Another feed", 1), _record("A feed", 2)], "stack_matches": []}  # the file of the security feed


def test_the_records_are_read_from_under_the_key_the_file_keeps_them_under(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The security feed writes an envelope: its records are under ``items``, and the rest of the envelope is not looked at."""
    path = _previous_file(tmp_path, ENVELOPE)
    caplog.set_level(logging.WARNING, logger=LOG.name)

    kept = _feed.kept_of_missing_feeds({"A feed": "why"}, path, by="source", record="item", records="items", logger=LOG, under="items")

    assert kept == {"A feed": [ENVELOPE["items"][0], ENVELOPE["items"][2]]}
    assert _lines(caplog) == ["Kept 2 items of A feed from the previous file: why"]


NOT_UNDER_THE_KEY = [
    pytest.param(json.dumps(ENVELOPE["items"]).encode("utf-8"), id="a-list"),
    pytest.param(b'{"items": {}}', id="no-list-under-the-key"),
    pytest.param(b'{"generated_at": "2026-12-18T10:00:00+00:00"}', id="nothing-under-the-key"),
    pytest.param(json.dumps({"items": [_record("A feed", 1), "a string of another kind"]}).encode("utf-8"), id="a-record-of-another-kind"),
]


@pytest.mark.parametrize("held", NOT_UNDER_THE_KEY)
def test_a_file_whose_records_are_not_a_list_under_the_key_ends_the_reading(tmp_path: Path, caplog: pytest.LogCaptureFixture, held: bytes) -> None:
    """T-496, for a file with a key: its records are read from under it whole, or the reading ends with the error before anything is written."""
    path = _previous_file(tmp_path, held)
    caplog.set_level(logging.WARNING, logger=LOG.name)

    with pytest.raises(ETLError) as caught:
        _feed.kept_of_missing_feeds({"A feed": "why"}, path, by="source", record="item", records="items", logger=LOG, under="items")

    reason = "The file of the run before could not be read whole (ValueError: the file holds no list of items): the run ends here and leaves the file as it is"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert _lines(caplog) == [reason]  # no feed says that nothing was kept: the reading ended first
    assert path.read_bytes() == held


def test_with_no_file_and_a_key_nothing_is_kept_and_the_line_says_that_there_was_nothing_to_keep(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=LOG.name)
    kept = _feed.kept_of_missing_feeds({"A feed": "why"}, tmp_path / "previous.json", by="source", record="item", records="items", logger=LOG, under="items")

    assert kept == {"A feed": []}
    assert _lines(caplog) == ["Kept nothing of A feed from the previous file: why, and the file held none of its items"]


def test_a_feed_that_the_file_names_by_its_address_is_named_by_its_host_in_its_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A feed of the RSS feeds ETL configured without a name names itself in the file by its address. Its warning names it as the other lines
    of its ETL do: by its host (T-397)."""
    address = "https://gamma.example.com/feed"  # made up: no site answers it
    its = _record(f"RSS ({address})", 1)
    path = _previous_file(tmp_path, [its, _record("Another feed", 1)])
    caplog.set_level(logging.WARNING, logger=LOG.name)

    kept = _feed.kept_of_missing_feeds({f"RSS ({address})": "why", "Another feed": "why too"}, path, by="source", record="entry", records="entries", logger=LOG, named={f"RSS ({address})": "gamma.example.com"})

    assert kept == {f"RSS ({address})": [its], "Another feed": [_record("Another feed", 1)]}
    assert _lines(caplog) == ["Kept 1 entry of gamma.example.com from the previous file: why", "Kept 1 entry of Another feed from the previous file: why too"]
    assert address not in caplog.text and "https://" not in caplog.text and "/feed" not in caplog.text


def test_the_error_of_the_reading_carries_the_etl_and_the_stage_a_class_of_the_base_class_asks_for(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The ETLs of the base class read in ``load``: their error says so, as the one of every other reader of the class."""
    path = _previous_file(tmp_path, b'[{"title": "half of a')
    caplog.set_level(logging.WARNING, logger=LOG.name)

    with pytest.raises(ETLError) as caught:
        _feed.kept_of_missing_feeds({"A feed": "why"}, path, by="source", record="entry", records="entries", logger=LOG, etl_name="one_etl", phase="load")

    assert caught.value.context == {"etl_name": "one_etl", "phase": "load"}


def test_each_feed_stands_in_its_place_among_the_feeds() -> None:
    """A file that goes by feed keeps its order when a feed gave nothing: the records the previous file holds of it take the place its own would.
    A feed of the order that is in neither goes unmentioned, a feed that gave nothing and of which nothing was kept adds no record, and a feed
    that is not in the order goes last. The order may be walked once only: the readers hand a generator."""
    read = [_record("Beta", 1), _record("Beta", 2), _record("Gamma", 1)]
    kept = {"Alpha": [_record("Alpha", 1)], "Delta": [], "Elsewhere": [_record("Elsewhere", 1)]}

    placed = _feed.each_feed_in_its_place(read, kept, iter(["Alpha", "Beta", "Gamma", "Delta"]), "source")

    assert placed == [_record("Alpha", 1), _record("Beta", 1), _record("Beta", 2), _record("Gamma", 1), _record("Elsewhere", 1)]


def test_a_record_that_the_run_gives_again_through_another_feed_is_left_out_and_not_counted(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Lemmy and TLDR merge feeds that can give the same story. With ``drop`` the copy the previous file holds is left out, and the count of the
    line is of what stays: a feed that keeps one of its records says one, and how many the run gives again; a feed whose every record the run
    gives again says that nothing was kept for that reason, never that the file held none."""
    def linked(feed: str, number: int, story: str) -> dict[str, Any]:
        return {**_record(feed, number), "link": f"https://example.test/{story}"}  # the address is made up

    held = [linked("A feed", 1, "both"), linked("A feed", 2, "kept"), linked("Another feed", 1, "both"), linked("A third feed", 1, "s1"), linked("A third feed", 2, "s2"), linked("A third feed", 3, "kept")]
    path = _previous_file(tmp_path, held)
    given_again = {"https://example.test/both", "https://example.test/s1", "https://example.test/s2"}
    caplog.set_level(logging.WARNING, logger=LOG.name)

    left = _feed.kept_of_missing_feeds({"A feed": "why", "Another feed": "why too", "A third feed": "why as well"}, path, by="source", record="entry", records="entries", logger=LOG, drop=lambda entry: entry["link"] in given_again)

    assert left == {"A feed": [held[1]], "Another feed": [], "A third feed": [held[5]]}
    assert _lines(caplog) == [
        "Kept 1 entry of A feed from the previous file: why; another feed gives again 1 entry of them",
        "Kept nothing of Another feed from the previous file: why too, and another feed gives again what the file held of it",
        "Kept 1 entry of A third feed from the previous file: why as well; another feed gives again 2 entries of them",
    ]
