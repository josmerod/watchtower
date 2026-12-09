"""The bundles active on GG.deals, read through its API with a key the user opts into (``games_get_ggdeals_bundles``).

Without ``GGDEALS_API_KEY`` the module skips with one line and writes nothing; with it, it reads the active bundles
page by page, following the ``next`` address of each answer, and writes one record per bundle in the shape the
Packs subtab reads. The key travels in the query string of every request and in the ``next`` and ``previous``
addresses of every answer: both are handled as secrets, and the tests check that neither reaches a file or a log
record.

Nothing here reaches GG.deals: ``requests.get`` is replaced by a function that answers from a list of prepared
pages, and one test goes through the real HTTP stack against a server of the test on loopback. The pages were
written by hand from what the documentation of the API describes: no key exists with which to capture a real one.
Every file goes to tmp_path, never data/.
"""

import hashlib
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
import requests

from src.etl.games import games_get_ggdeals_bundles as gg
from src.etl.games import games_tracker_common as common

API = "https://api.gg.deals/v1/bundles/active/"
KEY = "a-key-written-for-this-test-only"  # never a real one; the tests check it stays out of every file and log
CURSOR = "page two/3 +done=&ok"  # the characters an address cannot hold as they are: read back exactly
NOW = "2026-12-06T06:00:00+00:00"
LATER = "2026-12-06T08:00:00+00:00"
FILE = "ggdeals_bundles.json"  # the name the task states: the dashboard and the freshness watcher name the file by its path, so the tests do too
PREVIOUS = '[{"bundle_id": "an-earlier-run", "title": "the file of an earlier run"}]'
KEYS = {"title", "link", "store", "price", "currency", "items_count", "games", "published", "end_date", "bundle_id", "start_date", "tiers", "first_detected_at", "last_seen_at"}


# --- The pages, as the documentation describes them ---
def game(title: str) -> dict:
    slug = title.lower().replace(" ", "-").replace("'", "")  # built apart: Python 3.11 reads no quote of an f-string again
    return {"title": title, "url": f"https://gg.deals/game/{slug}/"}


def tier(price, *titles: str, currency: str = "EUR", picks: int | None = None) -> dict:
    """One tier: its price as a string with two decimals, and its games (``gamesCount`` counts the picks of a build-your-own bundle)."""
    return {"price": price, "currency": currency, "gamesCount": picks, "games": [game(title) for title in titles]}


def bundle(title: str, *tiers: dict, start: str = "2026-12-01 10:00:00", end: str | None = None, url: str | None = "https://gg.deals/news/an-article/") -> dict:
    return {"title": title, "url": url, "dateFrom": start, "dateTo": end, "tiers": list(tiers)}


def next_address(**changes) -> str:
    """The address of the next page as the API writes it: the key in its query string."""
    return f"{API}?{urlencode({'key': KEY, 'region': 'es', 'cursor': CURSOR, 'offset': 2} | changes)}"


def page(bundles: list, total: int | None = None, following: str | None = None) -> str:
    """One page of the answer; ``following`` is the address of the next page, or None on the last one."""
    return json.dumps({"success": True, "data": {"previous": None, "next": following, "totalCount": len(bundles) if total is None else total, "bundles": bundles}})


GEMS = bundle("Indie Gems Bundle", tier("1.49", "Aldrin's Reach", "Bright Harbor"), tier("7.99", "Bright Harbor", "Cinder Peaks"), end="2026-12-15 23:59:59", url="https://gg.deals/news/indie-gems-bundle/")
WINTER = bundle(  # a build-your-own bundle: each tier counts its picks, and no article presents it
    "Build Your Own Winter Bundle",
    tier("2.99", "Driftwood Vale", "Ember Line", "Frost Hollow", picks=2),
    tier("5.99", "Driftwood Vale", "Ember Line", "Frost Hollow", "Gale Ridge", "Hollow Moon", picks=5),
    start="2026-12-03 00:00:00",
    url=None,
)
STRATEGY = bundle("Strategy Selection", tier("9.99", "Iron Quadrant", "Juniper Bay"), start="2026-11-20 10:00:00", end="2026-12-31 23:59:59")
NEXT = next_address()
FIRST_PAGE = page([GEMS, WINTER], total=3, following=NEXT)
LAST_PAGE = page([STRATEGY], total=3)


# --- What requests.get answers, and where the files go ---
class Answer:
    """What requests.get returns, reduced to what the ETL reads."""

    def __init__(self, status: int, body: str, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return json.loads(self._body)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root without the key: every file the ETL reads or writes goes under it, and no test inherits a key."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(gg, "ensure_directories", lambda dirs: [(tmp_path / name).mkdir(parents=True, exist_ok=True) for name in dirs])
    (tmp_path / "data" / "games").mkdir(parents=True)
    monkeypatch.delenv(gg.ENV_KEY, raising=False)
    return tmp_path


def answer(monkeypatch: pytest.MonkeyPatch, *answers: str | Answer) -> list[dict]:
    """Replace requests.get: every call is recorded, and answered with the next of ``answers`` (the last one repeats)."""
    calls: list[dict] = []
    queue = [given if isinstance(given, Answer) else Answer(200, given) for given in answers]

    def get(url, params=None, headers=None, timeout=None) -> Answer:
        calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return queue[min(len(calls), len(queue)) - 1]

    monkeypatch.setattr(requests, "get", get)
    return calls


def records_of(root: Path) -> list[dict]:
    return json.loads((root / "data" / "games" / FILE).read_text(encoding="utf-8"))


def earlier_run(root: Path) -> Path:
    """The file a run with the key wrote before: a failed run must leave it as it is."""
    previous = root / "data" / "games" / FILE
    previous.write_text(PREVIOUS, encoding="utf-8")
    return previous


def run(monkeypatch: pytest.MonkeyPatch, now: str = NOW) -> None:
    monkeypatch.setenv(gg.ENV_KEY, KEY)
    monkeypatch.setattr(gg, "utc_now_iso", lambda: now)
    gg.main()


# --- Without the key ---
def test_without_the_key_the_run_skips_with_one_line_and_writes_nothing(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, FIRST_PAGE)

    with caplog.at_level(logging.INFO):
        gg.main()

    assert calls == []  # not one request: there is no key to send
    assert [record.getMessage() for record in caplog.records] == ["GG.deals bundles ETL skipped: GGDEALS_API_KEY is not set"]
    assert not list((root / "data" / "games").iterdir())


def test_the_names_are_the_ones_the_task_states() -> None:
    """The key, the file, the address, the region and the store are named elsewhere (the deploy allowlist, the tab, the watcher), so no test may read them from the module."""
    assert (gg.ENV_KEY, gg.OUTPUT_NAME, gg.API_URL, gg.REGION, gg.SHOP) == ("GGDEALS_API_KEY", "ggdeals_bundles", "https://api.gg.deals/v1/bundles/active/", "es", "GG.deals")
    assert (gg.MAX_PAGES, gg.ID_LENGTH) == (5, 16)


def test_without_the_key_and_with_the_file_of_an_earlier_run_the_line_warns_that_the_file_outlived_its_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key is gone and ``ggdeals_bundles.json`` is still there (T-394, as for Fanatical and IsThereAnyDeal): one WARNING says so."""
    calls = answer(monkeypatch, FIRST_PAGE)
    previous = earlier_run(root)

    with caplog.at_level(logging.INFO):
        gg.main()  # no SystemExit

    assert calls == []  # there is no key to send
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"GG.deals bundles ETL skipped: GGDEALS_API_KEY is not set, and the file an earlier run wrote with it ({FILE}) is still on disk: the file has outlived its key and nothing renews it")
    ]
    assert all(record.exc_info is None for record in caplog.records)  # one line: nothing is printed as a traceback
    line = caplog.records[0].getMessage()
    assert str(root) not in line and "/" not in line and "\\" not in line and "http" not in line  # no path, no address
    assert previous.read_text(encoding="utf-8") == PREVIOUS  # nothing is deleted in production
    assert sorted(path.name for path in previous.parent.iterdir()) == [FILE]  # and nothing is added next to it


# --- With the key: what is asked ---
def test_the_run_asks_the_documented_address_page_by_page_with_the_key_in_the_query_string(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API takes the key in no header: it goes in the query string. The next page is asked at the same address, with the cursor and the offset its address named."""
    calls = answer(monkeypatch, FIRST_PAGE, LAST_PAGE)

    run(monkeypatch)

    assert [(call["url"], call["params"]) for call in calls] == [
        (API, {"key": KEY, "region": "es"}),
        (API, {"key": KEY, "region": "es", "cursor": CURSOR, "offset": "2"}),
    ]
    assert all(call["headers"] == common.HEADERS and call["timeout"] == common.REQUEST_TIMEOUT for call in calls)  # the client the trackers send
    assert all(call["url"] == API for call in calls)  # never the address ``next`` came with: it carries the key, and whatever else the API adds


def test_the_requests_left_in_the_hour_are_named_when_the_api_states_them(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, Answer(200, FIRST_PAGE, {"x-ratelimit-remaining": "97"}), LAST_PAGE)

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert "GG.deals: 3 bundles in 2 pages, the API counts 3, 97 requests left in the hour" in caplog.text


def test_a_quota_header_that_states_no_number_is_passed_over(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, Answer(200, page([STRATEGY]), {"x-ratelimit-remaining": "unlimited"}))

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert "GG.deals: 1 bundle in 1 page, the API counts 1" in caplog.text and "unlimited" not in caplog.text


# --- With the key: what is written ---
def test_one_record_per_bundle_in_the_order_of_the_api_with_what_the_packs_subtab_reads(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, FIRST_PAGE, LAST_PAGE)

    run(monkeypatch)

    gems, winter, strategy = records_of(root)
    assert [record["title"] for record in (gems, winter, strategy)] == ["Indie Gems Bundle", "Build Your Own Winter Bundle", "Strategy Selection"]
    assert (gems["link"], gems["store"], gems["price"], gems["currency"]) == ("https://gg.deals/news/indie-gems-bundle/", "GG.deals", "1.49", "EUR")  # the lowest of its two tiers
    assert (gems["published"], gems["start_date"], gems["end_date"]) == ("2026-12-01 10:00:00", "2026-12-01 10:00:00", "2026-12-15 23:59:59")  # as the API writes them: UTC
    assert (gems["items_count"], gems["games"]) == (3, ["Aldrin's Reach", "Bright Harbor", "Cinder Peaks"])  # Bright Harbor is in both tiers and counts once
    assert gems["bundle_id"] == hashlib.sha256("Indie Gems Bundle2026-12-01 10:00:00".encode("utf-8")).hexdigest()[:16]
    assert (gems["first_detected_at"], gems["last_seen_at"]) == (NOW, NOW)
    assert (winter["link"], winter["price"], winter["items_count"]) == (None, "2.99", 5)  # no article was published: the record goes in with no link
    assert "end_date" not in winter  # no known end: the key is absent
    assert (strategy["price"], strategy["end_date"]) == ("9.99", "2026-12-31 23:59:59")


def test_every_record_has_the_decided_keys_and_never_an_address_of_the_api(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, FIRST_PAGE, LAST_PAGE)

    run(monkeypatch)

    for record in records_of(root):
        assert KEYS - {"end_date"} <= set(record) <= KEYS  # neither more nor fewer keys; ``end_date`` only when an end is known
    text = (root / "data" / "games" / FILE).read_text(encoding="utf-8")
    assert "api.gg.deals" not in text and CURSOR not in text  # no address of the API, no cursor


def test_the_tiers_are_kept_as_they_came_and_never_more(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tiers = [
        {**tier("2.99", "Driftwood Vale", "Ember Line", picks=2), "label": "Choose any two", "id": 71},  # fields the record does not keep
        {"price": "5.99", "currency": "EUR", "gamesCount": 5, "games": [{**game("Frost Hollow"), "id": 9}, "not a game", None], "label": "Choose any five"},
    ]
    answer(monkeypatch, page([bundle("Build Your Own Winter Bundle", *tiers, url=None)]))

    run(monkeypatch)

    (record,) = records_of(root)
    assert record["tiers"] == [
        {"price": "2.99", "currency": "EUR", "games_count": 2, "games": [game("Driftwood Vale"), game("Ember Line")]},
        {"price": "5.99", "currency": "EUR", "games_count": 5, "games": [game("Frost Hollow")]},
    ]
    assert (record["items_count"], record["games"]) == (3, ["Driftwood Vale", "Ember Line", "Frost Hollow"])


def test_the_list_of_games_is_cut_at_sixty_and_the_count_is_not() -> None:
    titles = [f"Game {number}" for number in range(75)]

    record = gg.build_record(bundle("A long bundle", tier("1.00", *titles)))

    # The number is the one the task states, not the constant: a constant changed by hand must be seen here
    assert gg.MAX_GAMES_LISTED == 60
    assert record is not None and (record["items_count"], len(record["games"])) == (75, 60)
    assert record["games"] == titles[:60]  # the first ones, in the order they appear


def test_the_price_is_written_with_two_decimals_and_the_currency_is_that_of_the_tier() -> None:
    for price, written in (("1.49", "1.49"), (1.5, "1.50"), ("1,49", "1.49"), ("€1.49", "1.49"), ("12.50 EUR", "12.50")):
        record = gg.build_record(bundle("Priced", tier(price, "A"), url=None))

        assert record is not None and (record["price"], record["currency"]) == (written, "EUR"), price


def test_no_price_is_compared_with_one_in_another_currency() -> None:
    """A bundle is priced in one currency. Should its tiers name two, the lowest is taken among the tiers of the first priced one's currency."""
    mixed = [tier("3.49", "A", currency="EUR"), tier("0.99", "B", currency="USD"), tier("4.99", "C", currency="USD")]

    euros = gg.build_record(bundle("Two currencies", *mixed))
    dollars = gg.build_record(bundle("Two currencies", *mixed[1:], mixed[0]))

    assert euros is not None and (euros["price"], euros["currency"]) == ("3.49", "EUR")
    assert dollars is not None and (dollars["price"], dollars["currency"]) == ("0.99", "USD")


def test_a_bundle_whose_tiers_state_no_price_is_recorded_without_one() -> None:
    record = gg.build_record(bundle("Free or unpriced", tier(None, "A"), tier("name your price", "B")))

    assert record is not None and (record["price"], record["currency"], record["items_count"]) == (None, None, 2)


def test_the_bundle_id_is_stable_and_follows_the_title_and_the_start() -> None:
    first = gg.build_record(GEMS)
    again = gg.build_record(GEMS)
    another_start = gg.build_record({**GEMS, "dateFrom": "2026-12-02 10:00:00"})
    another_title = gg.build_record({**GEMS, "title": "Indie Gems Bundle 2"})

    assert first is not None and again is not None and another_start is not None and another_title is not None
    assert first["bundle_id"] == again["bundle_id"] and len(first["bundle_id"]) == 16 and int(first["bundle_id"], 16) >= 0  # 16 hex characters
    assert len({first["bundle_id"], another_start["bundle_id"], another_title["bundle_id"]}) == 3


def test_a_link_is_kept_exactly_as_the_api_gives_it() -> None:
    """The terms of the API forbid altering its referral and affiliate links: a parameter is neither added nor taken away."""
    link = "https://gg.deals/news/a-bundle/?ref=partner&id=7"

    record = gg.build_record(bundle("Linked", tier("1.00", "A"), url=link))

    assert record is not None and record["link"] == link


# --- With the key: what is left out ---
def test_a_bundle_without_a_title_or_without_tiers_is_left_out_with_a_line_that_names_it(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        no_title = gg.build_record(bundle("", tier("1.00", "A"), url=None))
        blank_title = gg.build_record(bundle("   ", tier("1.00", "A"), url=None))
        no_tiers = gg.build_record(bundle("Empty Bundle"))
        no_tier_of_them_an_object = gg.build_record({**bundle("Only words", tier("1.00", "A")), "tiers": ["not a tier", None]})

    assert no_title is None and blank_title is None and no_tiers is None and no_tier_of_them_an_object is None
    assert [record.getMessage() for record in caplog.records] == [
        "GG.deals: a bundle is not recorded: it has no title",
        "GG.deals: a bundle is not recorded: it has no title",
        "GG.deals: Empty Bundle is not recorded: it has no tiers",
        "GG.deals: Only words is not recorded: it has no tiers",
    ]
    assert all("\n" not in record.getMessage() and "http" not in record.getMessage() for record in caplog.records)  # the name of the bundle and the reason: nothing else of it


def test_a_game_without_a_title_is_not_counted_and_the_bundle_says_so(caplog: pytest.LogCaptureFixture) -> None:
    unnamable = {"price": "1.00", "currency": "EUR", "gamesCount": None, "games": [game("A"), {"title": None, "url": "https://gg.deals/game/nameless/"}, {"url": "https://gg.deals/game/nameless/"}]}

    with caplog.at_level(logging.WARNING):
        record = gg.build_record(bundle("A nameless game", unnamable, url=None))

    assert record is not None and (record["items_count"], record["games"]) == (1, ["A"])
    assert "GG.deals: A nameless game: 2 of its games have no title and are not counted" in caplog.text


def test_the_bundles_of_a_mixed_page_are_read_and_what_is_no_object_costs_its_entry_alone(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry that is no object among real bundles is skipped, and the run is not a failure for it."""
    answer(monkeypatch, page([GEMS, "not a bundle", None, WINTER], total=2))

    run(monkeypatch)

    assert [record["title"] for record in records_of(root)] == ["Indie Gems Bundle", "Build Your Own Winter Bundle"]


def test_a_page_that_comes_again_costs_its_bundles_no_second_record(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """One record per bundle: a cursor that answers the same bundles again lists them, and the file does not."""
    calls = answer(monkeypatch, page([GEMS, WINTER], total=2, following=next_address(cursor="again")), page([GEMS], total=2))

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert len(calls) == 2
    assert [record["title"] for record in records_of(root)] == ["Indie Gems Bundle", "Build Your Own Winter Bundle"]
    assert "GG.deals: 2 bundles in 2 pages, the API counts 2" in caplog.text  # 3 listed, 2 bundles: nothing is said to be missing


def test_first_detected_at_of_a_bundle_survives_the_next_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, FIRST_PAGE, LAST_PAGE)
    run(monkeypatch)
    answer(monkeypatch, LAST_PAGE)  # next run: only Strategy Selection is still active
    monkeypatch.setattr(gg, "utc_now_iso", lambda: LATER)

    gg.main()

    (record,) = records_of(root)
    assert (record["title"], record["first_detected_at"], record["last_seen_at"]) == ("Strategy Selection", NOW, LATER)


def test_the_stamps_are_the_ones_the_keyed_trackers_write() -> None:
    """``first_detected_at`` and ``last_seen_at``, as ``stamp_records`` writes them for the five keyed trackers: the family keeps one vocabulary."""
    fresh = [{"bundle_id": "a", "title": "A"}, {"bundle_id": "b", "title": "B"}]
    previous = [{"bundle_id": "a", "first_detected_at": "2026-11-01T00:00:00+00:00"}, {"title": "no id"}]

    mine = gg.stamp([dict(row) for row in fresh], previous, NOW)
    theirs = common.stamp_records([dict(row) for row in fresh], "bundle_id", previous, NOW)

    assert mine == theirs == [
        {"bundle_id": "a", "title": "A", "first_detected_at": "2026-11-01T00:00:00+00:00", "last_seen_at": NOW},
        {"bundle_id": "b", "title": "B", "first_detected_at": NOW, "last_seen_at": NOW},
    ]


# --- The pages a run reads ---
def test_a_list_that_goes_on_past_five_pages_is_cut_and_the_two_numbers_are_named(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run reads at most five pages: five requests every two hours, far from the 100 a minute and the 1,000 an hour of the quota."""
    pages = [page([bundle(f"Bundle {number}", tier("1.00", f"Game {number}"), url=None)], total=9, following=next_address(cursor=f"page-{number + 1}")) for number in range(1, 6)]
    calls = answer(monkeypatch, *pages)

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert len(calls) == 5
    assert [call["params"].get("cursor") for call in calls] == [None, "page-2", "page-3", "page-4", "page-5"]  # each one from the address of the page before
    assert [record["title"] for record in records_of(root)] == [f"Bundle {number}" for number in range(1, 6)]  # what was read is written all the same
    assert "GG.deals: the API counts 9 active bundles and this run read 5: 5 listed in 5 pages (a run reads at most 5 pages)" in caplog.text
    assert "GG.deals: the list goes on past the 5 pages a run reads" in caplog.text


def test_a_bundle_left_out_makes_the_run_read_fewer_than_the_api_counts_and_says_both_numbers(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, page([GEMS, bundle("No tiers", url=None)], total=2))

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert [record["title"] for record in records_of(root)] == ["Indie Gems Bundle"]
    assert "GG.deals: the API counts 2 active bundles and this run read 1: 2 listed in 1 page" in caplog.text
    assert "goes on past" not in caplog.text


@pytest.mark.parametrize("following", [f"{API}?key={KEY}&region=es&from=2", f"{API}?key={KEY}", "", 7], ids=["another parameter", "nothing", "empty", "not a string"])
def test_an_address_of_the_next_page_that_names_neither_cursor_nor_offset_fails_the_run(root: Path, monkeypatch: pytest.MonkeyPatch, following) -> None:
    """Half the list read, and no way to ask for the rest that the API described: nothing is invented (``cursor`` and ``offset`` are never built here)."""
    calls = answer(monkeypatch, page([GEMS], total=2, following=following))

    with pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert len(calls) == 1  # nothing is asked that the address did not say


# --- The key reaches the requests and nothing else ---
def test_the_key_reaches_the_requests_and_nothing_else(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, FIRST_PAGE, LAST_PAGE)

    with caplog.at_level(logging.DEBUG):
        run(monkeypatch)

    written = list((root / "data" / "games").iterdir())
    assert written and all(KEY not in path.read_text(encoding="utf-8") for path in written)
    assert KEY not in caplog.text
    assert CURSOR not in caplog.text and NEXT not in caplog.text  # the cursor and the addresses it came in


# --- The wrapper of ``main``: the type of an error, and never its message ---
def _run_failing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, key: str = KEY) -> pytest.ExceptionInfo:
    """A run with ``key`` that is meant to fail; every level is captured, tracebacks included."""
    monkeypatch.setenv(gg.ENV_KEY, key)
    monkeypatch.setattr(gg, "utc_now_iso", lambda: NOW)
    with caplog.at_level(logging.DEBUG), pytest.raises(SystemExit) as excinfo:
        gg.main()
    return excinfo


def _error_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]


def test_an_error_whose_message_carries_the_key_is_logged_by_its_type_alone(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wrapper of ``main`` logs the type of the error, neither its message nor its traceback: a message may carry the address of a request, and a traceback prints the message again, as the exception raised it."""
    def carrying(url, params=None, headers=None, timeout=None) -> None:
        raise RuntimeError(f"the request to {url}?key={KEY} could not be prepared")

    monkeypatch.setattr(requests, "get", carrying)

    excinfo = _run_failing(monkeypatch, caplog)

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == ["GG.deals bundles ETL failed: RuntimeError"]
    assert "could not be prepared" not in caplog.text  # the message is not logged, with the key or without it
    assert KEY not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_a_key_that_an_exception_carries_url_encoded_leaves_nothing_of_it_in_the_log(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """``requests`` puts the key into the address URL-encoded: one with a character such as ``+``, ``/`` or ``=`` appears in the text of an exception in
    another form than the one the environment holds, so a wrapper that replaced the key in a message would leave that form in the log."""
    key = "a key+with/special=chars"
    encoded = quote(key, safe="")
    assert encoded != key  # the characters an address cannot hold as they are

    def carrying(url, params=None, headers=None, timeout=None) -> None:
        raise RuntimeError(f"the request to {url}?key={quote(params['key'], safe='')} could not be prepared")

    monkeypatch.setattr(requests, "get", carrying)

    excinfo = _run_failing(monkeypatch, caplog, key=key)

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == ["GG.deals bundles ETL failed: RuntimeError"]
    assert key not in caplog.text and encoded not in caplog.text  # neither the key nor the form the address holds it in
    assert all(record.exc_info is None for record in caplog.records)
    assert not list((root / "data" / "games").iterdir())  # a failed run writes nothing


def test_an_ordinary_error_is_logged_by_its_type_alone_too(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """One rule for every error of the wrapper, key or no key: the lines of a traceback are the message again."""
    monkeypatch.setattr(gg, "previous_records", lambda name: [1 / 0])

    excinfo = _run_failing(monkeypatch, caplog)

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == ["GG.deals bundles ETL failed: ZeroDivisionError"]
    assert "division by zero" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


CUT = '[{"title": "Kept from the run bef'  # the file of the run before, cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before could not be read whole (JSONDecodeError: "  # how the helper of the trackers says it, up to what the decoder says
ENDS_HERE = "the run ends here and leaves the file as it is"


def test_a_file_of_the_run_before_that_cannot_be_read_fails_the_run_before_any_request_and_leaves_the_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-496. ``first_detected_at`` is what only the file of the run before holds. Until 2026-12-09 a file that could not be read gave no record, with no line,
    and the run wrote the file again from what it read: every bundle only the file held was lost with its date, and the run ended well.

    The file is read before anything is asked or written: the run ends with the exit code 1, the helper of the trackers says how in one line at
    ERROR, the wrapper logs the type alone as for every error of its own, and the file stays as it was. Each way a file cannot be read whole
    is proven once for every tracker in ``Tests/etl/test_unreadable_previous_file.py``."""
    calls = answer(monkeypatch, "[]")
    previous = root / "data" / "games" / FILE
    previous.write_text(CUT, encoding="utf-8")

    excinfo = _run_failing(monkeypatch, caplog)

    assert excinfo.value.code == 1
    assert calls == []  # nothing is asked: the file is read first
    lines = _error_lines(caplog)
    assert len(lines) == 2 and lines[0].startswith(HOW_IT_IS_READ) and lines[0].endswith(ENDS_HERE), lines
    assert lines[1] == "GG.deals bundles ETL failed: ETLError"
    assert previous.read_text(encoding="utf-8") == CUT
    assert sorted(path.name for path in (root / "data" / "games").iterdir()) == [FILE]  # nothing half is left next to it


# --- The run and its exit code ---
@pytest.mark.parametrize(
    ("status", "line"),
    [(401, "HTTP 401, the key was not accepted"), (403, "HTTP 403, the key was not accepted"), (429, "HTTP 429, the API is limiting this key"), (500, "HTTP 500")],
)
def test_a_refused_request_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, status: int, line: str) -> None:
    calls = answer(monkeypatch, Answer(status, '{"success": false, "data": {"name": "Too Many Requests", "message": "Quota exceeded", "code": 429, "status": 429}}'))
    previous = earlier_run(root)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts a key the API does not take, or a quota spent, as a failed run
    assert len(calls) == 1  # no retry: every request counts, and a refused one counts too
    assert f"GG.deals bundles ETL failed: SourceError: {line}" in caplog.text  # the class of the error and what happened: the address is cut from the line (T-410)
    assert gg.page_url() not in caplog.text
    assert "Quota exceeded" not in caplog.text  # the API's own message is not repeated
    assert KEY not in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS
    assert sorted(path.name for path in previous.parent.iterdir()) == [FILE]  # no temporary file is left next to it


def test_an_answer_that_says_success_false_fails_the_run_even_with_the_status_200(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, '{"success": false, "data": {"name": "Bad Request", "message": "Missing required parameters: key", "code": 400, "status": 400}}')

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert "GG.deals bundles ETL failed: SourceError: the API answered success false (code 400)" in caplog.text
    assert "Missing required parameters" not in caplog.text  # the words of the API are not repeated: a number says what went wrong
    assert not (root / "data" / "games" / FILE).exists()


def test_no_answer_fails_the_run_and_never_names_the_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(url, params=None, headers=None, timeout=None) -> None:
        # The message a real requests exception carries: the path with its query string, the key in it
        raise requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='api.gg.deals', port=443): Max retries exceeded with url: /v1/bundles/active/?key={KEY}&region=es")

    monkeypatch.setattr(requests, "get", down)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert "GG.deals bundles ETL failed: SourceError: no answer (ConnectionError)" in caplog.text  # the class of the source error, then the class of the exception alone: its address is cut (T-410)
    assert KEY not in caplog.text


def test_the_exception_that_carried_the_key_is_not_kept_as_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args, **_kw) -> None:
        raise requests.exceptions.Timeout(f"timed out on /v1/bundles/active/?key={KEY}")

    monkeypatch.setattr(requests, "get", down)

    with pytest.raises(common.SourceError, match="no answer \\(Timeout\\)") as excinfo:
        gg.fetch_page(KEY)

    assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__  # a traceback of it would print the key


@pytest.mark.parametrize(
    "body",
    [
        "<html>Just a moment...</html>",  # a challenge page
        "[]",
        '{"data": {"bundles": []}}',  # no ``success``
        '{"success": true}',
        '{"success": true, "data": "nothing"}',
        '{"success": true, "data": {"bundles": "none", "next": null}}',
        '{"success": true, "data": {"bundles": null, "next": null}}',
    ],
    ids=["not JSON", "not an object", "no success", "no data", "data is no object", "bundles is no list", "bundles is null"],
)
def test_an_answer_that_is_no_page_of_bundles_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    answer(monkeypatch, body)
    previous = earlier_run(root)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer that holds no bundle as a failed run
    assert "GG.deals bundles ETL failed: SourceError:" in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS
    assert sorted(path.name for path in previous.parent.iterdir()) == [FILE]


def test_a_page_whose_entries_are_no_objects_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its list holds entries and not one is a bundle object: nothing was read (an empty list is an answer)."""
    answer(monkeypatch, page(["not a bundle", 2, None], total=3))
    previous = earlier_run(root)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert "GG.deals bundles ETL failed: SourceError: the list holds 3 entries and none is an object" in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS


def test_a_page_whose_bundles_none_could_be_recorded_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bundles are listed and not one could be recorded: nothing was read (the rule of T-394 for the key-shop trackers)."""
    answer(monkeypatch, page([bundle("No tiers", url=None), bundle("", tier("1.00", "A"), url=None)], total=2))
    previous = earlier_run(root)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer from which nothing could be read as failed
    assert "GG.deals bundles ETL failed: SourceError: 2 bundles are listed and none could be recorded" in caplog.text
    assert sum("is not recorded" in record.getMessage() for record in caplog.records) == 2  # each bundle says why, in its own line
    assert previous.read_text(encoding="utf-8") == PREVIOUS


def test_a_page_that_lists_nothing_while_the_api_counts_bundles_fails_the_run(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A count above zero over an empty list is not "no bundle is active": it is a page that could not be read."""
    answer(monkeypatch, page([], total=3))
    previous = earlier_run(root)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert "GG.deals bundles ETL failed: SourceError: the API counts 3 active bundles and its page lists none" in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS


def test_a_failure_on_a_later_page_fails_the_whole_run(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Half the list is not the list: nothing of it is written."""
    calls = answer(monkeypatch, FIRST_PAGE, Answer(429, '{"success": false, "data": {"name": "Too Many Requests", "code": 429}}'))
    previous = earlier_run(root)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert len(calls) == 2  # the first page was read, and the second was refused: no retry
    assert "GG.deals bundles ETL failed: SourceError: HTTP 429, the API is limiting this key" in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS


def test_an_empty_answer_is_an_answer_an_empty_list_is_written_and_the_exit_code_is_0(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file is the list of the bundles active now, so "none is active" is what it says: as the ABTorrents ETL writes an empty list."""
    answer(monkeypatch, page([], total=0))
    previous = earlier_run(root)

    with caplog.at_level(logging.INFO):
        run(monkeypatch)  # no SystemExit

    assert records_of(root) == []
    assert "GG.deals: no bundle is active now; an empty list is written" in caplog.text
    assert sorted(path.name for path in previous.parent.iterdir()) == [FILE]


def test_a_write_that_fails_ends_the_run_with_the_exit_code_1_and_the_previous_file_whole(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_room(path, data) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(gg, "write_json_whole", no_room)
    answer(monkeypatch, FIRST_PAGE, LAST_PAGE)
    previous = earlier_run(root)

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the exit code tells the scheduler that no file was produced
    assert f"GG.deals bundles ETL failed: {FILE} could not be written: [Errno 28] No space left on device" in caplog.text
    assert previous.read_text(encoding="utf-8") == PREVIOUS


# --- Through the real HTTP stack, against a server of the test on loopback ---
class _Handler(BaseHTTPRequestHandler):
    """Answers the first page, then the page a cursor asks for; notes what it was asked."""

    def do_GET(self):  # noqa: N802 - the name is the base class's
        self.server.paths.append(self.path)
        self.server.agents.append(self.headers.get("User-Agent"))
        body = (FIRST_PAGE if len(self.server.paths) == 1 else LAST_PAGE).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        return ""


def test_through_the_http_stack_the_key_reaches_the_server_and_no_log(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """urllib3 writes the request line, query string included, at DEBUG: the ETL keeps that logger at INFO for its run.

    The cursor read from the address of the next page goes back exactly as it came, whatever it holds.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.paths, server.agents = [], []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")  # whatever the machine's proxy is, the server of the test is asked directly
        monkeypatch.setattr(gg, "API_URL", f"http://127.0.0.1:{server.server_address[1]}/v1/bundles/active/")
        caplog.set_level(logging.DEBUG, logger="urllib3")  # what a DEBUG run of the cycle would do
        caplog.at_level(logging.DEBUG)

        run(monkeypatch)

        assert server.agents == [common.HEADERS["User-Agent"]] * 2
        first, second = (parse_qs(urlsplit(path).query) for path in server.paths)
        assert (first["key"], first["region"]) == ([KEY], ["es"])
        assert (second["cursor"], second["offset"], second["region"], second["key"]) == ([CURSOR], ["2"], ["es"], [KEY])
        assert [record["title"] for record in records_of(root)] == ["Indie Gems Bundle", "Build Your Own Winter Bundle", "Strategy Selection"]
        assert KEY not in caplog.text and CURSOR not in caplog.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
