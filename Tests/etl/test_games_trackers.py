"""The game price trackers: the discount comes from two prices, and a silent source keeps the last good file.

Three ETLs share ``games_tracker_common``: the sales of the Japanese eShop (``games_get_eshop_jp``), the daily
selection of a key shop (``games_get_key_shops``) and the gift cards sold under their face value
(``games_get_gift_cards``). The fixtures under fixtures/ are the pages and the API answer the sites really
returned, trimmed to a few entries. Nothing here reaches the network: ``Site`` answers from the fixtures, and
every file goes to tmp_path, never data/.

The eShop JP records carry their euros next to the yen, at the ECB reference rate ``exchange_rates`` reads
once per run and keeps on disk; the rate answer is a fixture too.

A source that keeps the last good file quietly is the other failure: a shop that answers 200 with a page that is
not the one the parser reads (a maintenance page, a check page, a shelf whose markup moved) used to read as a
day without offers. The parsers raise on a page that is not their shape, and only a listing that is whole and
holds no offer keeps the last file.
"""

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from src.etl.games import exchange_rates as rates
from src.etl.games import games_get_eshop_jp as eshop
from src.etl.games import games_get_gift_cards as cards
from src.etl.games import games_get_key_shops as keys
from src.etl.games import games_tracker_common as common
from src.models.price_tracker import ExchangeRate

FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-11-28T06:00:00+00:00"
LATER = "2026-11-28T08:00:00+00:00"
RATE_DAY = "2026-11-27"  # the Friday before the run: the ECB publishes no rate on weekends

# The three titles of the eShop fixtures, in the order the listing shows them
IDS = "70010000102604,70010000038868,70010000113450"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Site:
    """Stands in for the sites: answers each address from what the test mapped, and remembers what was asked."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pages: dict[str, str] = {}
        self.refused: str | None = None  # the address that answers 403
        self.down: str | None = None  # the address that does not answer at all

    def fetch(self, url: str, pause: float = 1.0) -> str:
        """What fetch_page returns; the pause before the request is not waited for here."""
        self.calls.append(url)
        if url == self.refused:
            raise common.SourceRefused(f"{url}: HTTP 403")
        if url == self.down:
            raise common.SourceError(f"{url}: no answer (ConnectionError)")
        assert url in self.pages, f"nothing mapped for {url}"
        return self.pages[url]


class Answer:
    """What requests.get returns, reduced to what fetch_page reads."""

    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status_code = status
        self.content = body


def _records(root: Path, name: str) -> list[dict]:
    return json.loads((root / "data" / "games" / f"{name}.json").read_text(encoding="utf-8"))


def _error_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines logged at ERROR, in order, without their header."""
    return [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root: every file the trackers read or write goes under it."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(common, "ensure_directories", lambda dirs: None)
    (tmp_path / "data" / "games").mkdir(parents=True)
    return tmp_path


def wire(monkeypatch: pytest.MonkeyPatch, site: Site, now: str) -> None:
    """Point the three ETLs and the rate reader at *site* and at a fixed clock."""
    for etl in (eshop, cards, keys):
        monkeypatch.setattr(etl, "fetch_page", site.fetch)
        monkeypatch.setattr(etl, "utc_now_iso", lambda: now)
    monkeypatch.setattr(rates, "fetch_page", site.fetch)


# --- Shared helpers ---
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (4931, 4931.0),
        ("4100", 4100.0),
        ("45.39", 45.39),
        ("45,39 €", 45.39),
        ("1.234,56", 1234.56),
        ("1,234.56", 1234.56),
        ("1.234", 1.234),  # a lone dot is a decimal mark: the shops write 45.39
        ("12,345", 12345.0),
        (None, None),
        (True, None),
        ("", None),
        ("free", None),
    ],
)
def test_to_amount_reads_the_ways_a_price_is_written(value, expected) -> None:
    assert common.to_amount(value) == expected


@pytest.mark.parametrize(
    ("base", "sale", "expected"),
    [
        (13, 0.99, 92),  # Syberia 2 on the day of the fixture
        (1098, 299, 73),  # 72.77 rounds up; Python's round() would say 72
        (200, 199, 1),  # half a point rounds up too
        (50, 25, 50),
        (None, 1, None),
        (10, None, None),
        (0, 1, None),
        (10, 0, None),
        (10, 10, None),  # no discount
        (10, 12, None),  # sold over its base price
    ],
)
def test_discount_is_computed_from_the_two_prices(base, sale, expected) -> None:
    assert common.discount_pct(base, sale) == expected


def test_regions_get_one_english_label_and_a_scope() -> None:
    assert common.region_label("ES") == "Spain"
    assert common.region_label("España") == "Spain"
    assert common.region_label("europe") == "Europe"
    assert common.region_label("global") == "Global"
    assert common.region_label("latin america") == "latin america"  # unknown: the source's own words
    assert common.region_label(None) is None
    assert [common.region_scope(label) for label in ("Spain", "Europe", "Global", "latin america", None)] == ["spain", "europe", "global", "other", "unknown"]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Syberia 2 - Europe", ("Syberia 2", "Europe")),
        ("Tarjeta Nintendo eShop 50€ - Europe", ("Tarjeta Nintendo eShop 50€", "Europe")),
        ("Little Nightmares III Deluxe Edition", ("Little Nightmares III Deluxe Edition", None)),
        ("The Legend of Zelda - Link's Awakening", ("The Legend of Zelda - Link's Awakening", None)),  # "Link" is not a region
        (None, ("", None)),
    ],
)
def test_a_region_suffix_is_only_a_known_region(title, expected) -> None:
    assert common.split_ig_title(title) == expected


def test_fetch_page_names_the_app_and_waits_before_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    sleeps: list[float] = []
    monkeypatch.setattr(common.requests, "get", lambda url, headers, timeout: calls.append((url, headers, timeout)) or Answer(200, "1,50 €".encode()))
    monkeypatch.setattr(common.time, "sleep", sleeps.append)

    assert common.fetch_page("https://example.invalid/a", pause=2) == "1,50 €"

    assert calls == [("https://example.invalid/a", common.HEADERS, common.REQUEST_TIMEOUT)]
    assert common.HEADERS["User-Agent"].startswith("Watchtower/")  # the site can tell who is reading
    assert sleeps == [2]


@pytest.mark.parametrize("status", [403, 429, 500])
def test_a_refusal_is_raised_at_once_and_never_retried(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    calls: list[str] = []
    monkeypatch.setattr(common.requests, "get", lambda url, **_kw: calls.append(url) or Answer(status))
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)

    with pytest.raises(common.SourceRefused, match=f"HTTP {status}"):
        common.fetch_page("https://example.invalid/a")

    assert calls == ["https://example.invalid/a"]


def test_no_answer_is_a_source_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args, **_kw) -> None:
        raise requests.ConnectionError("no route to host")

    monkeypatch.setattr(common.requests, "get", down)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)

    with pytest.raises(common.SourceError, match="no answer"):
        common.fetch_page("https://example.invalid/a")


# --- My Nintendo Store JP ---
def listing(page: int) -> str:
    return f"{eshop.LISTING_URL}?{eshop.LISTING_PARAMS}&page={page}"


def price_call(ids: str) -> str:
    return f"{eshop.PRICE_URL}?country=JP&lang=ja&ids={ids}"


def embedded_state(data: dict) -> str:
    """A listing page reduced to the state the store ships inside its HTML."""
    state = {"__PRELOADED_STATE__": {"__reactQuery": {"queries": [{"state": {"data": data}}]}}}
    return f'<!DOCTYPE html><html><head><script id="mobify-data" type="application/json">{json.dumps(state)}</script></head></html>'


def eshop_site() -> Site:
    site = Site()
    site.pages[listing(1)] = fixture("eshop_jp_sale_listing.html")
    site.pages[price_call(IDS)] = fixture("eshop_jp_price_api.json")
    site.pages[rates.RATE_URL] = fixture("frankfurter_ecb_jpy_eur.json")
    return site


# The price API on entries that state their title and no sale price: what it answers the day it renames its sale
# price, and also the day nobody of a listing were on sale any more
NO_SALE_PRICES = json.dumps({"prices": [{"title_id": 70010000102604, "regular_price": {"raw_value": 4990}, "sales_status": "onsale"}, {"title_id": 70010000038868, "sales_status": "not_found"}]})


def test_the_sale_listing_gives_the_tiles_and_their_platform() -> None:
    tiles = eshop.parse_listing_page(fixture("eshop_jp_sale_listing.html"))

    assert [(tile["id"], tile["saleLabel"], eshop.platform_of(tile)) for tile in tiles] == [
        ("70010000102604", "25%OFF", "Nintendo Switch 2"),
        ("70010000038868", "70%OFF", "Nintendo Switch"),
        ("70010000113450", "20%OFF", "Nintendo Switch 2 Edition"),
    ]
    assert eshop.platform_of({"productClassCode": "OTHER"}) == "Unknown"


def test_a_listing_page_without_the_embedded_state_is_an_error() -> None:
    with pytest.raises(common.SourceError, match="no embedded state"):
        eshop.parse_listing_page("<html><body>a captcha page</body></html>")
    with pytest.raises(common.SourceError, match="no product list"):
        eshop.parse_listing_page(embedded_state({"somethingElse": []}))


def test_prices_come_from_the_api_and_the_discount_is_computed(caplog: pytest.LogCaptureFixture) -> None:
    prices = eshop.parse_prices(json.loads(fixture("eshop_jp_price_api.json")))
    tiles = eshop.parse_listing_page(fixture("eshop_jp_sale_listing.html"))

    with caplog.at_level(logging.WARNING):
        records = eshop.build_records(tiles, prices)

    assert [(r["title"], r["platform"], r["base_price"], r["sale_price"], r["discount_pct"]) for r in records] == [
        ("モンスターハンターワイルズ", "Nintendo Switch 2", 4990, 3742, 25),  # 4990 -> 3742 is 24.97%
        ("Overcooked!® - オーバークック 王国のフルコース", "Nintendo Switch", 4100, 1230, 70),
        ("スーパーボンバーマン コレクション Nintendo Switch 2 Edition", "Nintendo Switch 2 Edition", 3300, 2640, 20),
    ]
    first = records[0]
    assert (first["shop"], first["currency"], first["source_discount_label"], first["sales_status"]) == ("My Nintendo Store JP", "JPY", "25%OFF", "preorder")
    assert first["sale_end"] == "2027-01-07T14:59:59Z"  # midnight in Japan, as the store states it
    assert first["url"] == "https://store-jp.nintendo.com/item/software/D70010000102604"
    assert caplog.text == ""  # every label of the page agrees with the computed discount


def test_a_title_the_price_api_does_not_put_on_sale_stays_out() -> None:
    payload = {
        "prices": [
            {"title_id": 70010000038868, "regular_price": {"raw_value": 4100}, "discount_price": {"raw_value": 1230}, "sales_status": "onsale"},
            {"title_id": 70010000000001, "regular_price": {"raw_value": 5000}, "sales_status": "not_found"},  # no discount_price
            {"title_id": 70010000000002, "discount_price": {"raw_value": 5000}, "sales_status": "onsale"},  # no regular_price
            {"title_id": 70010000000003, "regular_price": {"raw_value": 5000}, "discount_price": {"raw_value": 5000}, "sales_status": "onsale"},  # 0%
        ]
    }
    prices = eshop.parse_prices(payload)

    assert list(prices) == ["70010000038868", "70010000000003"]
    assert eshop.build_records([{"id": 70010000000003, "name": "Full price"}], prices) == []


def test_a_price_answer_that_lists_nothing_gives_no_record() -> None:
    assert eshop.parse_prices({"prices": []}) == {}  # the list is there, empty: not an error of the parser


def test_a_price_list_whose_entries_state_no_sale_price_is_an_error() -> None:
    """Every entry states its title and not one a sale price: the answer is not the one the parser reads (T-394).

    The listing puts these titles on sale, its tiles say so with a label. The parser used to answer an empty dict, and the
    run kept the previous file with the exit code 0.
    """
    with pytest.raises(common.SourceError, match=r"price API: the list holds 2 entries and none states a sale price"):
        eshop.parse_prices(json.loads(NO_SALE_PRICES))


@pytest.mark.parametrize(
    "payload",
    [
        {"error": {"code": "0001", "message": "Over ids limit number"}},
        {},
        [],
        {"prices": None},
        {"prices": {}},
    ],
    ids=["an error", "an empty object", "a list", "no prices", "prices that are no list"],
)
def test_a_price_answer_without_its_list_is_an_error(payload) -> None:
    with pytest.raises(common.SourceError, match="price API: no list of prices in the answer"):
        eshop.parse_prices(payload)


def test_a_label_that_disagrees_by_more_than_a_point_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    prices = eshop.parse_prices(json.loads(fixture("eshop_jp_price_api.json")))
    tiles = eshop.parse_listing_page(fixture("eshop_jp_sale_listing.html"))
    tiles[0]["saleLabel"] = "30%OFF"  # the page really says 25%OFF

    with caplog.at_level(logging.WARNING):
        records = eshop.build_records(tiles, prices)

    assert records[0]["discount_pct"] == 25  # the two prices win
    assert "computed 25% off, the store labels it 30% off" in caplog.text


def test_the_run_reads_every_page_once_and_prices_in_batches(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = eshop_site()
    site.pages[listing(2)] = fixture("eshop_jp_sale_listing.html")  # the same titles again: a nsuid counts once
    first_half, second_half = IDS.rsplit(",", 1)
    site.pages[price_call(first_half)] = fixture("eshop_jp_price_api.json")
    site.pages[price_call(second_half)] = fixture("eshop_jp_price_api.json")
    monkeypatch.setattr(eshop, "PRICE_BATCH", 2)
    monkeypatch.setattr(eshop, "LISTING_PAGES", 2)
    wire(monkeypatch, site, NOW)

    eshop.main()

    assert site.calls == [listing(1), listing(2), price_call(first_half), price_call(second_half), rates.RATE_URL]  # the rate once the store was read
    records = _records(root, eshop.OUTPUT_NAME)
    assert [(r["title"], r["discount_pct"]) for r in records] == [("Overcooked!® - オーバークック 王国のフルコース", 70), ("モンスターハンターワイルズ", 25), ("スーパーボンバーマン コレクション Nintendo Switch 2 Edition", 20)]
    assert all(r["first_detected_at"] == NOW == r["last_seen_at"] for r in records)
    assert all(isinstance(r["base_price"], int) and isinstance(r["sale_price"], int) for r in records)  # whole yen
    assert (root / "data" / "games" / f"{eshop.OUTPUT_NAME}.csv").exists()
    assert not list((root / "data" / "games").glob("*.partial"))


def test_the_run_stops_at_the_first_empty_page(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = eshop_site()
    site.pages[listing(2)] = embedded_state({"resultProducts": []})
    monkeypatch.setattr(eshop, "LISTING_PAGES", 4)
    wire(monkeypatch, site, NOW)

    eshop.main()

    assert site.calls == [listing(1), listing(2), price_call(IDS), rates.RATE_URL]


def test_first_detected_at_survives_the_next_run(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    wire(monkeypatch, site, NOW)
    eshop.main()
    wire(monkeypatch, site, LATER)

    eshop.main()

    records = _records(root, eshop.OUTPUT_NAME)
    assert len(records) == 3
    assert all(r["first_detected_at"] == NOW and r["last_seen_at"] == LATER for r in records)


CUT = '[{"title": "Kept from the run bef'  # the file of the run before, cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before could not be read whole (JSONDecodeError: "  # how the helper of the trackers says it, up to what the decoder says
ENDS_HERE = "the run ends here and leaves the file as it is"


@pytest.mark.parametrize(("etl", "label"), [(eshop, "eShop JP sales"), (cards, "Gift card deals"), (keys, "Key shop deals")], ids=["eShop JP", "gift cards", "key shops"])
def test_a_file_of_the_run_before_that_cannot_be_read_fails_the_run_before_any_request_and_leaves_the_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, etl, label: str) -> None:
    """T-496. ``first_detected_at`` is what only the file of the run before holds. Until 2026-12-09 a file that could not be read gave no record, with no line,
    and the run wrote the file again from what it read: every deal only the file held was lost with its date, and the run ended well.

    The file is read before anything is asked or written: the run ends with the exit code 1, the helper of the trackers says how in one line at
    ERROR, the wrapper names the tracker, and the file stays as it was. Each way a file cannot be read whole is proven once for every
    tracker in ``Tests/etl/test_unreadable_previous_file.py``."""
    site = Site()
    wire(monkeypatch, site, NOW)
    previous = root / "data" / "games" / f"{etl.OUTPUT_NAME}.json"
    previous.write_text(CUT, encoding="utf-8")

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as excinfo:
        etl.main()

    assert excinfo.value.code == 1  # the scheduler counts it as a failed run
    assert site.calls == []  # nothing is asked: the file is read first
    lines = _error_lines(caplog)
    assert len(lines) == 2 and lines[0].startswith(HOW_IT_IS_READ) and lines[0].endswith(ENDS_HERE), lines
    assert lines[1].startswith(f"{label} ETL failed: ETLError: {HOW_IT_IS_READ}"), lines  # the class and what happened (T-410)
    assert previous.read_text(encoding="utf-8") == CUT
    assert sorted(path.name for path in previous.parent.iterdir()) == [previous.name]  # nothing half is left next to it


def test_a_sale_listing_without_titles_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    site = Site()
    site.pages[listing(1)] = embedded_state({"resultProducts": []})
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_text('[{"nsuid": "70010000038868", "title": "the previous file"}]', encoding="utf-8")
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        eshop.main()  # not a failed run: the exit code is 0

    assert "No games on sale to record" in caplog.text
    assert rates.RATE_URL not in site.calls  # nothing to convert: the rate API is not asked
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"nsuid": "70010000038868", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_a_refused_store_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = eshop_site()
    site.refused = listing(1)
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_text('[{"nsuid": "70010000038868", "title": "the previous file"}]', encoding="utf-8")
    wire(monkeypatch, site, NOW)

    with pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1  # the scheduler counts a refused store as failed
    assert site.calls == [listing(1)]  # it stops there: no second page, no retry, no rate either
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"nsuid": "70010000038868", "title": "the previous file"}]


@pytest.mark.parametrize("body", ['{"error": {"code": "0001", "message": "Over ids limit number"}}', "{}", "[]"], ids=["an error", "an empty object", "a list"])
def test_a_price_api_answer_without_its_list_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, body: str) -> None:
    """The API answers 200 with something that is not its prices: a failed run, not a store without a sale."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = body
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1
    assert "eShop JP sales ETL failed: SourceError: price API: no list of prices in the answer" in caplog.text  # the class of the error is named, and the address of the request is cut from what it says (T-410)
    assert site.calls == [listing(1), price_call(IDS)]  # the run stops there: the rate API is not asked
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_a_price_api_answer_that_is_not_json_fails_the_run_with_one_line(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """An error page served with 200 is a failed run too, named by the class of the fault: one line, no traceback."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = "<html><body>Service Unavailable</body></html>"
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1
    assert "eShop JP sales ETL failed: SourceError: price API: the answer is not JSON (JSONDecodeError)" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)  # one clean line: nothing is printed as a traceback
    assert site.calls == [listing(1), price_call(IDS)]  # the run stops there: the rate API is not asked
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_an_empty_price_list_keeps_the_last_file_and_is_not_a_failure(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The price API answers a list that is there and empty: an answer, with the previous file kept and the exit code 0."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = '{"prices": []}'
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        eshop.main()  # not a failed run: the exit code is 0

    assert "No games on sale to record" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert rates.RATE_URL not in site.calls  # nothing to convert: the rate API is not asked
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_a_price_list_whose_entries_state_no_sale_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The listing puts these titles on sale and the price API states no sale price for one of them: nothing was read (T-394).

    Rewritten on 2026-12-05: it used to pin exit 0 for the same answer ("the API puts nobody on sale"). It is also what
    the API answers the day it renames its sale price, and the run kept the previous file with the exit code 0 over it.
    The run cannot tell the two apart, and at the scale of the listing (hundreds of titles, every one with a sale
    label) the first does not happen: a failed run. A price list that is there and empty stays an answer.
    """
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = NO_SALE_PRICES
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1  # the scheduler counts an answer that states no sale as failed
    assert "eShop JP sales ETL failed: SourceError: price API: the list holds 2 entries and none states a sale price" in caplog.text
    assert "to record" not in caplog.text  # the line that said nothing about which way it failed
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [listing(1), price_call(IDS)]  # the run stops there: the rate API is not asked
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_sale_prices_that_none_could_be_read_fail_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Every entry states its sale price and not one could be read as a deal (the day the API renames its amount): nothing was read (T-394).

    The run used to keep the previous file with the exit code 0 and the line "No games on sale to record".
    """
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = fixture("eshop_jp_price_api.json").replace('"raw_value"', '"renamed"')
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1
    assert "eShop JP sales ETL failed: SourceError: price API: 3 titles state a sale price and none could be read as a deal" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [listing(1), price_call(IDS)]
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_a_sale_price_that_cannot_be_read_costs_that_title_alone(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """One title of three states a sale price that cannot be read: the two others are recorded and the run is not a failure."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    unreadable = json.loads(fixture("eshop_jp_price_api.json"))
    del unreadable["prices"][0]["discount_price"]["raw_value"]
    site.pages[price_call(IDS)] = json.dumps(unreadable)
    wire(monkeypatch, site, NOW)

    eshop.main()  # not a failed run: the exit code is 0

    assert [record["title"] for record in _records(root, eshop.OUTPUT_NAME)] == ["Overcooked!® - オーバークック 王国のフルコース", "スーパーボンバーマン コレクション Nintendo Switch 2 Edition"]


def test_a_product_list_whose_items_state_no_id_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The listing holds items and not one carries the id the run joins the prices on: a failed run, not a store without a sale."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[listing(1)] = embedded_state({"resultProducts": [{"name": "a title without its id"}, "junk"]})
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1
    assert "eShop JP sales ETL failed: SourceError: sale listing: the product list holds 2 items and none states its id" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [listing(1)]  # the run stops there: no price call, no rate either
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


def test_a_price_list_whose_entries_state_no_title_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The list is there and not one entry is one of the API: a failed run, not a day without a sale."""
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.pages[price_call(IDS)] = '{"prices": ["70010000102604", {"neither": "a title"}]}'
    previous = root / "data" / "games" / f"{eshop.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"nsuid": "70010000038868", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        eshop.main()

    assert excinfo.value.code == 1
    assert "eShop JP sales ETL failed: SourceError: price API: the list holds 2 entries and none states a title id" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [listing(1), price_call(IDS)]  # the run stops there: the rate API is not asked
    assert previous.read_bytes() == b'[{"nsuid": "70010000038868", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{eshop.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv, no rate kept


# --- My Nintendo Store JP: the euros next to the yen ---
def kept_rate(root: Path) -> dict | None:
    """The rate the last run kept on disk, or None when none was."""
    path = root / "data" / "games" / f"{rates.RATE_NAME}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_every_record_carries_its_euros_and_the_rate_they_come_from(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    wire(monkeypatch, site, NOW)

    eshop.main()

    assert site.calls.count(rates.RATE_URL) == 1  # asked once per run
    records = {r["title"]: r for r in _records(root, eshop.OUTPUT_NAME)}
    overcooked = records["Overcooked!® - オーバークック 王国のフルコース"]
    # At the ECB rate of 2026-11-27 (0.0057205 euro a yen) 1,230 yen is 7.036215 euro: 7.04, rounded half up
    assert (overcooked["sale_price"], overcooked["sale_price_eur"], overcooked["base_price"], overcooked["base_price_eur"]) == (1230, 7.04, 4100, 23.45)
    assert (overcooked["fx_rate"], overcooked["fx_rate_date"], overcooked["fx_rate_source"]) == (0.0057205, "2026-11-27", "ecb")
    assert all(r["fx_rate"] == 0.0057205 and r["fx_rate_date"] == RATE_DAY for r in records.values())  # one rate for the whole file
    assert kept_rate(root) == {"base": "JPY", "quote": "EUR", "rate": 0.0057205, "date": RATE_DAY, "source": "ecb", "fetched_at": NOW}


def test_while_the_rate_api_is_down_the_run_converts_with_the_rate_it_kept(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    wire(monkeypatch, site, NOW)
    eshop.main()  # this run reads the rate and keeps it
    site.refused = rates.RATE_URL  # the next run finds the API refusing
    wire(monkeypatch, site, LATER)

    with caplog.at_level(logging.WARNING):
        eshop.main()  # not a failed run: the exit code is 0

    assert "exchange rate: SourceRefused: HTTP 403; converting with the ecb rate of 2026-11-27 kept on disk" in caplog.text  # what the API answered, never its address (T-410)
    assert rates.RATE_URL not in caplog.text
    records = _records(root, eshop.OUTPUT_NAME)
    assert all(r["last_seen_at"] == LATER and r["fx_rate"] == 0.0057205 and r["fx_rate_date"] == RATE_DAY and r["sale_price_eur"] is not None for r in records)
    assert kept_rate(root)["fetched_at"] == NOW  # a refused API never overwrites the last good rate


def test_until_a_rate_has_been_read_the_prices_stay_in_yen(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(eshop, "LISTING_PAGES", 1)
    site = eshop_site()
    site.down = rates.RATE_URL
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        eshop.main()  # not a failed run either: the store was read

    assert "exchange rate: SourceError: no answer (ConnectionError), and no rate kept on disk: prices stay in yen" in caplog.text  # the class of the error of the request, never its address (T-410)
    assert rates.RATE_URL not in caplog.text
    records = _records(root, eshop.OUTPUT_NAME)
    assert len(records) == 3
    assert all(r["sale_price_eur"] is None and r["fx_rate"] is None and r["fx_rate_date"] is None and r["fx_rate_source"] is None for r in records)
    assert kept_rate(root) is None


def test_a_kept_rate_that_cannot_be_read_counts_as_none(root: Path) -> None:
    path = root / "data" / "games" / f"{rates.RATE_NAME}.json"
    assert rates.load_rate() is None  # nothing kept yet

    path.write_text("{not json", encoding="utf-8")
    assert rates.load_rate() is None

    path.write_text('{"base": "JPY", "quote": "EUR", "rate": -1, "date": "2026-11-27", "source": "ecb", "fetched_at": "%s"}' % NOW, encoding="utf-8")
    assert rates.load_rate() is None  # a file that is not a rate is no rate


@pytest.mark.parametrize(
    "payload",
    [
        {"amount": 1.0, "base": "JPY", "date": "2026-11-27", "rates": {"EUR": 0.0057205}},  # v1: /latest?from=JPY&to=EUR
        {"amount": 100.0, "base": "JPY", "date": "2026-11-27", "rates": {"EUR": 0.57205}},  # v1 asks for an amount: the rate is still for one yen
        {"date": "2026-11-27", "base": "JPY", "quote": "EUR", "rate": 0.0057205},  # v2: what the fixture holds
    ],
)
def test_both_documented_answer_shapes_read_as_the_same_rate(payload) -> None:
    rate = rates.parse_rate(payload, NOW)

    assert (rate.base, rate.quote, rate.date, rate.source, rate.fetched_at) == ("JPY", "EUR", "2026-11-27", "ecb", NOW)
    assert rate.rate == pytest.approx(0.0057205)


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ([], "not an object"),
        ({"base": "JPY", "date": "2026-11-27"}, "Input should be a valid number"),  # no rate in the answer
        ({"date": "2026-11-27", "base": "JPY", "quote": "EUR", "rate": 0}, "Input should be greater than 0"),
        ({"date": "2026-11-27", "base": "JPY", "quote": "EUR", "rate": "cheap"}, "Input should be a valid number"),
        ({"date": "2026-11-27", "base": "yen", "quote": "EUR", "rate": 0.0057205}, "not an ISO 4217 currency code"),
        ({"date": "20261127", "base": "JPY", "quote": "EUR", "rate": 0.0057205}, "not a day written YYYY-MM-DD"),
        ({"date": "2026-02-30", "base": "JPY", "quote": "EUR", "rate": 0.0057205}, "day is out of range"),
        ({"date": "2026-11-29", "base": "JPY", "quote": "EUR", "rate": 0.0057205}, "after it was read"),  # the run is on the 28th
        ({"date": "2026-11-27", "base": "EUR", "quote": "EUR", "rate": 0.0057205}, "two different currencies"),
        ({"amount": 1.0, "base": "JPY", "date": "2026-11-27", "rates": {"USD": 0.0066}}, "Input should be a valid number"),  # v1 without the euro
        ({"amount": 0, "base": "JPY", "date": "2026-11-27", "rates": {"EUR": 0.0057205}}, "Input should be a valid number"),
    ],
)
def test_an_answer_that_is_not_a_rate_is_refused(payload, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        rates.parse_rate(payload, NOW)


def test_a_kept_rate_needs_the_offset_of_its_moment() -> None:
    with pytest.raises(ValueError, match="no UTC offset"):
        ExchangeRate(base="JPY", quote="EUR", rate=0.0057205, date=RATE_DAY, source="ecb", fetched_at="2026-11-28T06:00:00")


def test_euros_are_rounded_half_up_to_the_cent() -> None:
    rate = ExchangeRate(base="JPY", quote="EUR", rate=0.01, date=RATE_DAY, source="ecb", fetched_at=NOW)

    assert (rates.to_eur(150, rate), rates.to_eur(149, rate), rates.to_eur(None, rate)) == (1.5, 1.49, None)
    assert rates.to_eur(1.5, rate) == 0.02  # 0.015 on paper; round(0.015, 2) says 0.01


# --- Gift cards ---
def eneba(category: str, page: int | None = None) -> str:
    return f"{cards.ENEBA_BASE}/es/store/{category}" + (f"?page={page}" if page else "")


IG_NINTENDO_SHELF = f"{common.IG_BASE}/es/nintendo/tarjetas-regalo/"
CARD_15 = f"{common.IG_BASE}/es/2356-comprar-tarjeta-nintendo-eshop-15eur-switch-switch-2-nintendo-eshop/"
CARD_50 = f"{common.IG_BASE}/es/4931-comprar-tarjeta-nintendo-eshop-50eur-switch-switch-2-nintendo-eshop/"


def apollo_state(search: dict) -> str:
    """A Eneba page reduced to the state it ships inside its HTML."""
    return f'<!DOCTYPE html><html><head><script id="__APOLLO_STATE__" type="application/json">{json.dumps({"ROOT_QUERY": {"search(x)": search}})}</script></head></html>'


def cards_site() -> Site:
    site = Site()
    site.pages[eneba("psn-gift-cards")] = fixture("eneba_gift_cards_page.html")
    site.pages[eneba("psn-gift-cards", 2)] = fixture("eneba_gift_cards_last_page.html")  # the next page: no link to a third
    site.pages[eneba("nintendo-gift-cards")] = fixture("eneba_gift_cards_last_page.html")
    site.pages[IG_NINTENDO_SHELF] = fixture("instant_gaming_gift_cards_shelf.html")
    site.pages[CARD_15] = fixture("instant_gaming_card_product_15.html")
    site.pages[CARD_50] = fixture("instant_gaming_card_product.html")
    return site


def small_shelves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ("psn-gift-cards", "nintendo-gift-cards"))
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Tarjeta Nintendo eShop 50 EUR Key SPAIN", 50.0),
        ("Tarjeta Nintendo eShop 15€ - Europe", 15.0),
        ("Tarjeta Playstation Network 10 EUR (ES) PSN Key SPAIN", 10.0),
        ("Valorant 25 EUR - 2565 Riot Points", None),  # in-game currency is not a card
        ("PlayStation Plus 12 months", None),
        ("", None),
    ],
)
def test_the_face_value_needs_a_card_and_a_value(name: str, expected) -> None:
    assert cards.face_value_eur(name) == expected


def test_eneba_gives_the_cards_under_their_face_value_and_the_next_page() -> None:
    page_cards, next_url = cards.parse_eneba_page(fixture("eneba_gift_cards_page.html"))

    assert next_url == eneba("psn-gift-cards", 2)
    assert [(c["title"], c["base_price"], c["sale_price"], c["discount_pct"], c["region"]) for c in page_cards] == [
        ("Tarjeta Playstation Network 60 EUR (ES) PSN Key SPAIN", 60.0, 51.91, 13, "Spain"),
        ("Tarjeta Playstation Network 80 EUR (ES) PSN Key SPAIN", 80.0, 67.97, 15, "Spain"),
        ("Tarjeta Playstation Network 10 EUR (ES) PSN Key SPAIN", 10.0, 8.49, 15, "Spain"),
    ]
    # The page also lists a 55 EUR card sold over its value and a 150 EUR card at 149.97: neither is a deal
    assert [c["source_discount_label"] for c in page_cards] == ["-13%", None, "-15%"]
    assert page_cards[0]["regular_price"] == 60.0 and page_cards[1]["regular_price"] is None  # the shop states no regular price
    assert all(c["base_source"] == "face_value" and c["shop"] == "Eneba" and c["platform"] == "PlayStation Store" for c in page_cards)
    assert page_cards[0]["url"] == "https://www.eneba.com/es/psn-playstation-network-card-60-eur-es-psn-key-spain"


def test_the_last_page_of_a_shelf_has_no_next_page_and_skips_a_card_without_an_offer() -> None:
    page_cards, next_url = cards.parse_eneba_page(fixture("eneba_gift_cards_last_page.html"))

    assert next_url is None
    assert [(c["title"], c["sale_price"], c["discount_pct"], c["region_scope"]) for c in page_cards] == [
        ("Tarjeta Nintendo eShop 15 EUR Key EUROPE", 13.49, 10, "europe"),
        ("Tarjeta Nintendo eShop 100 EUR Key SPAIN", 84.99, 15, "spain"),
        ("Tarjeta Nintendo eShop 75 EUR Key SPAIN", 70.96, 5, "spain"),
    ]  # the 35 EUR card has no offer on the page


def test_an_eneba_page_without_the_embedded_state_is_an_error() -> None:
    with pytest.raises(common.SourceError, match="no embedded state"):
        cards.parse_eneba_page("<html><body></body></html>")


def apollo_page(root_query: dict) -> str:
    """An Eneba page reduced to the state it ships inside its HTML, ``ROOT_QUERY`` as given."""
    return f'<script id="__APOLLO_STATE__" type="application/json">{json.dumps({"ROOT_QUERY": root_query})}</script>'


def test_an_eneba_shelf_without_a_card_is_empty_and_not_an_error() -> None:
    assert cards.parse_eneba_page(apollo_state({"results": {"edges": []}})) == ([], None)  # the search is there and its list is empty


@pytest.mark.parametrize(
    "root_query",
    [
        {"__typename": "Query", "footerPayments": []},  # the state of a page that is not a shelf
        {"search(x)": {"__typename": "Error", "message": "no answer from the service"}},  # a search that failed
        {"search(x)": {"results": None}},
        {"search(x)": {"results": {"totalCount": 0}}},  # no list at all: not the same as an empty one
    ],
    ids=["no search", "a search that failed", "no results", "no list of products"],
)
def test_an_eneba_state_without_the_list_of_products_is_an_error(root_query: dict) -> None:
    with pytest.raises(common.SourceError, match="Eneba: .*no search with a list of products"):
        cards.parse_eneba_page(apollo_page(root_query))


def trimmed_eneba_page(drop) -> str:
    """The page of the PlayStation shelf with products removed from its state; its listing still names them."""
    page = fixture("eneba_gift_cards_page.html")
    state_text = cards._APOLLO_SCRIPT.search(page).group(1)
    state = json.loads(state_text)
    drop(state)
    return page.replace(state_text, json.dumps(state))


def test_a_product_the_state_does_not_hold_is_left_out_and_the_others_are_read() -> None:
    """An edge that names no product of the state is a product to skip: the listing was read through the others."""
    page = trimmed_eneba_page(lambda state: state.pop("Product::psn-playstation-network-card-60-eur-es-psn-key-spain"))

    page_cards, next_url = cards.parse_eneba_page(page)

    assert [c["title"] for c in page_cards] == ["Tarjeta Playstation Network 80 EUR (ES) PSN Key SPAIN", "Tarjeta Playstation Network 10 EUR (ES) PSN Key SPAIN"]
    assert next_url == eneba("psn-gift-cards", 2)  # the page is still a shelf page: its next link is followed


def test_a_listing_whose_products_the_state_does_not_hold_is_an_error() -> None:
    """Every edge points outside the state: the page is not the shelf this parser reads, not a shelf without a card."""
    without_products = trimmed_eneba_page(lambda state: [state.pop(key) for key in [key for key in state if key.startswith("Product::")]])
    with pytest.raises(common.SourceError, match="Eneba: the listing holds 5 products and the state holds none"):
        cards.parse_eneba_page(without_products)
    with pytest.raises(common.SourceError, match="Eneba: the listing holds 2 products and the state holds none"):
        cards.parse_eneba_page(apollo_state({"results": {"edges": [{"node": {"__ref": "Product::elsewhere"}}, "junk"]}}))


def test_an_eneba_shelf_whose_products_the_state_does_not_hold_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shop answers 200 with a state that holds none of the products its listing names: a failed run."""
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ("psn-gift-cards",))
    monkeypatch.setattr(cards, "IG_CATEGORIES", ())
    site = Site()
    site.pages[eneba("psn-gift-cards")] = trimmed_eneba_page(lambda state: [state.pop(key) for key in [key for key in state if key.startswith("Product::")]])
    site.pages[eneba("psn-gift-cards", 2)] = apollo_state({"results": {"edges": []}})  # what the second page would answer, were it asked
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        cards.main()

    assert excinfo.value.code == 1
    assert "Gift card deals ETL failed: SourceError: Eneba: the listing holds 5 products and the state holds none" in caplog.text  # the class of the error is named (T-410)
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [eneba("psn-gift-cards")]  # no next page: the shelf was not read
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{cards.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_instant_gaming_tiles_tell_the_price_and_what_is_out_of_stock() -> None:
    tiles = common.parse_ig_tiles(fixture("instant_gaming_gift_cards_shelf.html"))

    assert [(t["title"], t["discount_label"], t["price"]) for t in tiles] == [
        ("Tarjeta Nintendo eShop 15€", 7, 13.89),
        ("Tarjeta Nintendo eShop 50€", 9, 45.39),
        ("Super Kirby Clash 1000 Gem Apples", None, None),  # no price: out of stock
        ("Super Kirby Clash 2000 Gem Apples", 25, 14.99),
    ]
    assert tiles[1]["url"] == CARD_50
    assert common.parse_ig_product(fixture("instant_gaming_card_product.html")) == {
        "id": 4931,
        "name": "Tarjeta Nintendo eShop 50€ - Europe",
        "store": "Nintendo eShop",
        "price": 45.39,
        "regular_price": 50.0,
        "currency": "EUR",
        "in_stock": True,
        "price_valid_until": None,
    }
    assert common.parse_ig_product("<html><body>not a product</body></html>") is None


# --- Instant Gaming: a listing is told from any other page by its container and its tiles ---
def ig_tile(url: str, title: str, discount: int | None = None, price: str | None = None) -> str:
    """A product tile reduced to what the parser reads; without a discount label and a price it is out of stock."""
    return (
        f'<article class="item"><a class="cover " href="{url}" title="comprar {title}"></a><div class="title" title="{title}"></div>'
        + (f'<div class="discount"> -{discount}% </div>' if discount is not None else "")
        + (f'<div class=" price "> {price}&nbsp;€ </div>' if price is not None else "")
        + "</article>"
    )


def ig_listing(*tiles: str) -> str:
    """An Instant Gaming listing page reduced to what the parser reads: the container and its tiles."""
    return '<!DOCTYPE html><html lang="es"><body><div class="listing-items search">' + "".join(tiles) + "</div></body></html>"


def test_a_listing_without_a_tile_is_empty_and_not_an_error() -> None:
    assert common.parse_ig_tiles(ig_listing()) == []  # the selection of a day without an offer


def test_tiles_that_can_be_read_are_returned_whatever_wraps_them() -> None:
    assert len(common.parse_ig_tiles(ig_tile(SYBERIA, "Syberia 2 - PC & Mac (Steam)", 92, "0.99"))) == 1


@pytest.mark.parametrize("name", ["instant_gaming_daily_deals.html", "instant_gaming_gift_cards_shelf.html"], ids=["the daily selection", "a gift-card shelf"])
def test_both_captured_listings_carry_the_mark_that_tells_a_listing_from_another_page(name: str) -> None:
    """The parser tells a listing from any other page by one class of its container (``_IG_LISTING``).

    Two captures of the real pages back that mark; this pins that they still do. The day the shop renames the
    class, a shelf that holds no tile it can read fails with a clear line ("Instant Gaming: the page holds no
    listing"), a failed run that keeps the previous file, never a silent one. One whose tiles it can read is
    read as before: the parser looks at the mark only when it read no tile (the test after this one).
    """
    assert common._IG_LISTING.search(fixture(name))
    assert common.parse_ig_tiles(fixture(name))  # and the tiles inside are the ones the parser reads


@pytest.mark.parametrize("name", ["instant_gaming_daily_deals.html", "instant_gaming_gift_cards_shelf.html"], ids=["the daily selection", "a gift-card shelf"])
def test_a_captured_page_without_the_mark_is_no_listing_once_its_tiles_are_gone(name: str) -> None:
    """What the mark is worth on a captured page, and when: the page is another one once no tile is left.

    The capture with its tiles gone is an empty listing while it keeps the mark (a day without an offer), and the
    page the shop answers instead of a listing once the class is renamed: the run fails with "the page holds no
    listing". Nothing else in the capture passes for the mark, so the class is the whole of it.
    """
    page = fixture(name)
    bare = common._IG_ARTICLE.sub("", page)  # the capture, its tiles gone
    renamed = page.replace("listing-items", "listing-renamed")  # the day the shop renames the class
    assert renamed != page  # the capture carries the class
    assert common._IG_LISTING.search(bare) and not common._IG_LISTING.search(renamed)  # and nothing else passes for it

    assert common.parse_ig_tiles(bare) == []
    with pytest.raises(common.SourceError, match="^Instant Gaming: the page holds no listing$"):
        common.parse_ig_tiles(common._IG_ARTICLE.sub("", renamed))
    assert common.parse_ig_tiles(renamed) == common.parse_ig_tiles(page)  # a tile that can be read is read, mark or no mark


@pytest.mark.parametrize(
    "page",
    [
        "<html><body></body></html>",
        "<html><body>a captcha page</body></html>",
        ig_listing('<article class="item"><a class="product-link" href="/es/1-x/">A tile whose parts moved</a></article>'),
    ],
    ids=["empty page", "check page", "tiles whose parts moved"],
)
def test_a_page_that_is_not_a_listing_is_an_error(page: str) -> None:
    """Answered with HTTP 200: nothing distinguishes it from a dead source but its shape."""
    with pytest.raises(common.SourceError, match="Instant Gaming"):
        common.parse_ig_tiles(page)


def test_an_instant_gaming_card_takes_its_face_value_as_the_base_price() -> None:
    tile = common.parse_ig_tiles(fixture("instant_gaming_gift_cards_shelf.html"))[1]
    product = common.parse_ig_product(fixture("instant_gaming_card_product.html"))

    card = cards.build_ig_card(tile, product, 50.0, "Nintendo eShop")

    assert (card["card_id"], card["title"], card["shop"], card["platform"]) == ("instant-gaming:4931", "Tarjeta Nintendo eShop 50€", "Instant Gaming", "Nintendo eShop")
    assert (card["base_price"], card["base_source"], card["regular_price"], card["sale_price"], card["discount_pct"]) == (50.0, "face_value", 50.0, 45.39, 9)
    assert (card["region"], card["region_scope"], card["currency"], card["in_stock"], card["url"]) == ("Europe", "europe", "EUR", True, CARD_50)
    assert cards.build_ig_card(tile, {**product, "in_stock": False}, 50.0, "Nintendo eShop") is None
    assert cards.build_ig_card(tile, {**product, "price": 50.0}, 50.0, "Nintendo eShop") is None  # face value is no deal


def test_the_run_follows_the_next_page_and_reads_a_page_per_card(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    small_shelves(monkeypatch)
    site = cards_site()
    wire(monkeypatch, site, NOW)

    cards.main()

    assert site.calls == [eneba("psn-gift-cards"), eneba("psn-gift-cards", 2), eneba("nintendo-gift-cards"), IG_NINTENDO_SHELF, CARD_15, CARD_50]
    # The in-game currency is never asked for; no page after the one without a next link
    records = _records(root, cards.OUTPUT_NAME)
    ids = [r["card_id"] for r in records]
    assert len(ids) == len(set(ids)) == 8  # the Nintendo page comes back on two addresses here: a card counts once
    assert [(r["title"], r["shop"], r["discount_pct"]) for r in records[:3]] == [
        ("Tarjeta Playstation Network 80 EUR (ES) PSN Key SPAIN", "Eneba", 15),
        ("Tarjeta Playstation Network 10 EUR (ES) PSN Key SPAIN", "Eneba", 15),
        ("Tarjeta Nintendo eShop 100 EUR Key SPAIN", "Eneba", 15),
    ]
    assert {r["platform"] for r in records} == {"Nintendo eShop", "PlayStation Store"}
    assert all(r["first_detected_at"] == NOW == r["last_seen_at"] and r["currency"] == "EUR" for r in records)
    assert not list((root / "data" / "games").glob("*.partial"))


def test_the_page_budget_of_a_shelf_is_a_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site()
    site.pages[eneba("psn-gift-cards")] = fixture("eneba_gift_cards_page.html")
    site.pages[eneba("psn-gift-cards", 2)] = fixture("eneba_gift_cards_page.html")  # this one also links to a next page
    site.pages[eneba("psn-gift-cards", 3)] = fixture("eneba_gift_cards_page.html")
    monkeypatch.setattr(cards, "fetch_page", site.fetch)
    monkeypatch.setattr(cards, "ENEBA_MAX_PAGES", 2)

    collected = cards.read_eneba_shelf("psn-gift-cards")

    assert site.calls == [eneba("psn-gift-cards"), eneba("psn-gift-cards", 2)]
    assert len(collected) == 6


def test_first_detected_at_of_a_card_survives_the_next_run(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    small_shelves(monkeypatch)
    site = cards_site()
    wire(monkeypatch, site, NOW)
    cards.main()
    wire(monkeypatch, site, LATER)

    cards.main()

    records = _records(root, cards.OUTPUT_NAME)
    assert len(records) == 8
    assert all(r["first_detected_at"] == NOW and r["last_seen_at"] == LATER for r in records)


def test_shelves_without_a_deal_keep_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    site = Site()
    site.pages[eneba("psn-gift-cards")] = apollo_state({"results": {"edges": []}})  # a shelf without a card
    site.pages[IG_NINTENDO_SHELF] = ig_listing()  # a shelf without a tile
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ("psn-gift-cards",))
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_text('[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]', encoding="utf-8")
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        cards.main()  # not a failed run: the exit code is 0

    assert "No gift cards under their face value to record" in caplog.text
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_a_shelf_answered_with_another_page_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shop answers 200 with a page that is not the shelf: a failed run, not a day without a card."""
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ())
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))
    site = Site()
    site.pages[IG_NINTENDO_SHELF] = "<html><body>a maintenance page</body></html>"
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        cards.main()

    assert excinfo.value.code == 1  # the scheduler counts an unreadable shop as failed
    assert "Gift card deals ETL failed: SourceError: Instant Gaming: the page holds no listing" in caplog.text
    assert site.calls == [IG_NINTENDO_SHELF]  # nothing else is asked for
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{cards.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


GEM_APPLES = f"{common.IG_BASE}/es/1-comprar-super-kirby-clash-1000-gem-apples/"


def test_a_shelf_whose_tiles_are_no_card_with_a_price_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shelf holds tiles and not one is a card with a price: a failed run, not a shelf without a deal.

    A card out of stock next to in-game currency is what a shelf looks like when the shop stops stating its
    prices, and also what one looks like the day every card is sold out; the page cannot tell the two apart.
    """
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ())
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))
    site = Site()
    site.pages[IG_NINTENDO_SHELF] = ig_listing(
        ig_tile(CARD_15, "Tarjeta Nintendo eShop 15€", 7),  # a card without its price
        ig_tile(GEM_APPLES, "Super Kirby Clash 1000 Gem Apples", 10, "9.99"),  # in-game currency is not a card
    )
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        cards.main()

    assert excinfo.value.code == 1
    assert "Gift card deals ETL failed: SourceError: Instant Gaming: the nintendo shelf holds 2 tiles and none is a card with a price" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [IG_NINTENDO_SHELF]  # no product page is asked for
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{cards.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_card_without_a_price_next_to_one_with_a_price_is_left_out(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """One tile out of stock does not make the shelf unreadable: the page of the other card is read."""
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ())
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))
    site = Site()
    site.pages[IG_NINTENDO_SHELF] = ig_listing(ig_tile(CARD_15, "Tarjeta Nintendo eShop 15€", 7), ig_tile(CARD_50, "Tarjeta Nintendo eShop 50€", 9, "45.39"))
    site.pages[CARD_50] = fixture("instant_gaming_card_product.html")
    wire(monkeypatch, site, NOW)

    cards.main()  # not a failed run: the exit code is 0

    assert site.calls == [IG_NINTENDO_SHELF, CARD_50]
    assert [r["card_id"] for r in _records(root, cards.OUTPUT_NAME)] == ["instant-gaming:4931"]


def test_an_eneba_shelf_answered_with_another_page_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shop answers 200 with a page whose state is not the search of a shelf: a failed run, not a day without a card."""
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ("psn-gift-cards",))
    monkeypatch.setattr(cards, "IG_CATEGORIES", ())
    site = Site()
    site.pages[eneba("psn-gift-cards")] = apollo_page({"__typename": "Query", "footerPayments": []})
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        cards.main()

    assert excinfo.value.code == 1
    assert "Gift card deals ETL failed: SourceError: Eneba: the embedded state holds no search with a list of products" in caplog.text
    assert site.calls == [eneba("psn-gift-cards")]  # no next page, no Instant Gaming shelf: the run stops there
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{cards.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_refused_shelf_costs_only_that_shelf_and_the_others_are_saved(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The first shelf is refused: it is logged, the cards of the other shelves are saved, and the exit code is 0.

    Rewritten on 2026-12-05: it used to pin exit 1, "the first refusal ends the run", as the rule of an
    aggregator is that it fails only when nothing at all could be read.
    """
    small_shelves(monkeypatch)
    site = cards_site()
    site.refused = eneba("psn-gift-cards")
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_text('[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]', encoding="utf-8")
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        cards.main()  # exit 0: two shelves of three were read

    assert _error_lines(caplog) == ["Could not read the Eneba shelf psn-gift-cards: SourceRefused: HTTP 403"]  # the shelf by its name and the type of the error: never the address of the shelf (T-410)
    assert "1 of 3 shelves could not be read; the cards of the others are saved" in caplog.text
    assert site.calls == [eneba("psn-gift-cards"), eneba("nintendo-gift-cards"), IG_NINTENDO_SHELF, CARD_15, CARD_50]  # every shelf is asked for; the refused one's next page is not
    assert sorted(r["shop"] for r in _records(root, cards.OUTPUT_NAME)) == ["Eneba"] * 3 + ["Instant Gaming"] * 2  # what the shelves that answered state


def test_a_shelf_answered_with_another_page_costs_only_that_shelf(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The Instant Gaming shelf is a maintenance page: it is logged, the Eneba shelves are read and saved, and the exit code is 0."""
    small_shelves(monkeypatch)
    site = cards_site()
    site.pages[IG_NINTENDO_SHELF] = "<html><body>a maintenance page</body></html>"
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        cards.main()  # exit 0

    assert _error_lines(caplog) == ["Could not read the Instant Gaming shelf nintendo: SourceError: Instant Gaming: the page holds no listing"]
    assert site.calls == [eneba("psn-gift-cards"), eneba("psn-gift-cards", 2), eneba("nintendo-gift-cards"), IG_NINTENDO_SHELF]
    assert {r["shop"] for r in _records(root, cards.OUTPUT_NAME)} == {"Eneba"}


def test_a_refused_card_page_costs_only_its_shelf(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The page of one card is refused: its shelf is logged as unreadable, the Eneba shelves are saved, and the exit code is 0."""
    small_shelves(monkeypatch)
    site = cards_site()
    site.refused = CARD_15
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        cards.main()  # exit 0

    assert _error_lines(caplog) == ["Could not read the Instant Gaming shelf nintendo: SourceRefused: HTTP 403"]  # the shelf by its name: never the address of the page that was refused (T-410)
    assert site.calls == [eneba("psn-gift-cards"), eneba("psn-gift-cards", 2), eneba("nintendo-gift-cards"), IG_NINTENDO_SHELF, CARD_15]
    assert {r["shop"] for r in _records(root, cards.OUTPUT_NAME)} == {"Eneba"}


def test_an_empty_shelf_next_to_an_unreadable_one_is_an_answer_and_the_run_ends_zero(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Two shelves answer that they hold no card and the third cannot be read: something was read, so the run is not a failure."""
    small_shelves(monkeypatch)
    site = cards_site()
    for category in ("psn-gift-cards", "nintendo-gift-cards"):
        site.pages[eneba(category)] = apollo_state({"results": {"edges": []}})
    site.pages[IG_NINTENDO_SHELF] = "<html><body>a maintenance page</body></html>"
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        cards.main()  # exit 0

    assert _error_lines(caplog) == ["Could not read the Instant Gaming shelf nintendo: SourceError: Instant Gaming: the page holds no listing"]
    assert "No gift cards under their face value to record" in caplog.text  # the two shelves that answered hold no card: the previous file is kept
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical


def test_when_no_shelf_could_be_read_the_run_fails_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Every shelf fails, each in its own way: each is logged, the run ends with the first failure, and the previous file stays."""
    small_shelves(monkeypatch)
    site = cards_site()
    for category in ("psn-gift-cards", "nintendo-gift-cards"):
        site.pages[eneba(category)] = "<html><body>a maintenance page</body></html>"
    site.pages[IG_NINTENDO_SHELF] = "<html><body>a maintenance page</body></html>"
    previous = root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        cards.main()

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == [
        "Could not read the Eneba shelf psn-gift-cards: SourceError: Eneba: no embedded state in the page",
        "Could not read the Eneba shelf nintendo-gift-cards: SourceError: Eneba: no embedded state in the page",
        "Could not read the Instant Gaming shelf nintendo: SourceError: Instant Gaming: the page holds no listing",
        "Gift card deals ETL failed: SourceError: Eneba: no embedded state in the page",  # nothing was read: the first failure ends the run
    ]
    assert site.calls == [eneba("psn-gift-cards"), eneba("nintendo-gift-cards"), IG_NINTENDO_SHELF]  # every shelf was asked for
    assert previous.read_bytes() == b'[{"card_id": "eneba:p3ws7fshzoe63qckwmscah15hy", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{cards.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


# --- Key shops ---
SYBERIA = f"{common.IG_BASE}/es/1245-comprar-syberia-2-pc-mac-juego-steam/"
LITTLE_NIGHTMARES = f"{common.IG_BASE}/es/19670-comprar-little-nightmares-iii-deluxe-edition-pc-steam/"
FC_POINTS = f"{common.IG_BASE}/es/15005-comprar-ea-sports-fc-24-12000-fc-points-12000-fc-pc-juego-ea-app/"


def keys_site() -> Site:
    site = Site()
    site.pages[keys.DAILY_DEALS_URL] = fixture("instant_gaming_daily_deals.html")
    site.pages[SYBERIA] = fixture("instant_gaming_daily_deal_product.html")
    site.pages[LITTLE_NIGHTMARES] = fixture("instant_gaming_daily_deal_product_little_nightmares.html")
    site.pages[FC_POINTS] = fixture("instant_gaming_daily_deal_product_fc_points.html")
    return site


def selection() -> list[dict]:
    return common.parse_ig_tiles(fixture("instant_gaming_daily_deals.html"))


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Syberia 2 - PC & Mac (Steam)", ("Syberia 2", "PC & Mac")),
        ("Little Nightmares III Deluxe Edition - PC (Steam)", ("Little Nightmares III Deluxe Edition", "PC")),
        ("EA Sports FC 24 - 12000 FC Points - PC (EA App)", ("EA Sports FC 24 - 12000 FC Points", "PC")),
        ("NBA 2K26", ("NBA 2K26", None)),
    ],
)
def test_a_tile_title_splits_into_game_and_device(title: str, expected) -> None:
    assert keys.split_tile_title(title) == expected


def test_a_daily_deal_has_the_regular_price_beside_the_sale_price() -> None:
    syberia, little_nightmares, _fc_points = selection()
    product = common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html"))

    record = keys.build_record(syberia, product)

    assert (record["deal_id"], record["title"], record["shop"], record["deal_type"]) == ("instant-gaming:1245", "Syberia 2", "Instant Gaming", "daily_deal")
    assert (record["base_price"], record["sale_price"], record["discount_pct"], record["source_discount_label"]) == (13, 0.99, 92, "-92%")
    assert (record["platform"], record["store"], record["region"], record["sale_end"], record["currency"]) == ("PC & Mac", "Steam", None, "2026-11-28", "EUR")
    assert record["url"] == SYBERIA and record["in_stock"] is True


def test_the_region_of_a_key_is_read_from_its_page() -> None:
    _syberia, little_nightmares, fc_points = selection()
    product = common.parse_ig_product(fixture("instant_gaming_daily_deal_product_little_nightmares.html"))

    record = keys.build_record(little_nightmares, product)

    assert (record["title"], record["region"], record["region_scope"], record["base_price"], record["sale_price"], record["discount_pct"]) == (
        "Little Nightmares III Deluxe Edition",
        "Europe",
        "europe",
        60.0,
        24.99,
        58,
    )
    record = keys.build_record(fc_points, common.parse_ig_product(fixture("instant_gaming_daily_deal_product_fc_points.html")))
    assert (record["title"], record["store"], record["base_price"], record["sale_price"], record["discount_pct"]) == ("EA Sports FC 24 - 12000 FC Points", "EA App", 100.0, 15.99, 84)


def test_a_deal_needs_two_prices_a_real_discount_and_stock() -> None:
    syberia, *_others = selection()
    product = common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html"))

    assert keys.build_record(syberia, {**product, "regular_price": None}) is None  # no regular price stated
    assert keys.build_record(syberia, {**product, "price": 13.0}) is None  # no discount
    assert keys.build_record(syberia, {**product, "in_stock": False}) is None


def test_the_run_reads_the_selection_then_the_page_of_each_game(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = keys_site()
    wire(monkeypatch, site, NOW)

    keys.main()

    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES, FC_POINTS]
    records = _records(root, keys.OUTPUT_NAME)
    assert [(r["title"], r["base_price"], r["sale_price"], r["discount_pct"]) for r in records] == [
        ("Syberia 2", 13, 0.99, 92),
        ("EA Sports FC 24 - 12000 FC Points", 100.0, 15.99, 84),
        ("Little Nightmares III Deluxe Edition", 60.0, 24.99, 58),
    ]
    assert all(r["first_detected_at"] == NOW == r["last_seen_at"] and r["sale_end"] == "2026-11-28" for r in records)
    assert (root / "data" / "games" / f"{keys.OUTPUT_NAME}.csv").exists()
    assert not list((root / "data" / "games").glob("*.partial"))


def test_the_product_budget_of_a_run_is_a_ceiling(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = keys_site()
    monkeypatch.setattr(keys, "MAX_PRODUCTS", 2)
    wire(monkeypatch, site, NOW)

    keys.main()

    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES]
    assert len(_records(root, keys.OUTPUT_NAME)) == 2


def test_first_detected_at_of_a_deal_survives_the_next_run(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    site = keys_site()
    wire(monkeypatch, site, NOW)
    keys.main()
    # Next day: only Syberia 2 is still on sale
    for url in (LITTLE_NIGHTMARES, FC_POINTS):
        del site.pages[url]
    site.pages[keys.DAILY_DEALS_URL] = '<div class="listing-items search"><article class="item">' + '<a class="cover " href="' + SYBERIA + '" title="Syberia 2 - PC & Mac (Steam)"></a><div class="title" title="Syberia 2 - PC & Mac (Steam)"></div><div class="discount"> -92% </div><div class=" price "> 0.99&nbsp;€ </div></article></div>'
    wire(monkeypatch, site, LATER)

    keys.main()

    records = _records(root, keys.OUTPUT_NAME)
    assert [(r["title"], r["first_detected_at"], r["last_seen_at"]) for r in records] == [("Syberia 2", NOW, LATER)]


def test_a_selection_whose_tiles_state_no_deal_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The listing holds tiles and not one is a deal: a failed run, not a day without a deal.

    Rewritten on 2026-12-05: it used to pin exit 0 for the same page, and the run said "no deal to record".
    """
    site = Site()
    site.pages[keys.DAILY_DEALS_URL] = ig_listing(ig_tile(SYBERIA, "Syberia 2 - PC & Mac (Steam)"))  # a tile with neither a discount nor a price
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1  # the scheduler counts a selection without a readable deal as failed
    assert "Key shop deals ETL failed: SourceError: Instant Gaming: the selection holds 1 tiles and none states a discount and a price" in caplog.text  # the count as the family writes it (see parse_ig_tiles); the class of the error is named (T-410)
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [keys.DAILY_DEALS_URL]  # no product page is asked for
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_selection_without_a_tile_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The listing is there and holds nothing: an answer, with the previous file kept and exit 0."""
    site = Site()
    site.pages[keys.DAILY_DEALS_URL] = ig_listing()
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING):
        keys.main()  # not a failed run: the exit code is 0

    assert "No key shop deals to record" in caplog.text and _error_lines(caplog) == []  # an answer, said once at WARNING: nothing failed
    assert site.calls == [keys.DAILY_DEALS_URL]
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_selection_answered_with_another_page_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shop answers 200 with a page that is not the selection: a failed run, not a day without a deal."""
    site = Site()
    site.pages[keys.DAILY_DEALS_URL] = "<html><body>a maintenance page</body></html>"
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1  # the scheduler counts an unreadable shop as failed
    assert "Key shop deals ETL failed: SourceError: Instant Gaming: the page holds no listing" in caplog.text
    assert site.calls == [keys.DAILY_DEALS_URL]  # no product page is asked for
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


# --- Key shops: the second stage, the page of each discounted tile (T-394) ---
#
# The stage reads one page per discounted tile and can come back with no record at all. Three situations end there,
# and only one of them is an answer: a request that failed, a page that is not a product, and pages that were read
# and state no deal. The last one used to end with "No key shop deals to record" and the exit code 0.


@pytest.mark.parametrize(("refusal", "line"), [("refused", "SourceRefused: HTTP 403"), ("down", "SourceError: no answer (ConnectionError)")], ids=["the page answers 403", "the page does not answer"])
def test_a_failed_request_for_a_game_page_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, refusal: str, line: str) -> None:
    """A request that failed is a failed run: the exit code is 1, one line names the type of the error and the status, the previous file is kept."""
    site = keys_site()
    setattr(site, refusal, LITTLE_NIGHTMARES)
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1
    assert _error_lines(caplog) == [f"Key shop deals ETL failed: {line}"] and all(record.exc_info is None for record in caplog.records)
    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES]  # the refusal ends the run at once
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_game_page_without_its_product_model_fails_the_run_and_keeps_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shop answers 200 with a page that is not the one that states the product."""
    site = keys_site()
    site.pages[LITTLE_NIGHTMARES] = "<html><body>a maintenance page</body></html>"
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1
    title = next(tile["title"] for tile in selection() if tile["url"] == LITTLE_NIGHTMARES)
    assert _error_lines(caplog) == [f"Key shop deals ETL failed: SourceError: Instant Gaming: {title} has no product model"]  # the game by its title: never the address of its page (T-410)
    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES]
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_discounted_tiles_whose_pages_state_no_deal_fail_the_run_and_keep_the_last_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The selection holds deals, every page of a game was read, and not one states a deal: a failed run (T-394).

    The product model of the pages stopped naming its regular price. The run used to end with "No key shop deals to
    record" and the exit code 0, and the cycle said SUCCESS over a file nothing had renewed.
    """
    site = keys_site()
    for url in (SYBERIA, LITTLE_NIGHTMARES, FC_POINTS):
        site.pages[url] = site.pages[url].replace('"retail":', '"renamed":')  # the field of the regular price, renamed by the shop
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1  # the scheduler counts a selection whose pages state no deal as failed
    assert _error_lines(caplog) == ["Key shop deals ETL failed: SourceError: Instant Gaming: the selection holds 3 discounted tiles and not one of their pages states a deal"]
    assert all(record.exc_info is None for record in caplog.records)
    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES, FC_POINTS]  # every page was read: the run gives up on what it read, not on a request
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


def test_a_deal_among_pages_that_state_none_still_makes_the_run(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """One page states a deal: the run is a run, with the games whose page stated none left out."""
    site = keys_site()
    for url in (LITTLE_NIGHTMARES, FC_POINTS):
        site.pages[url] = site.pages[url].replace('"retail":', '"renamed":')
    wire(monkeypatch, site, NOW)

    keys.main()  # no SystemExit

    assert site.calls == [keys.DAILY_DEALS_URL, SYBERIA, LITTLE_NIGHTMARES, FC_POINTS]
    assert [record["title"] for record in _records(root, keys.OUTPUT_NAME)] == ["Syberia 2"]


def test_a_page_that_states_what_the_shape_refuses_fails_the_run_with_the_field_and_nothing_else(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shape every key-shop source writes refuses the record: a failed run whose line says the field and what it asks (T-394).

    The page states a currency the shape does not take. The run used to fail the same way, printing pydantic's
    message twice (in the line and in its traceback): several lines, the refused value repeated, and the address
    of its documentation. The frames of the error still follow its line (T-410), with the line alone in front.
    """
    site = keys_site()
    site.pages[SYBERIA] = site.pages[SYBERIA].replace('itemprop="priceCurrency" content="EUR"', 'itemprop="priceCurrency" content="Euros"')
    previous = root / "data" / "games" / f"{keys.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]')
    wire(monkeypatch, site, NOW)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        keys.main()

    assert excinfo.value.code == 1
    line = "Key shop deals ETL failed: ValueError: currency: not an ISO 4217 currency code: Euros"
    (failed,) = [record for record in caplog.records if record.levelno == logging.ERROR]  # one record: the line, then the frames
    # The frames follow the line in the text of the record (T-410): the record carries no traceback object, which quotes every message of the chain
    printed = failed.getMessage()
    assert failed.exc_info is None and printed.startswith(line + "\nTraceback (most recent call last):\n")
    assert "validation error" not in printed and "http" not in printed  # nothing of pydantic's framing, in either
    assert previous.read_bytes() == b'[{"deal_id": "instant-gaming:1245", "title": "the previous file"}]'  # byte-identical
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{keys.OUTPUT_NAME}.json"]  # nothing new: no .partial, no csv


# --- The wiring: the cycle runs each script, the API lists each file, the freshness watcher dates its items ---
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
TRACKER_FILES = {
    "eshop_jp": ("games_get_eshop_jp.py", "eshop_jp_deals.json"),
    "key_shops": ("games_get_key_shops.py", "key_shop_deals.json"),
    "gift_cards": ("games_get_gift_cards.py", "gift_card_deals.json"),
}


def test_each_tracker_is_in_the_cycle_the_api_and_the_freshness_watcher() -> None:
    import run_all_etl_orchestrator as orch
    from src.services.data_loader import GAMES_SOURCES_CONFIG
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    for key, (script, file_name) in TRACKER_FILES.items():
        assert f"src/etl/games/{script}" in orch.ETL_SCRIPTS  # an unlisted script never runs in production
        assert Path(GAMES_SOURCES_CONFIG[key]["path"]).name == file_name
        entry = next(source for source in SOURCE_FILES if source["path"] == f"games/{file_name}")
        assert entry["content_date"] == "last_seen_at"  # the field every tracker record carries


def test_the_freshness_watcher_judges_a_tracker_by_when_its_items_were_seen(tmp_path: Path) -> None:
    """A file restored from a backup is new on disk; the age of its items is what the watcher reports."""
    from src.watchers import data_freshness_watcher as watcher

    entry = next(source for source in watcher.SOURCE_FILES if source["path"] == "games/eshop_jp_deals.json")
    seen = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
    prices = eshop.parse_prices(json.loads(fixture("eshop_jp_price_api.json")))
    records = common.stamp_records(eshop.build_records(eshop.parse_listing_page(fixture("eshop_jp_sale_listing.html")), prices), "nsuid", [], seen.isoformat())
    path = tmp_path / "games" / "eshop_jp_deals.json"
    path.parent.mkdir()
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    now = seen + timedelta(hours=30)
    restored = (seen + timedelta(hours=29)).timestamp()  # on disk for an hour: fresh by the age of the file alone
    os.utime(path, (restored, restored))

    record = watcher.assess_freshness([entry], data_dir=tmp_path, now=now.timestamp())["sources"][0]

    assert (record["status"], record["age_hours"], record["content_age_hours"]) == ("stale", 30.0, 30.0)
