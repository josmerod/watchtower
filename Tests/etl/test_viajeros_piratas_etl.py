"""Viajeros Piratas reads its pages in a browser: what it waits for on a page and what a run says of it (T-417).

Nothing here opens a browser. The loop of the ETL over the pages is driven with the browser doubled on its module: a page is
asked for, waited for and read, from deal cards made up for this file. No address is real (the base is
``https://example.invalid/``, made up) and everything the ETL writes goes under tmp_path, never data/.
"""

import logging
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.config.settings import get_settings
from src.etl.goldigging import viajeros_piratas_etl as viajeros
from Tests.conftest import run_coroutine

LOGGER = "ETL.viajeros_piratas"  # the name the base class gives the logger of the ETL
FIRST = "a[href*='/vacaciones/']"  # the first selector of the list of the ETL: the one that found the deals on every page in the log of production


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path. No real browser either: a test that reaches one forgot to install the browser of this file."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(viajeros, "async_playwright", no_browser)


class _Card:
    """A deal card of a page of the listing: its element of the page, doubled. The address of its link is made up."""

    def __init__(self, *lines: str, href: str = "/vacaciones/un-hotel", whole: bool = True) -> None:
        self.lines = lines
        self.href = href
        self.whole = whole  # False: the card is gone from the page while it is being read

    async def inner_text(self) -> str:
        return "\n".join(self.lines)

    async def inner_html(self) -> str:
        if not self.whole:
            raise RuntimeError("the element is not attached to the DOM")  # what the browser raises for an element that went
        return "<a>" + " ".join(self.lines) + "</a>"

    async def evaluate(self, script: str) -> str:
        return "A"  # the cards of the listing are links, as the first selector of the ETL finds them

    async def get_attribute(self, name: str) -> str:
        return self.href

    async def query_selector(self, selector: str) -> None:
        return None  # no element of a price: the price is read from the text of the card


class _Page:
    """A page of the listing, doubled. It holds the cards of the page asked for last, ``found_by`` the selectors under which the reading
    finds them and ``visible`` those under which one is there for a wait to end (the same ones unless said otherwise). What the ETL
    asks of both is kept.
    """

    def __init__(self, cards_by_page: dict[int, list[_Card]], found_by: frozenset[str] = frozenset({FIRST}), visible: frozenset[str] | None = None) -> None:
        self.cards_by_page = cards_by_page
        self.found_by = found_by
        self.visible = found_by if visible is None else visible
        self.number = 1
        self.waited_for: list[str] = []
        self.read_with: list[str] = []

    def set_default_timeout(self, ms: int) -> None:  # a plain call in Playwright too, not one its caller awaits
        return None

    async def goto(self, url: str, **options: Any) -> None:
        self.number = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        return None

    async def content(self) -> str:
        return "<html><body></body></html>"

    async def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        self.waited_for.append(selector)
        if not any(part in self.visible for part in selector.split(", ")):  # as the browser does: the wait ends on an element of the list, or runs out
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded.")

    async def query_selector_all(self, selector: str) -> list[_Card]:
        self.read_with.append(selector)
        return list(self.cards_by_page.get(self.number, [])) if selector in self.found_by else []


class _Browser:
    """Playwright, its chromium, the context and the page: one object standing for all four, as the ETL drives them."""

    def __init__(self, page: _Page) -> None:
        self.page = page
        self.chromium = self

    async def __aenter__(self) -> "_Browser":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: Any) -> "_Browser":
        return self

    async def new_context(self, **options: Any) -> "_Browser":
        return self

    async def new_page(self) -> _Page:
        return self.page

    async def close(self) -> None:
        return None


def no_browser() -> Any:
    """In place of the browser, for a test that forgot to install the one of this file: it must never launch a real one."""

    raise AssertionError("a real browser was about to be launched: the test must install the browser of this file")


def _read_pages(monkeypatch, caplog, *pages: list[_Card], found_by: frozenset[str] = frozenset({FIRST}), visible: frozenset[str] | None = None) -> tuple[list, _Page]:
    """Run the loop of the ETL over ``len(pages)`` pages, the N-th holding ``pages[N - 1]``: what it read, and the page it read it from."""
    page = _Page(dict(enumerate(pages, 1)), found_by, visible)
    monkeypatch.setattr(viajeros, "async_playwright", lambda: _Browser(page))  # the module imports the name at its top: the double goes on the module
    etl = viajeros.ViajerosPrivatasETL(max_pages=len(pages))
    etl.base_url = "https://example.invalid/"  # a made-up address: no site is asked
    etl.enable_checkpointing = False

    with caplog.at_level(logging.INFO, logger=LOGGER):
        return run_coroutine(etl._extract_async()), page


def _said_of_the_pages(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run that counts the deals of a page or says it has none."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith("Extracted") and "deals from page" in record.getMessage() or record.getMessage().startswith("No deals found on page")]


def test_a_page_is_counted_once(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. Each page said “Extracted N deals from page P” twice: once where the page is read and once more in the loop over the pages. Both counted the same thing, the deals the page gave. The line of the loop stays, at INFO on the logger of the ETL."""
    deals, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")], [_Card("Tren a Sevilla", "Desde 19€", "hace 5 horas", href="/viajes/sevilla")])

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma", "Tren a Sevilla"]  # the same deals as before
    assert _said_of_the_pages(caplog) == [("INFO", "Extracted 2 deals from page 1"), ("INFO", "Extracted 1 deals from page 2")]
    assert all(record.name == LOGGER for record in caplog.records if record.getMessage().startswith("Extracted") and "deals from page" in record.getMessage())


def test_a_page_whose_cards_give_no_deal_is_said_by_its_warning_alone(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. On the one path where the two lines said different things they spoke of a page that gave nothing: the inner one counted “Extracted 0 deals from page P” and the loop warned “No deals found on page P”. The warning says it, once."""
    deals, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas")], [_Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma", whole=False)])

    assert [deal.title for deal in deals] == ["Hotel en la playa"]  # the deal that could be read is kept, as before
    assert _said_of_the_pages(caplog) == [("INFO", "Extracted 1 deals from page 1"), ("WARNING", "No deals found on page 2")]


# --- What a page is waited for ----------------------------------------------------------------------

A_WAIT_THAT_RAN_OUT = "Timeout waiting for selectors: Timeout 10000ms exceeded."  # the line of the handler, with what the browser says of a wait of ten seconds


def _lines_that_ran_out(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run that says a wait ran out."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.getMessage().startswith("Timeout waiting for selectors")]


def test_a_page_is_waited_for_with_what_it_is_read_with(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. The wait of every page asked for "article, .deal, .offer, .post", and the reader never reads with two of the four. The wait asks now for the list of the reader, joined by commas, and for nothing else."""
    _, page = _read_pages(monkeypatch, caplog, [])  # a page without deals: the reader tries every selector it has

    assert len(page.waited_for) == 1  # still one wait a page
    assert set(page.waited_for[0].split(", ")) <= set(page.read_with)  # nothing is waited for that the page is not read with
    assert set(page.read_with) <= set(page.waited_for[0].split(", "))  # and the whole list of the reader is waited for
    assert page.waited_for[0] == ", ".join(page.read_with)  # in the order of the reader


def test_the_wait_ends_on_a_page_whose_deals_are_under_the_first_selector(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. In the log of production the deals were under the first selector of the list on every page, and under none of the four the wait asked for: the wait ran out on every page, ten seconds each, and a warning said so before the reading went on. On such a page the wait ends now, and nothing says it ran out."""
    deals, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")])

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma"]  # the same deals as before
    assert _lines_that_ran_out(caplog) == []


def test_a_wait_that_runs_out_is_one_warning_and_the_reading_goes_on(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. The day the page changes again and no deal is there in time, the wait runs out: its handler stays, with its line at WARNING on the logger of the ETL, and the reading goes on as before."""
    deals, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")], visible=frozenset())

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma"]
    assert _lines_that_ran_out(caplog) == [("WARNING", A_WAIT_THAT_RAN_OUT)]
    said = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert said.index(A_WAIT_THAT_RAN_OUT) < said.index(f"Found 2 elements with selector: {FIRST}")  # the warning first, then the reading
