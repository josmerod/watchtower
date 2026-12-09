"""The price watch (T-145): the adapters over the saved answers, the once-a-day state, the history, the run and its alerts.

Nothing here reaches the network: the fetcher is a function that answers from fixtures/. Each fixture is a trim of a
page the site served on 2026-12-01 to one polite request of the tool's User-Agent (see the docstring of each
adapter). Every file goes under tmp_path, never data/.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from src.alerts import rules_store
from src.etl.previous_file import ENDS_HERE
from src.etl.price_watch import common, history, state
from src.etl.price_watch import price_watch_etl as etl
from src.etl.price_watch.adapters import camelcamelcamel, chollometro, shopmania
from src.etl.price_watch.adapters.base import Adapter, Offer
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.price_watch import Condition, WatchProduct
from Tests.etl import etl_log_types_support as s

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(hours=2)
TOMORROW = NOW + timedelta(hours=26)
DAY, NEXT_DAY = "2026-12-01", "2026-12-02"

CHOLLOMETRO = "https://www.chollometro.com/search?q=logitech+mx+keys+s"
CAMEL = "https://es.camelcamelcamel.com/product/B0BJTZKLVF"
SHOPMANIA = "https://www.shopmania.es/shopping?q=logitech+m705"
PAGES = {CHOLLOMETRO: "price_watch_chollometro_search.html", CAMEL: "price_watch_camel_product_es.html", SHOPMANIA: "price_watch_shopmania_listing.html"}

LIST = [
    {"id": "mx-keys-s", "name": "Logitech MX Keys S", "condition": "new", "target_price": 80.0, "currency": "EUR", "platforms": {"chollometro": "logitech mx keys s", "amazon": "B0BJTZKLVF"}},
    {"id": "m705", "name": "Logitech M705", "target_price": 40.0, "currency": "EUR", "platforms": {"shopmania": "logitech m705"}},
]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def products(entries=LIST) -> list[WatchProduct]:
    return [WatchProduct.model_validate(entry) for entry in entries]


class Fetcher:
    """What the ETL asks: every call is recorded, answered from PAGES, refused where told.

    A page of ``pages`` is the name of a fixture or the HTML itself (a page built for one assertion).
    """

    def __init__(self, refused: set[str] | None = None, pages: dict[str, str] | None = None, status: int = 403) -> None:
        self.calls: list[str] = []
        self.refused = refused or set()
        self.pages = {**PAGES, **(pages or {})}
        self.status = status  # the status every refused address answers

    def reset(self) -> None:
        self.calls.clear()

    def __call__(self, url: str, pause: float = 0) -> str:
        self.calls.append(url)
        if url in self.refused:
            refusal = common.SourceRefused(f"{url}: HTTP {self.status}")
            refusal.status = self.status  # set here, not in the constructor: the double works before and after the status was part of it
            raise refusal
        page = self.pages.get(url, "price_watch_camel_home.html")
        return page if page.lstrip().startswith("<") else fixture(page)


FETCH = Fetcher()


@pytest.fixture
def fetch() -> Fetcher:
    FETCH.reset()
    return FETCH


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project root under tmp_path: every path the ETL resolves goes there."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def rules(root: Path) -> Path:
    return root / "data" / "alerts" / "rules.json"


def write_list(root: Path, entries=LIST) -> Path:
    path = root / "data" / "price_watch" / "products.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"products": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def snapshot(root: Path) -> dict:
    return json.loads((root / "data" / "price_watch" / "price_watch_latest.json").read_text(encoding="utf-8"))


def row_of(rows: list[dict], product_id: str, platform: str) -> dict:
    return next(row for row in rows if row["product_id"] == product_id and row["platform"] == platform)


def history_lines(data: Path, product_id: str) -> list[dict]:
    return [json.loads(line) for line in (data / "history" / f"{product_id}.json").read_text(encoding="utf-8").splitlines()]


# --- The amounts ---


@pytest.mark.parametrize(
    "text, expected",
    [("29,99€", 29.99), ("$25.59 (Nov 30, 2026)", 25.59), ("17,00 €", 17.0), ("1.234,56", 1234.56), ("45.39", 45.39), (79.99, 79.99), ("-", None), (None, None), ("", None), (True, None)],
)
def test_to_amount_reads_what_the_sites_write(text, expected):
    assert common.to_amount(text) == expected


# --- Chollometro ---


class TestChollometro:
    """The search page: a deal's record is JSON in a data-vue3 attribute."""

    def test_the_address_of_a_search_and_of_a_saved_search(self):
        assert chollometro.ADAPTER.url_for("logitech mx keys s") == "https://www.chollometro.com/search?q=logitech+mx+keys+s"
        saved = "https://www.chollometro.com/search?q=teclado&order=top"
        assert chollometro.ADAPTER.url_for(saved) == saved

    def test_only_the_active_deals_are_offers_with_their_temperature_and_merchant(self):
        offers = chollometro.ADAPTER.offers(fixture("price_watch_chollometro_search.html"), "logitech mx keys s", Condition.NEW)
        assert [(o.price, o.title, o.detail) for o in offers] == [(79.99, "Logitech MX Keys S Teclado inalámbrico", "309,57° · Amazon"), (82.0, "Logitech MX Keys S", "346,02° · Amazon")]
        assert offers[0].url == "https://www.chollometro.com/ofertas/logitech-mx-keys-s-teclado-inalambrico-2090409"
        assert all(o.condition == "new" and o.currency is None for o in offers)

    def test_an_expired_or_gone_deal_is_left_out_even_when_it_is_cheaper(self):
        # 1994254 is 56,60 € second hand and expired; 1858753 is gone; 2007706 is expired
        assert [o.price for o in chollometro.ADAPTER.offers(fixture("price_watch_chollometro_search.html"), "x", Condition.EITHER)] == [79.99, 82.0]

    def test_a_product_wanted_used_gets_nothing_from_a_deals_site(self):
        assert chollometro.ADAPTER.offers(fixture("price_watch_chollometro_search.html"), "x", Condition.USED) == []

    def test_a_page_without_deals_gives_no_offer(self):
        assert chollometro.ADAPTER.offers("<html><body>Nada por aquí</body></html>", "x", Condition.EITHER) == []

    def test_a_search_without_results_gives_no_offer_however_hot_the_deals_it_shows_are(self):
        """The page of a search without results keeps the list container and fills it with «Los chollos más votados de hoy»: deals of the
        whole site (a flight, a cat tree, a TV, a sofa) whose records have the shape of a search result. They sit in ``div`` cards while a
        result is an ``article``: only the articles are read."""
        page = fixture("price_watch_chollometro_empty.html")
        assert chollometro.ADAPTER.offers(page, "zzqxwv7 invented term", Condition.EITHER) == []
        assert chollometro.ADAPTER.nothing_message(page, "x") == "Sin chollos activos"

    def test_the_search_page_is_the_one_page_the_adapter_reads(self):
        """A page this adapter reads says ``search`` on its root and, when its deals sit outside the articles, that the search is empty.
        Another site's page or a bare text served with 200 is not read: it holds no answer about the product."""
        adapter = chollometro.ADAPTER
        assert adapter.recognizes(fixture("price_watch_chollometro_search.html")) is True
        assert adapter.recognizes(fixture("price_watch_chollometro_empty.html")) is True  # a search without results says so
        assert adapter.recognizes(fixture("price_watch_camel_home.html")) is False
        assert adapter.recognizes("<html><body>Un instante…</body></html>") is False
        unmarked = fixture("price_watch_chollometro_empty.html").replace('id="threadListingEmptyPortal"', 'id="something_else"')
        assert adapter.recognizes(unmarked) is False  # deals on the page, none where a result sits, and no empty search: a markup the adapter does not know


# --- Amazon through camelcamelcamel ---


class TestCamel:
    """The product page: a table of Lowest Ever, Highest Ever, Current and Average per price type."""

    def test_the_address_of_an_asin_on_the_spanish_site(self):
        assert camelcamelcamel.ADAPTER.url_for("B0BJTZKLVF") == "https://es.camelcamelcamel.com/product/B0BJTZKLVF"

    def test_the_table_of_the_us_page_gives_an_offer_per_price_type_with_a_current_price(self):
        offers = camelcamelcamel.ADAPTER.offers(fixture("price_watch_camel_product_us.html"), "B0BJTZKLVF", Condition.EITHER)
        # Amazon's row has no Lowest Ever in this capture (dashes); the third-party-new row does
        assert [(o.price, o.detail, o.source_lowest, o.seen, o.currency) for o in offers] == [(25.59, "Amazon", None, "2026-11-30", "USD"), (25.59, "Terceros (nuevo)", 25.59, "2026-11-30", "USD")]
        assert offers[0].url == "https://camelcamelcamel.com/product/B0BJTZKLVF"
        assert offers[0].title.startswith("Lanpn Photo Album")

    def test_the_spanish_page_reads_euros_and_leaves_the_empty_cells_alone(self):
        offers = camelcamelcamel.ADAPTER.offers(fixture("price_watch_camel_product_es.html"), "B0BJTZKLVF", Condition.NEW)
        assert [(o.price, o.detail, o.source_lowest, o.seen, o.currency) for o in offers] == [(29.99, "Terceros (nuevo)", None, "2025-06-29", "EUR")]

    def test_new_keeps_amazon_and_third_party_new_and_used_keeps_the_used_row(self):
        page = fixture("price_watch_camel_product_us.html").replace("<td>\n                            -\n                        </td>", "<td>$9.99</td>")
        assert [o.detail for o in camelcamelcamel.ADAPTER.offers(page, "x", Condition.NEW)] == ["Amazon", "Terceros (nuevo)"]
        assert [o.detail for o in camelcamelcamel.ADAPTER.offers(page, "x", Condition.USED)] == ["Terceros (usado)"]
        assert [o.detail for o in camelcamelcamel.ADAPTER.offers(page, "x", Condition.EITHER)] == ["Amazon", "Terceros (nuevo)", "Terceros (usado)"]

    def test_an_asin_camel_does_not_track_lands_on_its_home_page_and_gives_no_offer(self):
        assert camelcamelcamel.ADAPTER.offers(fixture("price_watch_camel_home.html"), "B0...", Condition.EITHER) == []

    def test_the_product_page_is_recognized_by_its_price_table_and_the_home_page_is_not(self):
        """The page this adapter reads carries the table of the price types. The home page, where an ASIN camel does not track lands, and
        a block page served with 200 carry none: they say nothing about the product."""
        adapter = camelcamelcamel.ADAPTER
        assert adapter.recognizes(fixture("price_watch_camel_product_es.html")) is True
        assert adapter.recognizes(fixture("price_watch_camel_product_us.html")) is True
        assert adapter.recognizes(fixture("price_watch_camel_home.html")) is False
        assert adapter.recognizes("<html><body>Un instante…</body></html>") is False


# --- ShopMania ---


class TestShopMania:
    """A model name lands on the product page: one offer row per shop. A listing names several products."""

    def test_the_address_of_a_search_and_of_a_saved_one(self):
        assert shopmania.ADAPTER.url_for("logitech m705") == SHOPMANIA
        assert shopmania.ADAPTER.url_for("https://www.shopmania.es/brand/logitech") == "https://www.shopmania.es/brand/logitech"

    def test_the_product_page_gives_one_offer_per_shop_and_leaves_the_similar_products_alone(self):
        offers = shopmania.ADAPTER.offers(fixture("price_watch_shopmania_product.html"), "logitech m705", Condition.NEW)
        # 37,00 € on the same page is a similar product (Cherry G83-6105), not an offer of the M705
        assert [(o.price, o.title, o.detail) for o in offers] == [(35.0, "Raton Logitech 910001949", "droitek.com · En stock"), (41.0, "Logitech Wireless Mouse M705 Plata", "Izarmicro.net")]
        assert all(o.url == "https://www.shopmania.es/teclados-y-ratones/p-logitech-m705-189516062" and o.currency == "EUR" and o.condition == "new" for o in offers)

    def test_on_a_listing_only_the_single_card_that_matches_every_word_counts(self):
        page = fixture("price_watch_shopmania_listing.html")
        offers = shopmania.ADAPTER.offers(page, "logitech m705", Condition.NEW)
        assert [(o.price, o.title, o.detail) for o in offers] == [(35.0, "Logitech M705", "2 ofertas")]
        assert offers[0].url == "https://www.shopmania.es/teclados-y-ratones/p-logitech-m705-189516062"
        assert shopmania.ADAPTER.offers(page, "logitech", Condition.NEW) == []  # three cards match: no product is named
        assert shopmania.ADAPTER.nothing_message(page, "logitech") == "Varios productos coinciden en ShopMania: afina la búsqueda"
        assert shopmania.ADAPTER.nothing_message(page, "mx keys") == "Sin resultados en ShopMania"

    def test_a_search_without_results_gives_no_offer(self):
        assert shopmania.ADAPTER.offers(fixture("price_watch_shopmania_empty.html"), "logitech mx keys", Condition.EITHER) == []

    def test_a_product_page_a_listing_and_an_empty_search_are_recognized_and_no_other_page_is(self):
        """The three pages this adapter reads each carry what it parses: the offer rows, the cards of a listing, the container of the
        results. Another site's page or a bare text served with 200 says nothing about the product."""
        adapter = shopmania.ADAPTER
        for name in ("price_watch_shopmania_product.html", "price_watch_shopmania_listing.html", "price_watch_shopmania_empty.html"):
            assert adapter.recognizes(fixture(name)) is True
        assert adapter.recognizes(fixture("price_watch_camel_home.html")) is False
        assert adapter.recognizes("<html><body>Un instante…</body></html>") is False


# --- The HTTP call ---


class Answer:
    def __init__(self, status: int, text: str = "<html></html>") -> None:
        self.status_code = status
        self.content = text.encode("utf-8")


def test_fetch_sends_the_tool_name_and_never_retries_a_refusal(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple] = []

    def get(url, headers=None, timeout=None):
        calls.append((url, headers, timeout))
        return Answer(403)

    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(common.SourceRefused, match="HTTP 403"):
        common.fetch("https://example.test/x", pause=0)
    assert len(calls) == 1
    assert calls[0][1]["User-Agent"] == "Watchtower/1.0 (https://github.com/josmerod/watchtower)"
    assert calls[0][2] == common.REQUEST_TIMEOUT


def test_fetch_raises_source_error_when_nobody_answers(monkeypatch: pytest.MonkeyPatch):
    def get(url, headers=None, timeout=None):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(common.SourceError, match="no answer"):
        common.fetch("https://example.test/x", pause=0)


def test_a_refusal_carries_its_status_and_a_silence_carries_none(monkeypatch: pytest.MonkeyPatch):
    """The run decides by the status whether a platform refused (403, 429) or one address is gone: the exception says which it was."""
    monkeypatch.setattr(requests, "get", lambda url, headers=None, timeout=None: Answer(429))
    with pytest.raises(common.SourceRefused) as refused:
        common.fetch("https://example.test/x", pause=0)
    assert (refused.value.status, str(refused.value)) == (429, "https://example.test/x: HTTP 429")

    def get(url, headers=None, timeout=None):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(common.SourceError) as silent:
        common.fetch("https://example.test/x", pause=0)
    assert silent.value.status is None and not isinstance(silent.value, common.SourceRefused)


# --- The once-a-day state ---


def test_chollometro_is_due_every_cycle_and_the_others_once_a_utc_day():
    today = NOW.isoformat()
    assert state.is_due("chollometro", today, NOW) is True
    assert state.is_due("amazon", today, NOW) is False
    assert state.is_due("amazon", (NOW - timedelta(days=1)).isoformat(), NOW) is True
    assert state.is_due("amazon", None, NOW) is True  # the first run after a deploy checks everything
    assert state.is_due("amazon", "not a date", NOW) is True


def test_the_state_file_round_trips_and_a_damaged_one_dates_nothing_and_says_it(root: Path, caplog: pytest.LogCaptureFixture):
    """The state only paces the requests: a damaged one is no error, everything is read again in that run, and one line at WARNING says so (T-496).
    Until 2026-12-09 it said nothing."""
    path = root / "s.json"
    state.write_state(path, state.record(state.record({}, "mx", "amazon", NOW), "mx", "chollometro", LATER))
    assert state.read_state(path) == {"mx/amazon": NOW.isoformat(), "mx/chollometro": LATER.isoformat()}
    path.write_text("{broken", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=state.logger.name):
        assert state.read_state(path) == {}
        assert state.read_state(root / "missing.json") == {}

    said = "The state of the price watch could not be read (JSONDecodeError: " + _what_the_decoder_says("{broken") + "): every product and platform is read in this run"
    assert [record.getMessage() for record in caplog.records] == [said]  # the missing file is the first run: nothing loud


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def _refuses_to_open(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Make the system refuse to open ``path``, and no other file."""
    read_text = Path.read_text

    def refusing(this_path: Path, *args: object, **keywords: object) -> str:
        if this_path == path:
            raise PermissionError("denied")
        return read_text(this_path, *args, **keywords)

    monkeypatch.setattr(Path, "read_text", refusing)


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, with its bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


# --- The history ---


def test_a_reading_of_a_new_day_is_appended_and_a_lower_one_of_the_same_day_too(root: Path):
    path = root / "history" / "mx-keys-s.json"
    assert history.append_reading(path, {"date": DAY, "platform": "amazon", "price": 79.99, "currency": "EUR"}) is True
    assert history.append_reading(path, {"date": DAY, "platform": "amazon", "price": 82.0, "currency": "EUR"}) is False  # not lower than the one of the day
    assert history.append_reading(path, {"date": DAY, "platform": "amazon", "price": 74.95, "currency": "EUR"}) is True
    assert history.append_reading(path, {"date": DAY, "platform": "chollometro", "price": 70.0, "currency": "EUR"}) is True  # the other platform has its own line
    assert history.append_reading(path, {"date": NEXT_DAY, "platform": "amazon", "price": 80.0, "currency": "EUR"}) is True
    assert [json.loads(line)["price"] for line in path.read_text(encoding="utf-8").splitlines()] == [79.99, 74.95, 70.0, 80.0]
    readings = history.read_history(path)
    assert history.lowest_price(readings, "amazon") == 74.95
    assert history.previous_reading(readings, "amazon") == {"date": NEXT_DAY, "platform": "amazon", "price": 80.0, "currency": "EUR"}  # the last line, whatever its day
    assert history.previous_reading(readings, "chollometro")["price"] == 70.0
    assert history.lowest_price(readings, "shopmania") is None
    assert history.previous_reading(readings, "shopmania") is None


def test_a_damaged_line_of_the_history_is_skipped_not_fatal(root: Path):
    """The file is appended to and never rewritten: a line a run that died left half written loses nothing else."""
    path = root / "h.json"
    path.write_text('{"date": "2026-11-30", "platform": "amazon", "price": 90.0}\nnot json\n{"date": "2026-12-01", "platform": "amazon", "price": 85.0}\n', encoding="utf-8")
    assert [r["price"] for r in history.read_history(path)] == [90.0, 85.0]
    assert history.read_history(root / "missing.json") == []


def test_a_history_that_cannot_be_opened_ends_its_reading_with_an_error(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """A history taken as empty makes the lowest price of the brief the price of today: a file that is there and cannot be read never is (T-496)."""
    path = root / "history" / "mx-keys-s.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"date": "2026-11-30", "platform": "amazon", "price": 90.0}\n', encoding="utf-8")
    _refuses_to_open(monkeypatch, path)

    with caplog.at_level(logging.WARNING, logger=history.logger.name), pytest.raises(ETLError) as caught:
        history.read_history(path)

    reason = f"The file of the run before (mx-keys-s.json) could not be read whole (PermissionError: denied): {ENDS_HERE}"
    assert error_text(caught.value) == f"ETLError: {reason}"
    assert [record.getMessage() for record in caplog.records] == [reason]


def test_a_history_that_cannot_be_read_ends_the_run_before_any_platform_is_asked(root: Path, fetch: Fetcher, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The history of the first product of the list cannot be opened: the cycle ends there, through ``main()``, no platform is asked, and neither the
    snapshot nor the state is written (T-496). Until 2026-12-09 the history was taken as empty and the run ended well."""
    write_list(root, [LIST[1], LIST[0]])
    data = root / "data" / "price_watch"
    (data / "history").mkdir(parents=True)
    held = data / "history" / "m705.json"
    held.write_text('{"date": "2026-11-30", "platform": "shopmania", "price": 41.0, "currency": "EUR"}\n', encoding="utf-8")
    _refuses_to_open(monkeypatch, held)
    before = _tree(data)

    with caplog.at_level(logging.WARNING, logger=common.logger.name):
        assert etl.main() == 1

    reason = f"The file of the run before (m705.json) could not be read whole (PermissionError: denied): {ENDS_HERE}"
    assert [(record.levelno, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING] == [(logging.ERROR, reason), (logging.ERROR, f"Price watch ETL failed: ETLError: {reason}")]
    assert fetch.calls == []
    assert _tree(data) == before


# --- The list ---


def test_without_the_list_the_run_skips_with_one_line_and_writes_nothing(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        assert etl.main() == 0
    assert [r.getMessage() for r in caplog.records] == ["Price watch ETL skipped: no products list at data/price_watch/products.json"]
    assert not (root / "data" / "price_watch").exists()


def test_a_list_that_is_not_json_fails_the_run(root: Path, caplog: pytest.LogCaptureFixture, fetch: Fetcher, monkeypatch: pytest.MonkeyPatch) -> None:
    write_list(root).write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(etl, "fetch", fetch)
    with caplog.at_level(logging.INFO):
        assert etl.main() == 1
    assert fetch.calls == []
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_an_entry_that_does_not_validate_is_skipped_with_a_line_and_the_others_run(root: Path, caplog: pytest.LogCaptureFixture, fetch: Fetcher) -> None:
    bad = {"id": "mx-keys-s", "name": "", "target_price": -1, "currency": "eur", "platforms": {}}
    upper = {"id": "K120", "name": "Upper case", "target_price": 20, "currency": "EUR", "platforms": {"shopmania": "logitech k120"}}
    path = write_list(root, [*LIST, bad, upper])
    with caplog.at_level(logging.WARNING):
        loaded = etl.load_products(path)
    assert sorted(p.id for p in loaded) == ["m705", "mx-keys-s"]
    assert sum("is not a valid entry" in r.getMessage() for r in caplog.records) == 2


def test_the_id_is_a_slug_a_file_can_be_named_with():
    with pytest.raises(ValueError, match="slug"):
        WatchProduct.model_validate({**LIST[0], "id": "2026-12-01"})
    with pytest.raises(ValueError, match="slug"):
        WatchProduct.model_validate({**LIST[0], "id": "MX Keys"})
    assert WatchProduct.model_validate({**LIST[0], "id": "b0bjtzklvf"}).condition == "new"  # the base model keeps the value


def test_an_unknown_platform_is_an_error_that_fails_the_run_and_the_others_are_read(root: Path, caplog: pytest.LogCaptureFixture, fetch: Fetcher, rules: Path) -> None:
    """A platform the list names and the ETL does not know (a typo) is logged as an error and fails the run: until T-381 it was a warning
    and exit 0. The other platforms of the product are read as usual, and what they read gets its alert."""
    entries = [{**LIST[1], "platforms": {"shopmania": "logitech m705", "ebay": "m705"}}]
    with caplog.at_level(logging.WARNING):
        result = etl.run_cycle(products(entries), now=NOW, fetcher=fetch, data_dir=root / "data" / "price_watch", rules_file=rules)

    assert fetch.calls == [SHOPMANIA]  # the known platform alone is asked
    assert (result.unknown, result.held, result.failed) == (["m705/ebay"], [], True)
    assert [row["platform"] for row in result.rows] == ["shopmania"]
    assert [r.getMessage() for r in caplog.records] == ["Logitech M705: the platform 'ebay' is unknown (known: chollometro, amazon, shopmania); its reading is not made and the run fails"]
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert [rule["id"] for rule in rules_store.load_rules(rules)] == ["price_m705"]  # no alert to protect: the alerts were synced


def test_an_offer_in_another_currency_than_the_target_is_not_compared(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    us = Fetcher(pages={CAMEL: "price_watch_camel_product_us.html"})
    with caplog.at_level(logging.WARNING):
        result = etl.run_cycle(products([LIST[0]]), now=NOW, fetcher=us, data_dir=root / "data" / "price_watch")
    camel = row_of(result.rows, "mx-keys-s", "amazon")
    assert (camel["price"], camel["under_target"], camel["detail"]) == (None, False, "En otra divisa (USD)")
    assert any("USD" in r.getMessage() for r in caplog.records)


def test_the_shopmania_product_page_quotes_the_cheapest_shop_under_its_own_name(root: Path, rules: Path) -> None:
    shop_page = Fetcher(pages={SHOPMANIA: "price_watch_shopmania_product.html"})
    result = etl.run_cycle(products([LIST[1]]), now=NOW, fetcher=shop_page, data_dir=root / "data" / "price_watch", rules_file=rules)
    shop = row_of(result.rows, "m705", "shopmania")
    assert (shop["price"], shop["title"], shop["detail"], shop["under_target"]) == (35.0, "Raton Logitech 910001949", "droitek.com · En stock", True)
    assert shop["url"] == "https://www.shopmania.es/teclados-y-ratones/p-logitech-m705-189516062"


def test_a_lookup_that_names_several_products_gives_no_price_and_says_why(root: Path) -> None:
    broad = products([{**LIST[1], "platforms": {"shopmania": "logitech"}}])  # the brand listing: three cards match
    brand = Fetcher(pages={"https://www.shopmania.es/shopping?q=logitech": "price_watch_shopmania_listing.html"})
    result = etl.run_cycle(broad, now=NOW, fetcher=brand, data_dir=root / "data" / "price_watch")
    shop = row_of(result.rows, "m705", "shopmania")
    assert (shop["price"], shop["under_target"], shop["detail"]) == (None, False, "Varios productos coinciden en ShopMania: afina la búsqueda")


# --- A run ---


def test_the_first_run_checks_everything_and_writes_history_snapshot_state_and_alerts(root: Path, fetch: Fetcher, rules: Path) -> None:
    list_path = write_list(root)
    before = list_path.read_bytes()
    result = etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=root / "data" / "price_watch", rules_file=rules)
    assert sorted(fetch.calls) == sorted([CHOLLOMETRO, CAMEL, SHOPMANIA])  # one request per product and platform
    assert (result.asked, result.answered, result.refused, result.written, result.failed) == (3, 3, [], True, False)

    chollo, camel, shop = row_of(result.rows, "mx-keys-s", "chollometro"), row_of(result.rows, "mx-keys-s", "amazon"), row_of(result.rows, "m705", "shopmania")
    assert (chollo["price"], chollo["previous_price"], chollo["lowest_ever"], chollo["under_target"], chollo["date"], chollo["checked_at"]) == (79.99, None, 79.99, True, DAY, NOW.isoformat())
    assert chollo["url"] == "https://www.chollometro.com/ofertas/logitech-mx-keys-s-teclado-inalambrico-2090409"
    assert chollo["detail"] == "309,57° · Amazon"
    assert (camel["price"], camel["lowest_ever"], camel["source_lowest"], camel["detail"], camel["under_target"]) == (29.99, 29.99, None, "Terceros (nuevo) · visto 2025-06-29", True)
    assert (shop["price"], shop["detail"], shop["under_target"]) == (35.0, "2 ofertas", True)

    assert [(line["platform"], line["price"], line["date"]) for line in history_lines(root / "data" / "price_watch", "mx-keys-s")] == [("chollometro", 79.99, DAY), ("amazon", 29.99, DAY)]
    assert snapshot(root)["rows"] == result.rows
    assert state.read_state(root / "data" / "price_watch" / "etl_state.json") == {"m705/shopmania": NOW.isoformat(), "mx-keys-s/amazon": NOW.isoformat(), "mx-keys-s/chollometro": NOW.isoformat()}
    assert list_path.read_bytes() == before  # the list is the user's: the ETL never writes it

    stored = {r["id"]: r for r in rules_store.load_rules(rules)}
    assert sorted(stored) == ["price_m705", "price_mx-keys-s"]
    top = stored["price_mx-keys-s"]
    assert top["description"] == "Logitech MX Keys S a 29,99 € en Amazon (camelcamelcamel) (objetivo 80,00 €); también en Chollometro"
    assert (top["name"], top["severity"], top["status"], top["source"], top["source_key"], top["auto_managed"]) == ("Precio: Logitech MX Keys S", "medium", "under-target", "price_watch", "mx-keys-s", True)
    assert stored["price_m705"]["description"] == "Logitech M705 a 35,00 € en ShopMania (objetivo 40,00 €)"


def test_the_same_day_only_chollometro_is_asked_again_and_the_others_keep_their_row(root: Path, fetch: Fetcher, rules: Path) -> None:
    data = root / "data" / "price_watch"
    first = etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    fetch.reset()
    second = etl.run_cycle(products(), now=LATER, fetcher=fetch, data_dir=data, rules_file=rules)
    assert fetch.calls == [CHOLLOMETRO]
    assert (second.asked, second.answered, second.written) == (1, 1, True)
    assert row_of(second.rows, "mx-keys-s", "amazon") == row_of(first.rows, "mx-keys-s", "amazon")  # carried over as it was
    assert row_of(second.rows, "m705", "shopmania") == row_of(first.rows, "m705", "shopmania")
    chollo = row_of(second.rows, "mx-keys-s", "chollometro")
    assert (chollo["checked_at"], chollo["previous_price"], chollo["lowest_ever"]) == (LATER.isoformat(), 79.99, 79.99)
    assert len(rules_store.load_rules(rules)) == 2  # no second alert for a product still under target


def test_the_next_day_everything_is_asked_and_the_history_tells_what_it_saw(root: Path, fetch: Fetcher, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    fetch.reset()
    third = etl.run_cycle(products(), now=TOMORROW, fetcher=fetch, data_dir=data, rules_file=rules)
    assert sorted(fetch.calls) == sorted([CHOLLOMETRO, CAMEL, SHOPMANIA])
    assert (row_of(third.rows, "mx-keys-s", "amazon")["previous_price"], row_of(third.rows, "mx-keys-s", "amazon")["lowest_ever"]) == (29.99, 29.99)
    assert row_of(third.rows, "mx-keys-s", "amazon")["date"] == NEXT_DAY
    assert [(line["platform"], line["date"]) for line in history_lines(data, "mx-keys-s")] == [("chollometro", DAY), ("amazon", DAY), ("chollometro", NEXT_DAY), ("amazon", NEXT_DAY)]


def test_a_lower_price_the_same_day_is_appended_and_a_higher_one_is_not(root: Path, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    lower = Fetcher(pages={CHOLLOMETRO: fixture_text_with_price(69.99)})
    second = etl.run_cycle(products(), now=LATER, fetcher=lower, data_dir=data, rules_file=rules)
    chollo = row_of(second.rows, "mx-keys-s", "chollometro")
    assert (chollo["price"], chollo["previous_price"], chollo["lowest_ever"]) == (69.99, 79.99, 69.99)
    assert [line["price"] for line in history_lines(data, "mx-keys-s")] == [79.99, 29.99, 69.99]
    higher = Fetcher(pages={CHOLLOMETRO: fixture_text_with_price(75.0)})
    third = etl.run_cycle(products(), now=LATER + timedelta(hours=1), fetcher=higher, data_dir=data, rules_file=rules)
    assert (row_of(third.rows, "mx-keys-s", "chollometro")["price"], row_of(third.rows, "mx-keys-s", "chollometro")["lowest_ever"]) == (75.0, 69.99)
    assert [line["price"] for line in history_lines(data, "mx-keys-s")] == [79.99, 29.99, 69.99]


def fixture_text_with_price(price: float) -> str:
    """The Chollometro fixture with every active deal at ``price``: a page built for one assertion, not a capture."""
    return fixture("price_watch_chollometro_search.html").replace('"price":79.99', f'"price":{price}').replace('"price":82,', f'"price":{price},')


def test_a_reading_without_an_offer_keeps_the_previous_price_and_appends_nothing(root: Path, fetch: Fetcher, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    gone = Fetcher(pages={CHOLLOMETRO: "price_watch_chollometro_empty.html"})  # the search has no deal any more, and its page says so
    second = etl.run_cycle(products(), now=LATER, fetcher=gone, data_dir=data, rules_file=rules)
    chollo = row_of(second.rows, "mx-keys-s", "chollometro")
    assert (chollo["price"], chollo["previous_price"], chollo["under_target"], chollo["detail"]) == (None, 79.99, False, "Sin chollos activos")
    assert [line["platform"] for line in history_lines(data, "mx-keys-s")] == ["chollometro", "amazon"]
    assert sorted(r["id"] for r in rules_store.load_rules(rules)) == ["price_m705", "price_mx-keys-s"]  # Amazon is still under the target


def test_a_page_that_is_not_the_one_the_parser_needs_is_a_reading_refused_and_the_alert_stays(root: Path, fetch: Fetcher, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What a block page or a consent wall looks like to the parser: HTTP 200 and none of the blocks it needs. That is not a page without
    an offer — the reading did not happen. Until T-381 the price became None and the alert of the product resolved."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]  # of the keyboard only Amazon (29,99 €) is under the target
    etl.run_cycle(products(entries), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    before = rules.read_bytes()
    wall = Fetcher(pages={CAMEL: "<html><body><div class='challenge'><h1>Un instante…</h1></div></body>"})  # 200, and not the product page

    with caplog.at_level(logging.WARNING):
        second = etl.run_cycle(products(entries), now=TOMORROW, fetcher=wall, data_dir=data, rules_file=rules)

    assert (second.asked, second.answered, second.refused, second.written, second.failed) == (3, 2, ["mx-keys-s/amazon"], True, True)
    carried = row_of(second.rows, "mx-keys-s", "amazon")
    assert (carried["price"], carried["under_target"], carried["checked_at"]) == (29.99, True, NOW.isoformat())  # the row of the last reading, as it was
    assert snapshot(root)["rows"] == second.rows
    assert rules.read_bytes() == before  # the alert is neither resolved nor changed
    assert any("mx-keys-s/amazon" in r.getMessage() and "not the page the parser needs" in r.getMessage() for r in caplog.records)


def test_an_asin_camel_does_not_track_is_a_reading_refused_not_a_product_without_price(root: Path, rules: Path) -> None:
    """A wrong ASIN in the list lands on camel's home page, with 200: a reading that did not happen, reported as one, not a price of None
    and an alert that resolves."""
    data = root / "data" / "price_watch"
    untracked = Fetcher(pages={CAMEL: "price_watch_camel_home.html"})

    result = etl.run_cycle(products([{**LIST[0], "target_price": 75.0}]), now=NOW, fetcher=untracked, data_dir=data, rules_file=rules)  # the deal at 79,99 € is above the target

    assert (result.asked, result.answered, result.refused, result.failed) == (2, 1, ["mx-keys-s/amazon"], True)
    assert [row["platform"] for row in result.rows] == ["chollometro"]  # no row for a reading that did not happen
    assert [line["platform"] for line in history_lines(data, "mx-keys-s")] == ["chollometro"]
    assert rules_store.load_rules(rules) == []  # and no alert either: nothing under the target was read


def test_a_search_without_deals_gives_no_price_no_history_and_no_alert(root: Path, rules: Path) -> None:
    """At run level: a product whose Chollometro search has no result gets no price, no history line and no alert. The page shows the hottest
    deals of the day, and until T-381 the cheapest of them (a flight at 16 €) passed for the product's price and raised its alert."""
    invented = {"id": "invent-k", "name": "Invented Keyboard", "target_price": 50.0, "currency": "EUR", "platforms": {"chollometro": "logitech mx keys s"}}
    empty = Fetcher(pages={CHOLLOMETRO: "price_watch_chollometro_empty.html"})

    result = etl.run_cycle(products([invented]), now=NOW, fetcher=empty, data_dir=root / "data" / "price_watch", rules_file=rules)

    row = row_of(result.rows, "invent-k", "chollometro")
    assert (row["price"], row["under_target"], row["lowest_ever"], row["detail"], row["title"]) == (None, False, None, "Sin chollos activos", None)
    assert not (root / "data" / "price_watch" / "history" / "invent-k.json").exists()  # no offer was read: nothing to append
    assert rules_store.load_rules(rules) == []  # no alert for a deal that is not the product's


def test_a_refusal_keeps_the_previous_row_of_that_platform_and_fails_the_run(root: Path, fetch: Fetcher, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    data = root / "data" / "price_watch"
    first = etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    refused = Fetcher({CAMEL})
    with caplog.at_level(logging.WARNING):
        second = etl.run_cycle(products(), now=TOMORROW, fetcher=refused, data_dir=data, rules_file=rules)
    assert (second.asked, second.answered, second.refused, second.written, second.failed) == (3, 2, ["mx-keys-s/amazon"], True, True)
    assert row_of(second.rows, "mx-keys-s", "amazon") == row_of(first.rows, "mx-keys-s", "amazon")
    assert snapshot(root)["rows"] == second.rows
    assert state.read_state(data / "etl_state.json")["mx-keys-s/amazon"] == TOMORROW.isoformat()  # asked again tomorrow, not next cycle
    assert any("mx-keys-s/amazon" in r.getMessage() and "HTTP 403" in r.getMessage() for r in caplog.records)


# --- A platform that refuses is not asked again in the run ---


def on_amazon(number: int) -> dict:
    """An invented product watched on Amazon alone, at an invented ASIN that camel answers with its Spanish product page."""
    return {"id": f"invent-{number:02d}", "name": f"Invented {number:02d}", "target_price": 40.0, "currency": "EUR", "platforms": {"amazon": f"B0INVENT{number:02d}"}}


def camel_url(number: int) -> str:
    return f"https://es.camelcamelcamel.com/product/B0INVENT{number:02d}"


THREE_ON_AMAZON = [*(on_amazon(number) for number in (1, 2, 3)), LIST[1]]
CAMEL_PAGES = {camel_url(number): "price_watch_camel_product_es.html" for number in (1, 2, 3)}


@pytest.mark.parametrize("status", [403, 429])
def test_after_a_403_or_a_429_on_a_platform_its_other_readings_of_the_run_are_not_made(root: Path, status: int) -> None:
    """What the module promises: three invented products share Amazon, the first reading is refused with 403 or 429 and the other two are
    not asked — their previous rows stay in the snapshot and the platform is asked again tomorrow, not next cycle — while ShopMania is read."""
    data = root / "data" / "price_watch"
    first = etl.run_cycle(products(THREE_ON_AMAZON), now=NOW, fetcher=Fetcher(pages=CAMEL_PAGES), data_dir=data)
    refusing = Fetcher({camel_url(1)}, pages=CAMEL_PAGES, status=status)

    second = etl.run_cycle(products(THREE_ON_AMAZON), now=TOMORROW, fetcher=refusing, data_dir=data)

    assert refusing.calls == [camel_url(1), SHOPMANIA]  # one request to the platform that refused, not three
    assert (second.asked, second.answered, second.refused, second.skipped, second.written, second.failed) == (2, 1, ["invent-01/amazon"], ["invent-02/amazon", "invent-03/amazon"], True, True)
    for number in (1, 2, 3):
        assert row_of(second.rows, f"invent-{number:02d}", "amazon") == row_of(first.rows, f"invent-{number:02d}", "amazon")  # the previous row stays
    assert snapshot(root)["rows"] == second.rows
    assert row_of(second.rows, "m705", "shopmania")["checked_at"] == TOMORROW.isoformat()  # the other platform was read as usual
    assert [state.read_state(data / "etl_state.json")[f"invent-{number:02d}/amazon"] for number in (1, 2, 3)] == [TOMORROW.isoformat()] * 3
    assert [line["date"] for line in history_lines(data, "invent-02")] == [DAY]  # nothing was read: nothing was appended


@pytest.mark.parametrize("status", [404, 500])
def test_any_other_status_is_one_address_and_the_rest_of_the_platform_is_read(root: Path, status: int) -> None:
    """A 404 is one address the site does not serve and a 5xx may be one page: neither says the platform refuses, so the other readings are
    made as usual, and the refused one still fails the run."""
    data = root / "data" / "price_watch"
    etl.run_cycle(products(THREE_ON_AMAZON), now=NOW, fetcher=Fetcher(pages=CAMEL_PAGES), data_dir=data)
    refusing = Fetcher({camel_url(1)}, pages=CAMEL_PAGES, status=status)

    second = etl.run_cycle(products(THREE_ON_AMAZON), now=TOMORROW, fetcher=refusing, data_dir=data)

    assert refusing.calls == [camel_url(1), camel_url(2), camel_url(3), SHOPMANIA]
    assert (second.asked, second.answered, second.refused, second.skipped, second.failed) == (4, 3, ["invent-01/amazon"], [], True)
    assert row_of(second.rows, "invent-02", "amazon")["checked_at"] == TOMORROW.isoformat()


def test_a_reading_not_made_on_chollometro_is_asked_again_next_cycle(root: Path) -> None:
    """Chollometro is read on every cycle and takes no stamp: a reading not made is back next cycle, as a refused one is."""
    keyboard = {"id": "invent-k", "name": "Invented Keyboard", "target_price": 50.0, "currency": "EUR", "platforms": {"chollometro": "invented keyboard"}}
    search = "https://www.chollometro.com/search?q=invented+keyboard"
    data = root / "data" / "price_watch"
    pages = {search: "price_watch_chollometro_search.html"}
    etl.run_cycle(products([LIST[0], keyboard]), now=NOW, fetcher=Fetcher(pages=pages), data_dir=data)

    limiting = Fetcher({CHOLLOMETRO}, status=429)
    second = etl.run_cycle(products([LIST[0], keyboard]), now=LATER, fetcher=limiting, data_dir=data)

    assert limiting.calls == [CHOLLOMETRO]
    assert (second.asked, second.answered, second.refused, second.skipped, second.written, second.failed) == (1, 0, ["mx-keys-s/chollometro"], ["invent-k/chollometro"], False, True)
    assert state.read_state(data / "etl_state.json")["invent-k/chollometro"] == NOW.isoformat()  # no new stamp: the reading was not made

    back = Fetcher(pages=pages)
    third = etl.run_cycle(products([LIST[0], keyboard]), now=LATER + timedelta(hours=1), fetcher=back, data_dir=data)

    assert back.calls == [CHOLLOMETRO, search]
    assert (third.answered, third.skipped, third.failed) == (2, [], False)


def test_the_summary_of_the_run_counts_the_readings_that_were_not_made(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line the orchestrator keeps: the readings refused, then those not asked because their platform had refused."""
    write_list(root, [on_amazon(1), on_amazon(2), LIST[1]])
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    state.write_state(root / "data" / "price_watch" / "etl_state.json", {"invent-01/amazon": yesterday, "invent-02/amazon": yesterday, "m705/shopmania": yesterday})  # everything is due
    monkeypatch.setattr(etl, "fetch", Fetcher({camel_url(1)}, pages=CAMEL_PAGES, status=429))

    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert [r.getMessage() for r in caplog.records] == [
        "Price watch ETL: 1 of 2 readings refused (invent-01/amazon); 1 more not asked, their platform having refused earlier in the run (invent-02/amazon); the snapshot keeps the rows of the others"
    ]


def test_when_everything_that_was_asked_is_refused_nothing_is_written(root: Path, fetch: Fetcher, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=fetch, data_dir=data, rules_file=rules)
    before = (data / "price_watch_latest.json").read_bytes()
    second = etl.run_cycle(products(), now=LATER, fetcher=Fetcher({CHOLLOMETRO}), data_dir=data, rules_file=rules)
    assert (second.asked, second.answered, second.refused, second.written, second.failed) == (1, 0, ["mx-keys-s/chollometro"], False, True)
    assert (data / "price_watch_latest.json").read_bytes() == before
    third = etl.run_cycle(products(), now=TOMORROW, fetcher=Fetcher({CHOLLOMETRO, CAMEL, SHOPMANIA}), data_dir=data, rules_file=rules)
    assert (third.answered, third.written, third.failed) == (0, False, True)
    assert (data / "price_watch_latest.json").read_bytes() == before


def test_a_run_with_nothing_due_asks_nothing_and_writes_nothing(root: Path, fetch: Fetcher, rules: Path) -> None:
    data = root / "data" / "price_watch"
    state.write_state(data / "etl_state.json", {"m705/shopmania": NOW.isoformat()})
    result = etl.run_cycle(products([LIST[1]]), now=LATER, fetcher=fetch, data_dir=data, rules_file=rules)
    assert (result.asked, result.answered, result.written, result.failed, result.rows) == (0, 0, False, False, [])
    assert fetch.calls == [] and not (data / "price_watch_latest.json").exists()


# --- The alerts ---


def test_the_alert_lasts_while_under_target_and_resolves_when_the_price_goes_back_above(root: Path, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert sorted(r["id"] for r in rules_store.load_rules(rules)) == ["price_m705", "price_mx-keys-s"]
    again = etl.run_cycle(products(), now=LATER, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert (again.alert_counts["created"], again.alert_counts["resolved"], len(rules_store.load_rules(rules))) == (0, 0, 2)  # once per product

    # The targets drop below every price: nothing is under target any more
    lowered = products([{**LIST[0], "target_price": 20.0}, {**LIST[1], "target_price": 30.0}])
    back = etl.run_cycle(lowered, now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert back.alert_counts["resolved"] == 2
    assert rules_store.load_rules(rules) == []


def test_a_product_that_leaves_the_list_takes_its_alert_with_it(root: Path, rules: Path) -> None:
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    etl.run_cycle(products([LIST[0]]), now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert [r["id"] for r in rules_store.load_rules(rules)] == ["price_mx-keys-s"]
    assert (data / "history" / "m705.json").exists()  # the history stays


def test_an_alert_with_one_platform_under_target_names_that_one_alone(root: Path, rules: Path) -> None:
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}]  # the deal at 79,99 € is above; camel at 29,99 € is under
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    rule = rules_store.load_rules(rules)[0]
    assert rule["description"] == "Logitech MX Keys S a 29,99 € en Amazon (camelcamelcamel) (objetivo 75,00 €)"
    assert (rule["platform"], rule["price"], rule["target_price"], rule["date"], rule["currency"]) == ("amazon", 29.99, 75.0, DAY, "EUR")


def test_the_alert_of_a_product_survives_the_refusal_of_its_reading_under_target(root: Path, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Amazon is the only platform under the target and it refuses the next day while the others answer: the snapshot is
    written again with the row of the last reading carried, and the alert, paused by the user, is neither resolved nor rewritten."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]  # of the keyboard only Amazon (29,99 €) is under the target
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert rules_store.pause_rule("price_mx-keys-s", rules_file=rules) is True
    rule_before = next(rule for rule in rules_store.load_rules(rules) if rule["id"] == "price_mx-keys-s")
    assert (rule_before["platform"], rule_before["price"], rule_before["paused"]) == ("amazon", 29.99, True)

    with caplog.at_level(logging.WARNING):
        second = etl.run_cycle(products(entries), now=TOMORROW, fetcher=Fetcher({CAMEL}), data_dir=data, rules_file=rules)

    assert (second.asked, second.answered, second.refused, second.written, second.failed) == (3, 2, ["mx-keys-s/amazon"], True, True)
    rows = snapshot(root)["rows"]
    carried = row_of(rows, "mx-keys-s", "amazon")
    assert (carried["price"], carried["under_target"], carried["checked_at"], carried["date"]) == (29.99, True, NOW.isoformat(), DAY)  # the row of the last snapshot, as it was
    assert row_of(rows, "mx-keys-s", "chollometro")["under_target"] is False  # the only price under the target is the carried one
    rule_after = next(rule for rule in rules_store.load_rules(rules) if rule["id"] == "price_mx-keys-s")
    assert rule_after == rule_before  # neither resolved nor rewritten, and still paused
    assert (second.alert_counts["created"], second.alert_counts["resolved"]) == (0, 0)


def test_when_everything_is_refused_the_alerts_stay_and_the_store_is_not_written(root: Path, rules: Path) -> None:
    """Nothing answered, nothing written. T-386 (5): the alerts are synced all the same, from the rows the snapshot carries, so that a
    sync that failed before is tried again; nothing changed in them, and the store is not written: byte for byte."""
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    before = rules.read_bytes()

    second = etl.run_cycle(products(), now=TOMORROW, fetcher=Fetcher({CHOLLOMETRO, CAMEL, SHOPMANIA}), data_dir=data, rules_file=rules)

    assert (second.asked, second.answered, second.written, second.failed) == (3, 0, False, True)
    assert second.alert_counts == {"created": 0, "updated": 0, "unchanged": 2, "resolved": 0} and rules.read_bytes() == before


def test_price_rules_never_touch_the_other_namespaces(root: Path, rules: Path) -> None:
    rules_store.sync_freshness_rules({"sources": [{"key": "t", "label": "Test", "status": "stale", "age_hours": 30.0}]}, rules_file=rules)
    rules_store.save_rules([*rules_store.load_rules(rules), {"id": "manual", "name": "Manual", "active": True}], rules)
    rows = [{"product_id": "mx", "name": "MX", "platform": "amazon", "price": 70.0, "currency": "EUR", "target_price": 75.0, "date": DAY, "under_target": True}]
    assert rules_store.sync_price_rules(rows, rules_file=rules) == {"created": 1, "updated": 0, "unchanged": 0, "resolved": 0}
    assert rules_store.sync_price_rules(rows, rules_file=rules)["unchanged"] == 1
    rules_store.sync_price_rules([], rules_file=rules)
    assert sorted(r["id"] for r in rules_store.load_rules(rules)) == ["data_freshness_t", "manual"]


def test_main_runs_the_cycle_and_exits_zero_or_one_on_a_refusal(root: Path, fetch: Fetcher, monkeypatch: pytest.MonkeyPatch) -> None:
    write_list(root)
    monkeypatch.setattr(etl, "fetch", fetch)
    assert etl.main() == 0
    assert len(snapshot(root)["rows"]) == 3
    assert len(rules_store.load_rules(root / "data" / "alerts" / "rules.json")) == 2
    fetch.refused = {CHOLLOMETRO}
    assert etl.main() == 1
    assert len(snapshot(root)["rows"]) == 3  # the other rows stay as they were


# --- A product the run could not judge on every platform keeps its alert ---


def test_a_typo_in_a_platform_never_resolves_the_alert_of_the_product(root: Path, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The list names a platform the ETL does not know, and it is the only platform of a product that is under target. Until T-381 the
    product reached the alert sync without that row, nothing under target was left, and its alert resolved. Its rule is left alone for
    the run (T-386 (5): ``retain``, where the whole sync used to be skipped), the store stays byte for byte because the other alert
    changed nothing, and the run fails."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]  # of the keyboard only Amazon (29,99 €) is under the target
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert rules_store.pause_rule("price_mx-keys-s", rules_file=rules) is True
    before = rules.read_bytes()
    typo = products([{**entries[0], "platforms": {"chollometro": "logitech mx keys s", "amzon": "B0BJTZKLVF"}}, entries[1]])

    with caplog.at_level(logging.ERROR):
        second = etl.run_cycle(typo, now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    assert rules.read_bytes() == before  # the alert of the keyboard, paused by the user, is neither resolved nor changed; the other neither
    assert (second.answered, second.refused, second.unknown, second.held, second.written, second.failed) == (2, [], ["mx-keys-s/amzon"], ["mx-keys-s"], True, True)
    assert [row["platform"] for row in second.rows] == ["chollometro", "shopmania"]  # the platforms that exist were read
    assert second.alert_counts == {"created": 0, "updated": 0, "unchanged": 1, "resolved": 0}  # the mouse's alert was synced; the keyboard's was not touched
    assert [r.getMessage() for r in caplog.records if "not synced" in r.getMessage()] == [
        "Price watch ETL: the alert of 1 product of the list was not synced: it has a platform without a reading this run (mx-keys-s: amzon is unknown); it is kept as it was until a run reads every platform of the product"
    ]


def test_the_alerts_of_the_other_products_are_synced_while_the_alert_of_one_is_kept(root: Path, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-386 (5): until now a product whose alert had to be kept held the whole sync, and the alert of another product — its target
    moved that very run — waited for a run that read every platform of the first. The kept rule is left alone; the others are synced."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert rules_store.pause_rule("price_mx-keys-s", rules_file=rules) is True
    keyboard = next(rule for rule in rules_store.load_rules(rules) if rule["id"] == "price_mx-keys-s")
    typo_and_moved = products([{**entries[0], "platforms": {"chollometro": "logitech mx keys s", "amzon": "B0BJTZKLVF"}}, {**entries[1], "target_price": 38.0}])  # the mouse stays under its new target, 35 €

    with caplog.at_level(logging.ERROR):
        second = etl.run_cycle(typo_and_moved, now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    after = {rule["id"]: rule for rule in rules_store.load_rules(rules)}
    assert after["price_mx-keys-s"] == keyboard  # kept: neither resolved nor written over, and still paused
    assert after["price_m705"]["target_price"] == 38.0  # the other alert was synced in the same run
    assert (second.held, second.alert_counts, second.failed) == (["mx-keys-s"], {"created": 0, "updated": 1, "unchanged": 0, "resolved": 0}, True)


def test_a_product_whose_row_was_lost_keeps_its_alert_while_the_others_are_read(root: Path, rules: Path) -> None:
    """The snapshot is gone and the state file still dates the day's readings: a product on a daily platform has nothing due, so no row
    this run, and the sync took it for a product that left the list and resolved its alert. Its rule is left alone instead (T-386 (5)),
    and the other alerts are synced: that of the keyboard now stands on the deal that was read, Amazon's row being gone with the
    snapshot. The next day's readings give every product its rows, and the alerts are synced from them."""
    data = root / "data" / "price_watch"
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    before = {rule["id"]: rule for rule in rules_store.load_rules(rules)}
    (data / "price_watch_latest.json").unlink()

    second = etl.run_cycle(products(), now=LATER, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    after = {rule["id"]: rule for rule in rules_store.load_rules(rules)}
    assert after["price_m705"] == before["price_m705"]  # the mouse has no row: its rule is left alone, not resolved as that of a product that left
    assert (after["price_mx-keys-s"]["platform"], after["price_mx-keys-s"]["price"]) == ("chollometro", 79.99)  # the keyboard's alert stands on the deal that was read, 79,99 € under its target
    assert (second.asked, second.answered, second.written, second.failed) == (1, 1, True, True)  # Chollometro alone is due; the snapshot is written again
    assert [row["platform"] for row in second.rows] == ["chollometro"]
    assert (second.held, second.alert_counts) == (["m705"], {"created": 0, "updated": 1, "unchanged": 0, "resolved": 0})

    third = etl.run_cycle(products(), now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    assert (third.held, third.failed) == ([], False)  # everything was read: the alerts are synced again
    assert {rule["id"]: (rule["platform"], rule["price"]) for rule in rules_store.load_rules(rules)} == {"price_m705": ("shopmania", 35.0), "price_mx-keys-s": ("amazon", 29.99)}


def test_a_platform_added_to_a_product_under_target_whose_first_reading_is_refused_holds_nothing(root: Path, rules: Path) -> None:
    """The alert of the keyboard is Amazon's and Amazon was read; the new platform was refused on its first reading and has no row. Nothing
    would resolve by accident, so the alerts are synced as usual."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    before = rules.read_bytes()
    wider = products([{**entries[0], "platforms": {**entries[0]["platforms"], "shopmania": "logitech mx keys s"}}, entries[1]])
    refusing = Fetcher({"https://www.shopmania.es/shopping?q=logitech+mx+keys+s"}, status=404)  # one address: the rest of ShopMania is read

    second = etl.run_cycle(wider, now=TOMORROW, fetcher=refusing, data_dir=data, rules_file=rules)

    assert (second.answered, second.refused, second.unknown, second.held) == (3, ["mx-keys-s/shopmania"], [], [])
    assert second.alert_counts["unchanged"] == 2 and rules.read_bytes() == before  # the sync ran and found nothing to change


def test_a_first_reading_refused_of_a_product_without_alert_holds_the_alerts_of_nobody(root: Path, rules: Path) -> None:
    """A product with no alert has nothing that could resolve by accident: the alerts are synced, and the product gets the alert of what was read."""
    refusing = Fetcher({CAMEL})

    result = etl.run_cycle(products(), now=NOW, fetcher=refusing, data_dir=root / "data" / "price_watch", rules_file=rules)

    assert (result.answered, result.refused, result.unknown, result.held) == (2, ["mx-keys-s/amazon"], [], [])
    assert sorted(r["id"] for r in rules_store.load_rules(rules)) == ["price_m705", "price_mx-keys-s"]  # the keyboard's on Chollometro's deal, 79,99 € under 80 €


def test_main_fails_the_run_on_an_unknown_platform_and_names_what_it_did_not_sync(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The lines the orchestrator keeps: the unknown platform, the alerts not synced, and the summary of the run; the exit code is 1."""
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]
    write_list(root, entries)
    monkeypatch.setattr(etl, "fetch", Fetcher())
    assert etl.main() == 0  # the alert of the keyboard is Amazon's, 29,99 € under 75 €
    write_list(root, [{**entries[0], "platforms": {"chollometro": "logitech mx keys s", "amzon": "B0BJTZKLVF"}}, entries[1]])
    caplog.clear()

    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "Logitech MX Keys S: the platform 'amzon' is unknown (known: chollometro, amazon, shopmania); its reading is not made and the run fails",
        "Price watch ETL: the alert of 1 product of the list was not synced: it has a platform without a reading this run (mx-keys-s: amzon is unknown); it is kept as it was until a run reads every platform of the product",
        "Price watch ETL: 1 platform of the list is unknown (mx-keys-s/amzon); the alert of 1 product was kept, not synced (mx-keys-s); the snapshot keeps the rows of the others",
    ]


# --- A failed alert sync fails the run ---


def broken_sync(rows: list[dict], rules_file: Path | None = None, retain: tuple[str, ...] = ()) -> dict[str, int]:
    raise rules_store.RulesStoreWriteError("The alert-rule store could not be written (OSError)")  # what the store raises; its message is not for the log


def test_a_failed_alert_sync_fails_the_run_though_the_prices_were_read(root: Path, rules: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The readings were answered and the snapshot written, and then the alert sync raised. Until T-381 the error was logged and
    swallowed and the run went on to exit 0: the orchestrator counted a success while the user's alert had not been synced. The
    alerts are half of what the run owes, so the run fails; what was read stays written."""
    monkeypatch.setattr(etl.rules_store, "sync_price_rules", broken_sync)
    with caplog.at_level(logging.ERROR):
        result = etl.run_cycle(products([LIST[1]]), now=NOW, fetcher=Fetcher(), data_dir=root / "data" / "price_watch", rules_file=rules)

    assert [r.getMessage() for r in caplog.records] == ["Price watch ETL: the alerts were not synced (RulesStoreWriteError)"]  # the type alone
    assert (result.answered, result.written, result.failed, result.alert_counts) == (1, True, True, {})
    assert result.alerts_failed is True and len(snapshot(root)["rows"]) == 1


def test_main_exits_one_when_the_alerts_could_not_be_synced(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line the orchestrator keeps: the prices were read, the alerts were not synced."""
    write_list(root, [LIST[1]])
    monkeypatch.setattr(etl, "fetch", Fetcher())
    monkeypatch.setattr(etl.rules_store, "sync_price_rules", broken_sync)
    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR][-1] == "Price watch ETL: the alerts were not synced; they are tried again on the next run; the prices were read and written"
    assert len(snapshot(root)["rows"]) == 1


def test_a_run_with_nothing_due_syncs_the_alerts_a_failed_sync_left_behind(root: Path, rules: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-386 (5): the sync ran only when something had been read, so a sync that failed waited for the next reading — a day, on a
    daily platform — while nothing else was due. The alerts are synced on every run now, from the rows the snapshot carries."""
    data = root / "data" / "price_watch"
    real_sync = rules_store.sync_price_rules
    monkeypatch.setattr(etl.rules_store, "sync_price_rules", broken_sync)
    first = etl.run_cycle(products([LIST[1]]), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    assert (first.written, first.failed, first.alerts_failed) == (True, True, True)
    monkeypatch.setattr(etl.rules_store, "sync_price_rules", real_sync)  # the store answers again

    second = etl.run_cycle(products([LIST[1]]), now=LATER, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    assert (second.asked, second.answered, second.written, second.failed) == (0, 0, False, False)
    assert second.alert_counts == {"created": 1, "updated": 0, "unchanged": 0, "resolved": 0}
    assert [r["id"] for r in rules_store.load_rules(rules)] == ["price_m705"]  # the alert that was not synced is there now


def test_a_corrupt_alert_store_fails_the_run_and_is_left_as_it_is(root: Path, rules: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-386: the store is not JSON. ``rules_store`` used to log it, answer an empty store, and let the sync write its rules over the file: every
    rule of the user was lost and the run exited 0. Nothing is written over a store that cannot be read, and the run fails."""
    rules.parent.mkdir(parents=True)
    rules.write_text("{not json", encoding="utf-8")
    write_list(root, [LIST[1]])
    monkeypatch.setattr(etl, "fetch", Fetcher())

    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert rules.read_text(encoding="utf-8") == "{not json" and [path.name for path in rules.parent.iterdir()] == ["rules.json"]
    assert len(snapshot(root)["rows"]) == 1  # what was read is written
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "Price watch ETL: the alerts were not synced (RulesStoreCorrupt)",
        "Price watch ETL: the alerts were not synced; they are tried again on the next run; the prices were read and written",
    ]
    assert not any("{not json" in r.getMessage() or str(root) in r.getMessage() for r in caplog.records)  # the type alone: neither the text of the store nor a path


def test_an_alert_store_that_cannot_be_read_fails_the_run(root: Path, rules: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The store cannot be read (here: a folder sits where the file should be). Until T-381 the run exited 0 with the counts at INFO, and
    the user's alert was nowhere; until T-386 the store was read back after the sync to know it. The store says it itself now."""
    rules.mkdir(parents=True)
    write_list(root, [LIST[1]])
    monkeypatch.setattr(etl, "fetch", Fetcher())
    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert [r.getMessage() for r in caplog.records if r.name == common.logger.name and r.levelno == logging.ERROR] == [
        "Price watch ETL: the alerts were not synced (RulesStoreUnreadable)",
        "Price watch ETL: the alerts were not synced; they are tried again on the next run; the prices were read and written",
    ]
    assert rules.is_dir() and [path.name for path in rules.parent.iterdir()] == ["rules.json"]  # nothing was written next to it either
    assert len(snapshot(root)["rows"]) == 1


def test_a_rule_the_store_kept_as_built_is_not_reported(root: Path, rules: Path) -> None:
    """A rule the user paused and a rule the sync left unchanged are both in the store as the rows built them: the second run reports nothing
    and writes nothing."""
    etl.run_cycle(products(), now=NOW, fetcher=Fetcher(), data_dir=root / "data" / "price_watch", rules_file=rules)
    assert rules_store.pause_rule(rules_store.price_rule_id("mx-keys-s"), rules_file=rules) is True
    before = rules.read_bytes()

    second = etl.run_cycle(products(), now=TOMORROW, fetcher=Fetcher(), data_dir=root / "data" / "price_watch", rules_file=rules)

    assert (second.alerts_failed, second.failed, second.held) == (False, False, [])
    assert rules.read_bytes() == before and second.alert_counts["unchanged"] == 2


def test_a_store_that_cannot_be_written_fails_the_run_and_keeps_its_rules(root: Path, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The user raised the target and the store cannot be written (a folder sits where its temporary file goes). Until T-381 the run exited 0
    and the sync reported ``updated`` for a rule that never reached the disk; until T-386 (1) the store was read back after the sync to know
    it. The store raises now: the run fails, and the rules it had stay byte for byte."""
    data = root / "data" / "price_watch"
    etl.run_cycle(products([LIST[1]]), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    before = rules.read_bytes()
    (rules.parent / f"{rules.name}.tmp").mkdir()
    raised = products([{**LIST[1], "target_price": 38.0}])

    with caplog.at_level(logging.ERROR):
        second = etl.run_cycle(raised, now=TOMORROW, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    assert (second.answered, second.written, second.failed, second.alerts_failed, second.alert_counts) == (1, True, True, True, {})
    assert rules.read_bytes() == before  # the store did not take it
    assert [r.getMessage() for r in caplog.records] == ["Price watch ETL: the alerts were not synced (RulesStoreWriteError)"]  # the type alone: no message, no path


# --- The previous snapshot cannot be read ---


def test_a_previous_snapshot_that_is_not_json_does_not_stop_the_run(root: Path, rules: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-386 (5): until now the error came out of ``previous_rows`` as a traceback, and nothing was read for as long as the file stayed
    so. The snapshot is a file the run writes again: the run goes on without the rows it held, keeps the alerts it cannot judge, logs
    the type of the error and exits 1."""
    data = root / "data" / "price_watch"
    entries = [{**LIST[0], "target_price": 75.0}, LIST[1]]  # the keyboard's alert is Amazon's; without that row nothing of it is under the target
    etl.run_cycle(products(entries), now=NOW, fetcher=Fetcher(), data_dir=data, rules_file=rules)
    before = {rule["id"]: rule for rule in rules_store.load_rules(rules)}
    (data / "price_watch_latest.json").write_text('{"rows": [', encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        second = etl.run_cycle(products(entries), now=LATER, fetcher=Fetcher(), data_dir=data, rules_file=rules)

    assert (second.asked, second.answered, second.written, second.failed) == (1, 1, True, True)  # Chollometro alone is due, and it is read
    assert second.previous_unreadable is True and second.alert_counts == {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "Price watch ETL: the previous snapshot cannot be read (JSONDecodeError); the run goes on without the rows it held",
        "Price watch ETL: the alerts of 2 products of the list were not synced: they have a platform without a reading this run (mx-keys-s: amazon without a reading this run; m705: shopmania without a reading this run); they are kept as they were until a run reads every platform of each",
    ]
    assert "; ".join(etl._failure_parts(second)) == "the previous snapshot could not be read; the alerts of 2 products were kept, not synced (mx-keys-s, m705); the new snapshot holds only the rows read this run"
    assert {rule["id"]: rule for rule in rules_store.load_rules(rules)} == before  # neither alert resolved nor changed
    assert [row["platform"] for row in second.rows] == ["chollometro"] and snapshot(root)["rows"] == second.rows  # a snapshot that can be read again
    assert not any(str(root) in r.getMessage() for r in caplog.records)  # the type of the error, and no path


def test_a_corrupt_previous_snapshot_and_nothing_due_leave_the_file_and_the_alerts_as_they_are(root: Path, rules: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Nothing is due on the mouse's daily platform, so the corrupt snapshot is not written again: it stays as it is, the alert of the
    mouse is kept, and the run exits 1 until a reading comes. The line the orchestrator keeps names the snapshot and the alert."""
    data = root / "data" / "price_watch"
    write_list(root, [LIST[1]])
    monkeypatch.setattr(etl, "fetch", Fetcher())
    assert etl.main() == 0  # the mouse is read and its alert made
    before = rules.read_bytes()
    (data / "price_watch_latest.json").write_text("{not json", encoding="utf-8")
    caplog.clear()

    with caplog.at_level(logging.ERROR):
        assert etl.main() == 1

    assert (data / "price_watch_latest.json").read_text(encoding="utf-8") == "{not json" and rules.read_bytes() == before
    summary = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR][-1]
    assert summary.startswith("Price watch ETL: the previous snapshot could not be read")
    assert "the alert of 1 product was kept, not synced (m705)" in summary or "the prices were read and written" in summary  # nothing due, or due because the UTC day changed between the two runs


# --- What is said of a reading that was not made (T-410, points 3 and 5) ---
#
# The errors of ``common.fetch`` carry the address that was asked for, and an address of the price watch can carry a key in
# its query. The warning of a reading that was not made names the product, its platform and the key of the check, and says of
# the error what ``error_text`` says: its class and, for a refusal, the status. Never the address.

KEY = "NOT-A-REAL-KEY"  # a made-up key, in the query of a made-up address: no site is asked
KEYED_PRODUCT = {"id": "invent-01", "name": "Invented 01", "target_price": 40.0, "currency": "EUR", "platforms": {"keyed": "B0INVENT01"}}


class KeyedAdapter(Adapter):
    """A platform whose every lookup is at a made-up address that carries a key; it reads the page that says it is the product page."""

    key = "keyed"
    label = "Keyed"
    nothing = "No offer"

    def url_for(self, lookup: str) -> str:
        return f"https://example.invalid/product/{lookup}?key={KEY}"

    def recognizes(self, page: str) -> bool:
        return "the product page" in page

    def offers(self, page: str, lookup: str, condition: Condition) -> list[Offer]:
        return []


def _no_answer(url: str, headers=None, timeout=None):
    raise s.http_error(url, kind=requests.ConnectionError)


def _refuses(status: int):
    def answer(url: str, headers=None, timeout=None) -> Answer:
        return Answer(status)

    return answer


def _a_wall(url: str, headers=None, timeout=None) -> Answer:
    return Answer(200, "<html><body>A consent wall</body></html>")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (_no_answer, "SourceError"),  # raised over the error of the request: its class alone
        (_refuses(403), "SourceRefused: HTTP 403"),
        (_refuses(500), "SourceRefused: HTTP 500"),
        (_a_wall, "SourceUnreadable: HTTP 200, but not the page the parser needs"),  # raised by the ETL itself, with the address
    ],
    ids=["no answer", "a 403", "another status", "a page that is not the one the parser needs"],
)
def test_a_reading_that_was_not_made_is_logged_by_what_happened_never_by_the_address(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer, said) -> None:
    """Through the real ``common.fetch``: the site does not answer, refuses, or answers 200 with another page, at an address that carries a key."""
    asked: list[str] = []

    def transport(url, headers=None, timeout=None):
        asked.append(url)
        return answer(url)

    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(requests, "get", transport)

    with caplog.at_level(logging.WARNING):
        result = etl.run_cycle(products([KEYED_PRODUCT]), now=NOW, fetcher=common.fetch, data_dir=root / "data" / "price_watch", adapters={"keyed": KeyedAdapter()})

    assert asked == [f"https://example.invalid/product/B0INVENT01?key={KEY}"]
    assert (result.asked, result.answered, result.refused, result.written, result.failed) == (1, 0, ["invent-01/keyed"], False, True)
    assert s.loud(caplog, common.logger.name) == [s.Said("WARNING", f"Invented 01 on Keyed (invent-01/keyed) was not read: {said}; the previous data stays", False)]
