"""Gumroad and Viajeros Piratas (goldigging): a stamp of ours comes out of a run with its zone (T-409).

Nothing here opens a browser: no page is asked for. Gumroad's search answers through a doubled page, and its products
go on through the model, the merge with the file of the run before, and the files. Viajeros Piratas is driven from its
deal cards, doubled too.

Neither module changes for this: their stamps of ours go through the ``Stamp`` fields of their models, which write the
zone themselves, and the model reads a stamp of the previous file whatever way the file wrote it.
"""

import asyncio
import json
from datetime import UTC, datetime

import pytest

from src.config.settings import get_settings
from src.etl.goldigging import gumroad_scraper_etl as gumroad
from src.etl.goldigging import viajeros_piratas_etl as viajeros
from Tests.etl.clocks import madrid_clock, utc_clock

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # what the clocks read: 18:05 in Madrid in December
NOW = "2026-12-06T17:05:00+00:00"  # the same instant, as the models write it

# One instant, 06:00:00, as four files could have written it: by the models since they name the zone, with a Z,
# and by ``str`` of a datetime without its zone, with a space or with a ``T``.
SEEN = datetime(2026, 12, 6, 6, 0, 0, 123456, tzinfo=UTC)
ZONED = "2026-12-06T06:00:00.123456+00:00"
ZULU = "2026-12-06T06:00:00.123456Z"
SPACED = "2026-12-06 06:00:00.123456"
PLAIN = "2026-12-06T06:00:00.123456"

CLOCKS = [madrid_clock, utc_clock]
CLOCK_IDS = ["under Madrid's clock", "under UTC's clock"]
KINDS = [ZONED, ZULU, SPACED]
KIND_IDS = ["with +00:00", "with Z", "without a zone"]


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _frozen(monkeypatch, clock) -> None:
    """Both modules read one instant through their clock and through ``utc_now()``, whatever the clock of the machine."""
    for module in (gumroad, viajeros):
        monkeypatch.setattr(module, "datetime", clock(FROZEN))
        monkeypatch.setattr(module, "utc_now", lambda: FROZEN.replace(tzinfo=None))


# --- Gumroad -------------------------------------------------------------------------------------


class _Page:
    """A page of Gumroad's search as the scraper reads it: a JSON answer inside a ``<pre>``."""

    def __init__(self, *products: dict) -> None:
        answer = json.dumps({"products": list(products), "total": len(products)})
        self.text = f"<html><body><pre>{answer}</pre></body></html>"

    async def wait_for_load_state(self, *args, **kwargs) -> None:
        return None

    async def content(self) -> str:
        return self.text


def _product(product_id: str) -> dict:
    """A product of the answer. Its address is made up: no site is asked."""
    return {"permalink": product_id, "name": f"Product {product_id}", "price_cents": 0, "url": f"https://example.invalid/l/{product_id}"}


def _gumroad_file(etl, *rows: tuple[str, str]) -> None:
    """The file of the run before: one product per row, ``(its id, the way its two stamps are written)``."""
    products = [{"product_id": product_id, "name": f"Product {product_id}", "price": "Free", "url": f"https://example.invalid/l/{product_id}", "fetched_at": written, "parsed_at": written} for product_id, written in rows]
    etl.output_dir.mkdir(parents=True, exist_ok=True)
    (etl.output_dir / "gumroad_free_products.json").write_text(json.dumps(products), encoding="utf-8")


def _gumroad_saved(etl) -> list[dict]:
    return json.loads((etl.output_dir / "gumroad_free_products.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_gumroad_writes_every_stamp_of_its_file_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """A regular run keeps the products of the file of the run before and reads them again through the model: the whole
    file names the zone after that run, the new product at the instant of the clock, each kept one at its own instant."""
    _frozen(monkeypatch, clock)
    etl = gumroad.GumroadScraperETL(first_run=False, max_items=2)
    etl.max_retries = 0
    _gumroad_file(etl, ("spaced", SPACED), ("zoned", ZONED), ("zulu", ZULU), ("plain", PLAIN))
    etl.extract = lambda: asyncio.run(etl._extract_product_data(_Page(_product("new")), 0))

    etl.run()

    saved = _gumroad_saved(etl)
    assert [product["product_id"] for product in saved] == ["new", "spaced", "zoned", "zulu", "plain"]  # the new ones first
    for product in saved:
        for field in ("fetched_at", "parsed_at"):
            assert product[field].endswith("+00:00"), (product["product_id"], field, product[field])
    assert (saved[0]["fetched_at"], saved[0]["parsed_at"]) == (NOW, NOW)
    assert datetime.fromisoformat(saved[0]["fetched_at"]) == FROZEN
    for product in saved[1:]:
        assert (product["fetched_at"], product["parsed_at"]) == (ZONED, ZONED)
        assert datetime.fromisoformat(product["fetched_at"]) == SEEN


@pytest.mark.parametrize("written", KINDS, ids=KIND_IDS)
def test_gumroad_reads_a_product_of_the_previous_file_the_same_way_whatever_way_its_stamps_are_written(monkeypatch, written) -> None:
    """The two lines that hand a stamp of the file to the model (``_load_existing_data``) give one instant for the three
    kinds of stamp, on the naive clock of the models."""
    _frozen(monkeypatch, madrid_clock)
    etl = gumroad.GumroadScraperETL(first_run=False, max_items=1)
    _gumroad_file(etl, ("one", written))

    products = etl._load_existing_data()

    assert [(product.product_id, product.fetched_at, product.parsed_at) for product in products] == [("one", SEEN.replace(tzinfo=None), SEEN.replace(tzinfo=None))]


# --- Viajeros Piratas -----------------------------------------------------------------------------


class _Link:
    """The link of a deal card, as the scraper reads it."""

    def __init__(self, href: str) -> None:
        self.href = href

    async def get_attribute(self, name: str) -> str:
        return self.href


class _Card:
    """A deal card of a listing of Viajeros Piratas: its element of the page, doubled. The address of its link is made up."""

    def __init__(self, *lines: str, href: str) -> None:
        self.lines = lines
        self.link = _Link(href)

    async def inner_text(self) -> str:
        return "\n".join(self.lines)

    async def inner_html(self) -> str:
        return "<article>" + " ".join(self.lines) + "</article>"

    async def evaluate(self, script: str) -> str:
        return "ARTICLE"

    async def query_selector(self, selector: str) -> _Link | None:
        return self.link if selector == "a" else None


async def _read_cards(etl, *cards: _Card) -> list:
    return [raw for index, card in enumerate(cards, 1) if (raw := await etl._extract_single_deal(card, 1, index))]


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_viajeros_writes_its_stamps_with_their_zone_and_the_dates_of_the_page_as_they_came_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """``fetched_at`` and ``parsed_at`` are stamps of ours and name their zone; ``published_at`` is the page's date and
    stays as it came: a day the page prints, or "21 hours ago" counted from the clock."""
    _frozen(monkeypatch, clock)
    etl = viajeros.ViajerosPrivatasETL(max_pages=1)
    etl.max_retries = 0
    etl.base_url = "https://example.invalid/"  # a made-up address: no site is asked
    etl.extract = lambda: asyncio.run(_read_cards(etl, _Card("Hotel en la playa", "Desde 99€", "hace 21 horas", href="/vacaciones/hotel"), _Card("Vuelo a Roma", "Desde 39€", "1/12/2026", href="/vuelos/roma")))

    etl.run()

    saved = json.loads((etl.output_dir / "viajeros_piratas_deals.json").read_text(encoding="utf-8"))
    assert [deal["title"] for deal in saved] == ["Hotel en la playa", "Vuelo a Roma"]
    assert [deal["url"] for deal in saved] == ["https://example.invalid/vacaciones/hotel", "https://example.invalid/vuelos/roma"]
    for deal in saved:
        assert (deal["fetched_at"], deal["parsed_at"]) == (NOW, NOW)
        assert datetime.fromisoformat(deal["fetched_at"]) == FROZEN
        assert datetime.fromisoformat(deal["parsed_at"]) == FROZEN
    assert [deal["published_at"] for deal in saved] == ["2026-12-05 20:05:00", "2026-12-01 00:00:00"]
