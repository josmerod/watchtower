"""The deals ETL names itself to the feeds and fails when one is refused (T-192).

IsThereAnyDeal answered 403 to the default Python client from 2026-07-22 on. The ETL swallowed it, logged
"completed successfully" and exited 0, so deals.json and bundles.json kept July data for four months while the
scheduler counted the script as a success. The giveaways feed had moved to another address meanwhile and was
written as an empty list every cycle, the same way. What T-192 left open: a feed answered with HTTP 200 and a
body that is not the feed (a maintenance page, nothing at all, a feed cut short) still went for "no giveaway
this week" and rewrote giveaways.json as empty. Fixtures only: the feeds are strings built here and every file
goes to tmp_path, never data/.
"""

import json
import logging
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.etl.games import games_get_deals as etl

_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _pub(moment: datetime) -> str:
    """An RFC-2822 date in English whatever the locale of the machine running the tests."""
    return f"{_DAYS[moment.weekday()]}, {moment.day:02d} {_MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M:%S} +0000"


def _rss(items: list[str]) -> bytes:
    head = '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>test</title><link>https://example.invalid/</link><description>test</description>'
    return (head + "".join(items) + "</channel></rss>").encode()


def _deal(title: str, price: str, discount: int, store: str, days_ago: int = 0) -> str:
    published = _pub(datetime.now(timezone.utc) - timedelta(days=days_ago))
    return (
        "<item>"
        f"<title>{title}</title><link>https://example.invalid/d/{title}</link><pubDate>{published}</pubDate>"
        f'<description><![CDATA[ <b>{price} €</b> (<i>-{discount}%</i>) on <a href="https://itad.link/x/" target="_blank">{store}</a><br /> ]]></description>'
        "</item>"
    )


def _bundle(title: str, tiers: list[tuple[str, str]], games: list[str], days_ago: int = 0) -> str:
    published = _pub(datetime.now(timezone.utc) - timedelta(days=days_ago))
    prices = "".join(f"<b>Tier {i + 1}</b><br /><div>Price: {price} €</div>" for i, (_tier, price) in enumerate(tiers))
    links = "".join(f'<a href="https://isthereanydeal.com/game/{game}/info/">{game}</a>' for game in games)
    return f"<item><title>{title}</title><link>https://example.invalid/b/{title}</link><pubDate>{published}</pubDate><description><![CDATA[ {prices}{links} ]]></description></item>"


def _giveaway(title: str, hours_left: float) -> str:
    """Shaped like the feed: the game, when it expires, then a bar and the store link."""
    now = datetime.now(timezone.utc)
    return (
        f"<item><title>{title}</title><link>https://example.invalid/g/{title}</link><pubDate>{_pub(now - timedelta(hours=1))}</pubDate>"
        f'<description><![CDATA[ <a href="https://isthereanydeal.com/game/{title}/info/">{title}</a><br /><br /> expires on {_pub(now + timedelta(hours=hours_left))} | <a href=https://example.invalid/x>go to giveaway</a> ]]></description></item>'
    )


LIVE = {
    etl.DEALS_RSS: _rss([_deal("Cheap", "0,47", 93, "Fanatical"), _deal("Pricey", "10,80", 6, "Steam")]),
    etl.BUNDLES_RSS: _rss([_bundle("Two tiers", [("one", "4,57"), ("two", "12,30")], ["Alpha", "Beta"])]),
    etl.GIVEAWAYS_RSS: _rss([_giveaway("Live one", 48), _giveaway("Gone one", -48)]),
}


@pytest.fixture
def feeds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A temp project root and a stand-in for the network: ``feeds.bodies`` is what each URL answers."""
    (tmp_path / "data" / "games").mkdir(parents=True)
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda dirs: None)
    calls: list[tuple[str, dict[str, str] | None]] = []
    state = {"bodies": dict(LIVE), "calls": calls, "refused": set(), "raising": {}}

    def fake_fetch(url: str, *, headers: dict[str, str] | None = None, **_kw) -> bytes:
        calls.append((url, headers))
        if url in state["raising"]:
            raise state["raising"][url]
        if url in state["refused"]:
            raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
        return state["bodies"][url]

    monkeypatch.setattr(etl, "fetch_with_retry", fake_fetch)
    return state


def _records(tmp_path: Path, name: str) -> list[dict]:
    return json.loads((tmp_path / "data" / "games" / f"{name}.json").read_text(encoding="utf-8"))


def test_every_feed_is_asked_for_with_the_project_name(feeds, tmp_path: Path) -> None:
    etl.main()

    assert [url for url, _headers in feeds["calls"]] == [etl.DEALS_RSS, etl.BUNDLES_RSS, etl.GIVEAWAYS_RSS]
    assert all((headers or {}).get("User-Agent", "").startswith("Watchtower/") for _url, headers in feeds["calls"])


def test_a_read_feed_rewrites_the_three_files(feeds, tmp_path: Path) -> None:
    etl.main()

    deals = _records(tmp_path, "deals")
    assert [(deal["title"], deal["price"], deal["discount"], deal["store"], deal["currency"]) for deal in deals] == [
        ("Cheap", 0.47, "-93%", "Fanatical", "EUR"),
        ("Pricey", 10.8, "-6%", "Steam", "EUR"),
    ]
    assert all(deal["published"].endswith("Z") for deal in deals)  # ISO in UTC: the form the dashboard dates

    bundles = _records(tmp_path, "bundles")
    assert [(bundle["title"], bundle["price"], bundle["games"], bundle["currency"]) for bundle in bundles] == [("Two tiers", 12.3, ["Alpha", "Beta"], "EUR")]

    assert [giveaway["title"] for giveaway in _records(tmp_path, "giveaways")] == ["Live one"]  # the expired one is skipped
    assert (tmp_path / "data" / "games" / "giveaways.csv").exists()
    assert not list((tmp_path / "data" / "games").glob("*.partial"))


def test_a_refused_feed_fails_the_run_and_keeps_the_previous_files(feeds, tmp_path: Path) -> None:
    games = tmp_path / "data" / "games"
    for name in ("deals", "bundles"):
        (games / f"{name}.json").write_text('[{"title": "the previous file"}]', encoding="utf-8")
    feeds["refused"] = set(LIVE)

    with pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1  # the scheduler counts a dead source as failed
    assert (games / "deals.json").read_text(encoding="utf-8") == '[{"title": "the previous file"}]'
    assert (games / "bundles.json").read_text(encoding="utf-8") == '[{"title": "the previous file"}]'
    assert not list(games.glob("*.partial"))


def test_one_refused_feed_fails_the_run_but_the_others_are_saved(feeds, tmp_path: Path) -> None:
    feeds["refused"] = {etl.BUNDLES_RSS}

    with pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert [deal["title"] for deal in _records(tmp_path, "deals")] == ["Cheap", "Pricey"]
    assert [giveaway["title"] for giveaway in _records(tmp_path, "giveaways")] == ["Live one"]


def test_a_deals_feed_with_no_deals_is_a_failed_run(feeds) -> None:
    feeds["bodies"][etl.DEALS_RSS] = _rss([])

    with pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1


def test_no_live_giveaway_is_not_a_failure(feeds, tmp_path: Path) -> None:
    feeds["bodies"][etl.GIVEAWAYS_RSS] = _rss([_giveaway("Gone one", -1)])

    etl.main()  # no SystemExit

    assert (tmp_path / "data" / "games" / "giveaways.json").read_text(encoding="utf-8") == "[]"


def test_a_giveaways_feed_without_entries_is_not_a_failure(feeds, tmp_path: Path) -> None:
    feeds["bodies"][etl.GIVEAWAYS_RSS] = _rss([])

    etl.main()  # no SystemExit

    assert (tmp_path / "data" / "games" / "giveaways.json").read_text(encoding="utf-8") == "[]"


# --- A feed answered with HTTP 200 that could not be read: a failed read, not a week without a giveaway ---
# What a site answers with 200 when the feed is gone or the request was not understood. feedparser raises for none
# of them: an HTML page is "bozo", an empty body and a well-formed XHTML page are not, and none is a feed.
NOT_THE_FEED = {
    "an HTML page": b"<!doctype html><html><head><title>Maintenance</title></head><body><p>Back soon</p><br></body></html>",
    "nothing at all": b"",
    "a JSON error": b'{"error":"SomethingElse"}',
    "a well-formed XHTML page": b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Home</title></head><body></body></html>',
    "plain text": b"Checking your browser...",
    "the feed cut before its first item": b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>test</title>',
}
PREVIOUS = b'[{"title": "the previous file"}]'


def _previous_file(games: Path, name: str) -> Path:
    """A file of the previous run; what is under the folder before the run is what must be under it after a failed one."""
    path = games / f"{name}.json"
    path.write_bytes(PREVIOUS)
    return path


def _names(games: Path) -> list[str]:
    """What is under data/games, to tell "nothing was written for giveaways" from "the two other feeds were saved"."""
    return sorted(entry.name for entry in games.iterdir())


@pytest.mark.parametrize("body", list(NOT_THE_FEED.values()), ids=NOT_THE_FEED.keys())
def test_a_giveaways_answer_that_is_not_the_feed_fails_the_run_and_keeps_the_previous_file(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, body: bytes) -> None:
    games = tmp_path / "data" / "games"
    previous = _previous_file(games, "giveaways")
    before = _names(games)
    feeds["bodies"][etl.GIVEAWAYS_RSS] = body

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1  # the scheduler counts an unreadable feed as failed
    assert "Giveaways RSS feed read nothing" in caplog.text
    assert previous.read_bytes() == PREVIOUS  # byte-identical
    # The two other feeds were read and saved; nothing was written for giveaways: no empty file, no csv, no .partial
    assert _names(games) == sorted(before + ["bundles.csv", "bundles.json", "deals.csv", "deals.json"])
    assert [deal["title"] for deal in _records(tmp_path, "deals")] == ["Cheap", "Pricey"]


def test_giveaways_that_none_could_be_read_fail_the_run_and_keep_the_previous_file(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The feed is whole but every entry raises while it is read: the shape the parser knows is gone."""
    games = tmp_path / "data" / "games"
    previous = _previous_file(games, "giveaways")
    feeds["bodies"][etl.GIVEAWAYS_RSS] = _rss(
        [
            "<item><title>No description</title><link>https://example.invalid/g/a</link><pubDate>Thu, 03 Dec 2026 10:00:00 +0000</pubDate></item>",
            "<item><title>Another date format</title><link>https://example.invalid/g/b</link><pubDate>2026-12-03</pubDate><description><![CDATA[ expires on 2026-12-05 | go ]]></description></item>",
        ]
    )

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert "Giveaways RSS feed read nothing: 2 of 2 giveaways could not be processed" in caplog.text
    assert previous.read_bytes() == PREVIOUS
    assert [deal["title"] for deal in _records(tmp_path, "deals")] == ["Cheap", "Pricey"]  # the other feeds were read and saved


def test_a_feed_cut_short_still_gives_the_giveaways_that_could_be_read(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A feed cut inside its second item: the first was read whole, so the run saves it and is not a failure."""
    feeds["bodies"][etl.GIVEAWAYS_RSS] = _rss([_giveaway("Live one", 48), _giveaway("Cut one", 48)])
    feeds["bodies"][etl.GIVEAWAYS_RSS] = feeds["bodies"][etl.GIVEAWAYS_RSS][: feeds["bodies"][etl.GIVEAWAYS_RSS].rindex(b"expires on")]

    with caplog.at_level(logging.WARNING):
        etl.main()  # no SystemExit

    assert "Giveaways RSS feed is malformed" in caplog.text
    assert "read nothing" not in caplog.text
    assert [giveaway["title"] for giveaway in _records(tmp_path, "giveaways")] == ["Live one"]


@pytest.mark.parametrize("name", ["deals", "bundles"])
@pytest.mark.parametrize("body", list(NOT_THE_FEED.values()), ids=NOT_THE_FEED.keys())
def test_a_deals_or_bundles_answer_that_is_not_the_feed_is_a_failed_run(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str, body: bytes) -> None:
    """The two other feeds fail that way already: an empty list is a failed run for them, never an empty file."""
    games = tmp_path / "data" / "games"
    previous = _previous_file(games, name)
    feeds["bodies"][getattr(etl, f"{name.upper()}_RSS")] = body

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert previous.read_bytes() == PREVIOUS
    assert f"{FEEDS[name]} RSS feed read nothing: the answer is not a whole feed {_feed_url(name)}; nothing was saved and the previous file is kept" in caplog.text


# --- What a deals or bundles run that read nothing says (T-381, item 11): the cause, in an ERROR line ---
# Both feeds ended every one of these runs with exit 1 and the same WARNING, "No deals were successfully processed.":
# the exit code said a feed failed and the line said nothing about which way.
FEEDS = {"deals": "Deals", "bundles": "Bundles"}  # the word each line of the module names its feed by
UNREADABLE = [  # two entries that each raise while they are read: no description, then a date in another format
    "<item><title>No description</title><link>https://example.invalid/x/a</link><pubDate>Thu, 03 Dec 2026 10:00:00 +0000</pubDate></item>",
    "<item><title>Another date format</title><link>https://example.invalid/x/b</link><pubDate>2026-12-03</pubDate><description><![CDATA[ <b>1,00 €</b> (<i>-10%</i>) on <a href=\"https://itad.link/x/\">Steam</a> ]]></description></item>",
]


def _feed_url(name: str) -> str:
    return getattr(etl, f"{name.upper()}_RSS")


@pytest.mark.parametrize("name", ["deals", "bundles"])
def test_a_whole_feed_with_no_entry_says_so_and_keeps_the_previous_file(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str) -> None:
    """The feed is whole and holds no item: a failed run for these two feeds, and the line says that."""
    previous = _previous_file(tmp_path / "data" / "games", name)
    feeds["bodies"][_feed_url(name)] = _rss([])

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert f"{FEEDS[name]} RSS feed holds no entry; nothing was saved and the previous file is kept" in caplog.text
    assert "were successfully processed" not in caplog.text  # the line that said nothing about which way it failed
    assert previous.read_bytes() == PREVIOUS


@pytest.mark.parametrize("name", ["deals", "bundles"])
def test_entries_that_none_could_be_read_fail_the_run_and_say_how_many(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str) -> None:
    """The feed is whole but every entry raises while it is read: the shape the parser knows is gone."""
    previous = _previous_file(tmp_path / "data" / "games", name)
    feeds["bodies"][_feed_url(name)] = _rss(UNREADABLE)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert f"{FEEDS[name]} RSS feed read nothing: 2 of 2 {name} could not be processed; nothing was saved and the previous file is kept" in caplog.text
    assert "were successfully processed" not in caplog.text
    assert previous.read_bytes() == PREVIOUS


@pytest.mark.parametrize(("name", "title"), [("deals", "Cheap"), ("bundles", "Two tiers")])
def test_an_entry_that_cannot_be_read_costs_that_entry_alone(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str, title: str) -> None:
    """One entry raises and the other is read: the run saves the one and is not a failure for the other."""
    good = _deal(title, "0,47", 93, "Fanatical") if name == "deals" else _bundle(title, [("one", "4,57")], ["Alpha"])
    feeds["bodies"][_feed_url(name)] = _rss([UNREADABLE[0], good])

    with caplog.at_level(logging.WARNING):
        etl.main()  # no SystemExit

    assert f"Error processing {name[:-1]} entry 'No description'" in caplog.text  # the entry that raised says so
    assert "read nothing" not in caplog.text
    assert [record["title"] for record in _records(tmp_path, name)] == [title]


# --- What a request that failed says (T-394, item 4): the type of the error and its status, never its message ---
# The three wrappers logged str(e), then its traceback. The message of the exception a request raises repeats an
# address: the one that was asked, or the one the site sent the request on to, and an address can carry a credential.
# The line names the feed, the type of the error and the HTTP status when there is one, and no address.
SAID_AS = {"deals": "deals RSS feed", "bundles": "bundles RSS feed", "giveaways": "giveaways RSS feed"}
ASKED = "https://example.invalid/asked"  # the address an exception of a request is raised with
LOOPED = "The HTTP server returned a redirect error that would lead to an infinite loop.\nThe last 30x error request was:\nGET /feeds/ES/EUR/ HTTP/1.1\nHost: example.invalid"  # what urllib says of a redirect loop: the request it gave up on, the address included
REQUEST_ERRORS = {  # the kind of failure, what the request raises, and what the line says of it
    "a refusal": (urllib.error.HTTPError(ASKED, 403, "Forbidden", None, None), "HTTPError (HTTP 403)"),
    "a redirect that loops": (urllib.error.HTTPError(ASKED, 302, LOOPED, None, None), "HTTPError (HTTP 302)"),
    "no answer": (urllib.error.URLError("<urlopen error timed out>"), "URLError"),
    "a timeout": (TimeoutError("timed out"), "TimeoutError"),
}


@pytest.mark.parametrize("name", list(SAID_AS))
@pytest.mark.parametrize("kind", list(REQUEST_ERRORS))
def test_a_failed_request_is_named_by_the_type_of_its_error_and_never_by_its_message(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str, kind: str) -> None:
    """What the exception carries reaches no line: not the address that was asked, not the one its message holds."""
    games = tmp_path / "data" / "games"
    for other in SAID_AS:
        _previous_file(games, other)
    error, said = REQUEST_ERRORS[kind]
    feeds["raising"][_feed_url(name)] = error

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed")] == [f"Failed to fetch or parse {SAID_AS[name]}: {said}"]
    assert all(record.exc_info is None for record in caplog.records)  # a traceback prints the message of the exception
    lines = [record.getMessage() for record in caplog.records]
    assert all("example.invalid" not in line for line in lines)  # the address the message of the exception carries
    assert all(feed not in line for line in lines for feed in LIVE)  # the address that was asked
    assert (games / f"{name}.json").read_bytes() == PREVIOUS  # the previous file, byte for byte
    assert not (games / f"{name}.csv").exists()
    assert [url for url, _headers in feeds["calls"]] == [etl.DEALS_RSS, etl.BUNDLES_RSS, etl.GIVEAWAYS_RSS]  # a failed feed stops no other
    for other in SAID_AS:
        if other != name:
            assert (games / f"{other}.json").read_bytes() != PREVIOUS  # read and saved


def test_an_error_raised_while_a_feed_is_parsed_is_named_by_its_type_too(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wrapper parses what was fetched: an error of the parser is named the same way, its message left out."""

    def broken_parse(document: bytes, **_options):
        raise ValueError(f"cannot decode this document: {document[:24]!r} (https://example.invalid/docs/encodings)")

    monkeypatch.setattr(etl.feedparser, "parse", broken_parse)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed")] == [f"Failed to fetch or parse {said}: ValueError" for said in SAID_AS.values()]
    assert all(record.exc_info is None and "example.invalid" not in record.getMessage() for record in caplog.records)
    assert _names(tmp_path / "data" / "games") == []  # nothing was written


# --- What the line of a malformed feed says of the error of the parser (T-465) ---
# The three lines quoted the exception of the parser as text. Its message can carry the address of the feed, and with it
# what the address carries. The line says now what error_text keeps of the error (T-410): its class, and its message only
# when it quotes no address. The feed is named as before, by its word, and the run ends as it ended.
MALFORMED = {  # what each line says before the error of the parser
    "deals": "Deals RSS feed is malformed or could not be parsed properly. Bozo exception: ",
    "bundles": "Bundles RSS feed is malformed. Bozo exception: ",
    "giveaways": "Giveaways RSS feed is malformed. Bozo exception: ",
}
MADE_UP = "https://example.invalid/feeds/{}/feed.xml"  # made up: the address the error of the parser quotes below; no site answers it


def _parser_that_stopped_on(monkeypatch: pytest.MonkeyPatch, body: bytes, lost: BaseException) -> None:
    """The parser hands ``body`` back as a feed it stopped on, with ``lost`` as its error, as feedparser does when its strict parser
    gives up; the other feeds it parses for real."""
    real_parse = etl.feedparser.parse

    def parse(document: bytes, *args, **options):
        parsed = real_parse(document, *args, **options)
        if document == body:
            parsed["bozo"] = 1
            parsed["bozo_exception"] = lost
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


def _lines_of_a_malformed_feed(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if "is malformed" in record.getMessage()]


@pytest.mark.parametrize("name", list(MALFORMED))
def test_the_line_of_a_malformed_feed_names_the_feed_and_the_class_of_an_error_whose_message_quotes_an_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """T-465: the line interpolated the exception of the parser as text. It names the feed, as before, and says the error the way T-410
    says one: its class, and its message only when it quotes no address. The feed keeps its entries: the run reads and saves, as before."""
    _parser_that_stopped_on(monkeypatch, feeds["bodies"][_feed_url(name)], ValueError(f"could not parse {MADE_UP.format(name)}"))

    with caplog.at_level(logging.WARNING):
        etl.main()  # no SystemExit

    assert _lines_of_a_malformed_feed(caplog) == [f"{MALFORMED[name]}ValueError"]
    assert "example.invalid" not in caplog.text and "could not parse" not in caplog.text  # neither the address nor the message
    assert _records(tmp_path, name)  # the feed was read and saved, as before


@pytest.mark.parametrize("name", list(MALFORMED))
def test_what_the_line_about_a_malformed_feed_quotes_carries_no_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str) -> None:
    """The warning that a feed is malformed quotes no address: feedparser is handed the body, never the address.

    What it says of a body it could not read is an error of the parser and the place in the body (an HTML page
    gives ``<unknown>:2:0: syntax error``), and the line says its class too since T-465: where the parser stopped,
    and no address and no content of the feed. This pins it.
    """
    feeds["bodies"][_feed_url(name)] = NOT_THE_FEED["an HTML page"]

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    malformed = _lines_of_a_malformed_feed(caplog)
    assert malformed == [f"{MALFORMED[name]}SAXParseException: <unknown>:2:0: syntax error"]
    assert "http" not in malformed[0] and "Maintenance" not in malformed[0]  # neither an address nor the body


# --- What the nine lines that wrote an exception as it was say (T-483) ---
# Six of them interpolated the exception with ``exc_info=True``, so the whole traceback went under the line; three more
# did the same inside the blocks that read an entry. What these blocks catch is local: a write, a DataFrame, the fields of
# an entry, a step of the run. But a traceback prints the message of the exception, and the message of one a request raises
# repeats an address, with what the address carries (T-410). Each line says now what error_text keeps of the error: its
# class, and its message only when it quotes no address, and no traceback goes with it. The address here is made up.
MADE_UP_ERROR = "https://example.invalid/a?token=x"  # the address the errors below quote: made up, no site answers it


def _error_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]


def _no_traceback_and_no_address(caplog: pytest.LogCaptureFixture, message: str) -> None:
    """No record carries a traceback, and no line the address the error quoted or its message."""
    assert all(record.exc_info is None for record in caplog.records)
    assert "example.invalid/a" not in caplog.text and message not in caplog.text


def test_the_line_of_a_write_that_failed_names_the_class_of_an_error_whose_message_quotes_an_address(feeds, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-483: the line of ``_save`` printed the exception and its traceback."""

    def no_room(source: str, target: str) -> None:
        raise OSError(f"[Errno 28] writing {MADE_UP_ERROR}: no space left on the device")

    monkeypatch.setattr(etl.os, "replace", no_room)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl._save(etl.pd.DataFrame([{"title": "A"}]), "deals") is False

    assert _error_lines(caplog) == ["Error saving deals data: OSError"]
    _no_traceback_and_no_address(caplog, "no space left")


def test_the_line_of_a_serialisation_that_failed_names_the_class_of_an_error_whose_message_quotes_an_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-483: the other line of ``_save`` printed the exception and its traceback."""

    def cannot_serialise(self, *args, **options):
        raise TypeError(f"cannot serialise a frame read from {MADE_UP_ERROR}")

    monkeypatch.setattr(etl.pd.DataFrame, "to_csv", cannot_serialise)
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl._save(etl.pd.DataFrame([{"title": "A"}]), "bundles") is False

    assert _error_lines(caplog) == ["An unexpected error occurred while saving bundles: TypeError"]
    _no_traceback_and_no_address(caplog, "cannot serialise")


class _EntryWhoseDescriptionRaises(dict):
    """An entry that raises while it is read, with an address in the message of its error."""

    def __init__(self, title: str = "Broken one"):
        super().__init__(title=title, link="https://example.invalid/x/broken", published="")
        self.title = title
        self.link = "https://example.invalid/x/broken"

    @property
    def description(self):
        raise ValueError(f"could not read the description at {MADE_UP_ERROR}")


TWO_ENTRIES = {  # a feed whose two entries can be read: the first is replaced by one that raises, and the other is saved
    "deals": _rss([_deal("Cheap", "0,47", 93, "Fanatical"), _deal("Pricey", "10,80", 6, "Steam")]),
    "bundles": _rss([_bundle("Two tiers", [("one", "4,57"), ("two", "12,30")], ["Alpha", "Beta"]), _bundle("One tier", [("one", "1,00")], ["Gamma"])]),
    "giveaways": _rss([_giveaway("Live one", 48), _giveaway("Live two", 24)]),
}
KEPT = {"deals": ["Pricey"], "bundles": ["One tier"], "giveaways": ["Live two"]}  # the entry each feed still saves


def _a_feed_whose_first_entry_raises(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    """The parser reads ``body`` for real and hands it back with its first entry replaced by one that raises; the other feeds it
    parses untouched."""
    real_parse = etl.feedparser.parse

    def parse(document: bytes, *args, **options):
        parsed = real_parse(document, *args, **options)
        if document == body:
            parsed["entries"] = [_EntryWhoseDescriptionRaises(), *parsed.entries[1:]]
        return parsed

    monkeypatch.setattr(etl.feedparser, "parse", parse)


@pytest.mark.parametrize(("name", "said"), [("deals", "deal"), ("bundles", "bundle"), ("giveaways", "giveaway")])
def test_the_line_of_an_entry_that_could_not_be_read_names_the_class_of_an_error_whose_message_quotes_an_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, name: str, said: str) -> None:
    """T-483: the three lines printed the exception and its traceback. The entry is skipped and the other one is saved, as before."""
    feeds["bodies"][_feed_url(name)] = TWO_ENTRIES[name]
    _a_feed_whose_first_entry_raises(monkeypatch, TWO_ENTRIES[name])

    with caplog.at_level(logging.WARNING):
        etl.main()  # no SystemExit: one entry of the feed was read

    assert [line for line in _error_lines(caplog) if line.startswith("Error processing")] == [f"Error processing {said} entry 'Broken one': ValueError"]
    _no_traceback_and_no_address(caplog, "could not read the description")
    assert [record["title"] for record in _records(tmp_path, name)] == KEPT[name]


def _a_sort_that_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def cannot_sort(self, *args, **options):
        raise TypeError(f"cannot sort a frame read from {MADE_UP_ERROR}")

    monkeypatch.setattr(etl.pd.DataFrame, "sort_values", cannot_sort)


@pytest.mark.parametrize("name", list(SAID_AS))
def test_the_line_of_a_frame_that_could_not_be_prepared_names_the_class_of_an_error_whose_message_quotes_an_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """T-483: the three lines printed the exception and their traceback. Nothing of that feed is saved and the run fails, as before."""
    previous = _previous_file(tmp_path / "data" / "games", name)
    feeds["bodies"] = {url: _rss([]) for url in LIVE}  # only this feed holds an entry: its line is the only one of its kind
    feeds["bodies"][_feed_url(name)] = TWO_ENTRIES[name]
    _a_sort_that_raises(monkeypatch)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert [line for line in _error_lines(caplog) if line.startswith("An unexpected error occurred while preparing")] == [f"An unexpected error occurred while preparing {name}: TypeError"]
    _no_traceback_and_no_address(caplog, "cannot sort")
    assert previous.read_bytes() == PREVIOUS


def test_the_line_of_a_step_that_raises_out_of_its_own_blocks_names_the_class_of_an_error_whose_message_quotes_an_address(feeds, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-483: the wrapper of the run printed the exception and its traceback. The steps around it run, and the run fails, as before."""

    def get_bundles() -> bool:
        raise RuntimeError(f"the step broke at {MADE_UP_ERROR}")

    monkeypatch.setattr(etl, "get_bundles", get_bundles)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == ["Games ETL process failed in get_bundles: RuntimeError", "Games ETL process finished with a feed that could not be read"]
    _no_traceback_and_no_address(caplog, "the step broke")
    assert _records(tmp_path, "deals") and _records(tmp_path, "giveaways")
