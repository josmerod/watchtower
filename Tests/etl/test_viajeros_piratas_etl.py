"""Viajeros Piratas reads its pages in a browser: what it waits for on a page, what a run says of it (T-417), and what a handler says of the error it caught (T-447).

Nothing here opens a browser. The loop of the ETL over the pages is driven with the browser doubled on its module: a page is
asked for, waited for and read, from deal cards made up for this file. No address is real (the base is
``https://example.invalid/``, made up) and everything the ETL writes goes under tmp_path, never data/.
"""

import logging
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.config.settings import get_settings
from src.etl.goldigging import viajeros_piratas_etl as viajeros
from src.models.ecommerce import TravelDeal, TravelDealRawData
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

    def __init__(self, *lines: str, href: str = "/vacaciones/un-hotel", whole: bool = True, gone: BaseException | None = None) -> None:
        self.lines = lines
        self.href = href
        self.whole = whole  # False: the card is gone from the page while it is being read
        self.gone = gone  # the error the browser raises for the HTML of the card, when it is given

    async def inner_text(self) -> str:
        return "\n".join(self.lines)

    async def inner_html(self) -> str:
        if self.gone is not None:
            raise self.gone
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


def _read_pages(monkeypatch, caplog, *pages: list[_Card], found_by: frozenset[str] = frozenset({FIRST}), visible: frozenset[str] | None = None, break_it: Callable[[viajeros.ViajerosPrivatasETL, _Page], None] | None = None) -> tuple[list, _Page]:
    """Run the loop of the ETL over ``len(pages)`` pages, the N-th holding ``pages[N - 1]``: what it read, and the page it read it from.

    ``break_it``, when given, is called with the ETL and its page before anything is read: a test makes a stage raise there.
    """
    page = _Page(dict(enumerate(pages, 1)), found_by, visible)
    monkeypatch.setattr(viajeros, "async_playwright", lambda: _Browser(page))  # the module imports the name at its top: the double goes on the module
    etl = viajeros.ViajerosPrivatasETL(max_pages=len(pages))
    etl.base_url = "https://example.invalid/"  # a made-up address: no site is asked
    etl.enable_checkpointing = False
    if break_it is not None:
        break_it(etl, page)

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

A_WAIT_THAT_RAN_OUT = "Timeout waiting for selectors: TimeoutError: Timeout 10000ms exceeded."  # the line of the handler, with what error_text keeps of the browser's error of a wait of ten seconds (T-447)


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


# --- What a handler says of the error it caught (T-447) ------------------------------------------------
#
# Nine handlers wrote the error as it was. The message of an error of the browser carries its call log, which names the address of the
# page that was asked for, and an address can carry a key; so can the message of an error of a write. Each line says now what
# ``error_text`` keeps of the error (T-410): the class of an error whose message names an address, the class and the message of a local
# one. The level, the logger and the rest of the wording stay, and each handler still catches what it caught.

THE_ADDRESS = "https://example.invalid/vacaciones/un-hotel?key=NOT-A-REAL-KEY"  # made up, the key too: what the call log of the browser repeats
KEY = "NOT-A-REAL-KEY"


def an_error_naming_an_address(kind: type[Exception]) -> Exception:
    """An error of ``kind``, raised here and caught at once, whose message carries the made-up address: as the call log of the browser does."""
    with pytest.raises(kind) as caught:
        raise kind(f"the element of {THE_ADDRESS} is gone")
    return caught.value


def failing_with(mistake: BaseException) -> Callable[..., Any]:
    """A stage its caller awaits, which raises ``mistake``."""

    async def stage(*args: object, **options: object) -> None:
        raise mistake

    return stage


def failing_at_once_with(mistake: BaseException) -> Callable[..., Any]:
    """A stage its caller does not await, which raises ``mistake``."""

    def stage(*args: object, **options: object) -> None:
        raise mistake

    return stage


def a_raw_deal() -> TravelDealRawData:
    """One deal as the reading of a page hands it to the transform; the address of its link is the one made up for this file."""
    return TravelDealRawData(deal_id="vp_1_1", raw_content="<a>Hotel en la playa</a>", text_content="Hotel en la playa\nDesde 99€\nhace 21 horas", title="Hotel en la playa", price_text="99€", time_text="hace 21 horas", link=THE_ADDRESS, page_number=1, position=1, fetched_at=viajeros.utc_now())


def a_deal() -> TravelDeal:
    """One deal as the transform hands it to the load."""
    return viajeros.ViajerosPrivatasETL(max_pages=1)._parse_deal_data(a_raw_deal())


class _Handler(NamedTuple):
    """One of the nine handlers: where its stage is, what makes that stage raise, the level of its line, what the line says of the error's
    place before the error, and the class of the error it is given."""

    where: str  # in a page (the reading), in the transform, in the load
    break_it: Callable[..., None]
    level: str
    line: str
    kind: type[Exception]


def _the_debug_page(monkeypatch, etl, page, mistake) -> None:
    """The content of the first page, saved as HTML before anything is read, raises."""
    page.content = failing_with(mistake)


def _the_wait(monkeypatch, etl, page, mistake) -> None:
    """The wait for the deals of the page raises: a wait that ran out, as the browser writes it."""
    page.wait_for_selector = failing_with(mistake)


def _a_deal_of_the_loop(monkeypatch, etl, page, mistake) -> None:
    """The reading of one deal raises out of itself: the handler of the loop over the cards is the only one left to catch it."""
    monkeypatch.setattr(etl, "_extract_single_deal", failing_with(mistake))


def _the_cards(monkeypatch, etl, page, mistake) -> None:
    """The page is asked for its cards and raises."""
    page.query_selector_all = failing_with(mistake)


def _the_html_of_a_card(monkeypatch, etl, page, mistake) -> None:
    """The text of the card is read and its HTML is not: the element went from the page meanwhile."""
    page.cards_by_page[1] = [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas", gone=mistake)]


def _the_parsing(monkeypatch, etl, page, mistake) -> None:
    """The parsing of a deal raises out of itself."""
    monkeypatch.setattr(etl, "_parse_deal_data", failing_at_once_with(mistake))


def _the_price(monkeypatch, etl, page, mistake) -> None:
    """The price of a deal cannot be read."""
    monkeypatch.setattr(etl, "_extract_price", failing_at_once_with(mistake))


def _the_json_file(monkeypatch, etl, page, mistake) -> None:
    """The JSON file cannot be written."""
    monkeypatch.setattr(viajeros, "write_json_whole", failing_at_once_with(mistake))


def _the_csv_file(monkeypatch, etl, page, mistake) -> None:
    """The CSV file cannot be written."""
    monkeypatch.setattr("pandas.DataFrame.to_csv", failing_at_once_with(mistake))


HANDLERS = [
    pytest.param(_Handler("in a page", _the_debug_page, "WARNING", "Failed to save debug HTML", PlaywrightError), id="debug-html"),
    pytest.param(_Handler("in a page", _the_wait, "WARNING", "Timeout waiting for selectors", PlaywrightTimeoutError), id="the-wait"),
    pytest.param(_Handler("in a page", _a_deal_of_the_loop, "WARNING", "Error extracting deal 1 on page 1", PlaywrightError), id="a-deal-of-the-loop"),
    pytest.param(_Handler("in a page", _the_cards, "ERROR", "Error extracting deals from page 1", PlaywrightError), id="the-cards-of-a-page"),
    pytest.param(_Handler("in a page", _the_html_of_a_card, "WARNING", "Error extracting single deal", PlaywrightError), id="a-single-deal"),
    pytest.param(_Handler("in the transform", _the_parsing, "ERROR", "Error transforming deal vp_1_1", ValueError), id="transform"),
    pytest.param(_Handler("in the transform", _the_price, "ERROR", "Error parsing deal data for vp_1_1", KeyError), id="parse"),
    pytest.param(_Handler("in the load", _the_json_file, "ERROR", "Error saving JSON file", OSError), id="the-json-file"),
    pytest.param(_Handler("in the load", _the_csv_file, "ERROR", "Error saving CSV file", ValueError), id="the-csv-file"),
]


@pytest.mark.parametrize("handler", HANDLERS)
def test_a_handler_says_the_class_of_an_error_whose_message_names_an_address(monkeypatch, caplog: pytest.LogCaptureFixture, handler: _Handler) -> None:
    """T-447. The handler wrote the error as it was, and the message of an error of the browser repeats the address of the page. The line says what ``error_text`` keeps of it now: its class alone. The level, the logger and the rest of the wording stay, the handler still catches, and the address is in no line."""
    mistake = an_error_naming_an_address(handler.kind)
    etl = viajeros.ViajerosPrivatasETL(max_pages=1)
    with caplog.at_level(logging.WARNING, logger=LOGGER):  # the loud levels alone: an address at INFO stays (T-446)
        if handler.where == "in a page":
            deals, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas")], break_it=lambda read_etl, page: handler.break_it(monkeypatch, read_etl, page, mistake))
            assert len(deals) == (0 if handler.line.startswith("Error extracting") else 1)  # a failure before the cards are read spares them; one of the reading costs the deal
        else:
            handler.break_it(monkeypatch, etl, None, mistake)
            if handler.where == "in the transform":
                assert etl.transform([a_raw_deal()]) == []  # the deal is skipped, as before
            else:
                etl.load([a_deal()])
                assert (etl.output_dir / "viajeros_piratas_deals.json").exists() is (handler.line == "Error saving CSV file")  # the file whose write failed is not there, as before

    assert [(record.levelname, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.getMessage().startswith(handler.line)] == [(handler.level, f"{handler.line}: {handler.kind.__name__}")]
    assert KEY not in caplog.text and THE_ADDRESS not in caplog.text  # the message of the error, with its address and its key, is in no line
