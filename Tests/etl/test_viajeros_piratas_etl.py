"""Viajeros Piratas reads its pages in a browser: what it waits for on a page, what a run says of it (T-417), and what a handler says of the error it caught (T-447).

Nothing here opens a browser. The loop of the ETL over the pages is driven with the browser doubled on its module: a page is
asked for, waited for and read, from deal cards made up for this file. No address is real (the base is
``https://example.invalid/``, made up) and everything the ETL writes goes under tmp_path, never data/.
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.etl.goldigging import viajeros_piratas_etl as viajeros
from src.exceptions.etl import ETLError
from src.models.ecommerce import TravelDeal, TravelDealRawData
from Tests.conftest import run_coroutine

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
    finds them and ``visible`` those under which one is there for a wait to end (the same ones unless said otherwise). ``html`` is, by
    number of a page, what ``content()`` gives while the browser holds it, and ``navigation_raises`` the error the navigation of a page
    raises (the browser then holds the page it held). What the ETL asks of the page is kept, and the pages it was asked for.
    """

    def __init__(self, cards_by_page: dict[int, list[_Card]], found_by: frozenset[str] = frozenset({FIRST}), visible: frozenset[str] | None = None, html: dict[int, str] | None = None, navigation_raises: dict[int, BaseException] | None = None) -> None:
        self.cards_by_page = cards_by_page
        self.found_by = found_by
        self.visible = found_by if visible is None else visible
        self.html = html or {}
        self.navigation_raises = navigation_raises or {}
        self.number = 1
        self.asked: list[int] = []
        self.waited_for: list[str] = []
        self.read_with: list[str] = []

    def set_default_timeout(self, ms: int) -> None:  # a plain call in Playwright too, not one its caller awaits
        return None

    async def goto(self, url: str, **options: Any) -> None:
        number = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
        self.asked.append(number)
        if number in self.navigation_raises:
            raise self.navigation_raises[number]
        self.number = number

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        return None

    async def content(self) -> str:
        return self.html.get(self.number, "<html><body></body></html>")

    async def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        self.waited_for.append(selector)
        if not any(part in self.visible for part in selector.split(", ")):  # as the browser does: the wait ends on an element of the list, or runs out
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded.")

    async def query_selector_all(self, selector: str) -> list[_Card]:
        self.read_with.append(selector)
        return list(self.cards_by_page.get(self.number, [])) if selector in self.found_by else []


class _Browser:
    """Playwright, its chromium, the context and the page: one object standing for all four, as the ETL drives them. It counts its
    readings: the browser is entered once per reading."""

    def __init__(self, page: _Page) -> None:
        self.page = page
        self.readings = 0
        self.chromium = self

    async def __aenter__(self) -> "_Browser":
        self.readings += 1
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


def _read_pages(
    monkeypatch,
    caplog,
    *pages: list[_Card],
    found_by: frozenset[str] = frozenset({FIRST}),
    visible: frozenset[str] | None = None,
    break_it: Callable[[viajeros.ViajerosPrivatasETL, _Page], None] | None = None,
    html: dict[int, str] | None = None,
    navigation_raises: dict[int, BaseException] | None = None,
    said_at: int = logging.INFO,
) -> tuple[list, _Page, viajeros.ViajerosPrivatasETL]:
    """Run the loop of the ETL over ``len(pages)`` pages, the N-th holding ``pages[N - 1]``: what it read, the page it read it from, and the ETL.

    ``break_it``, when given, is called with the ETL and its page before anything is read: a test makes a stage raise there. ``html`` and
    ``navigation_raises`` go to the page (see ``_Page``), and ``said_at`` is the level from which the lines of the ETL are captured. The ETL is
    handed back for its logger: the base class names it, and a test reads the name off the instance to select the lines of the ETL (T-491).
    """
    page = _Page(dict(enumerate(pages, 1)), found_by, visible, html, navigation_raises)
    monkeypatch.setattr(viajeros, "async_playwright", lambda: _Browser(page))  # the module imports the name at its top: the double goes on the module
    etl = viajeros.ViajerosPrivatasETL(max_pages=len(pages))
    etl.base_url = "https://example.invalid/"  # a made-up address: no site is asked
    etl.enable_checkpointing = False
    if break_it is not None:
        break_it(etl, page)

    with caplog.at_level(said_at, logger=etl.logger.name):
        return run_coroutine(etl._extract_async()), page, etl


def _said_of_the_pages(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run that counts the deals of a page or says it has none."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith("Extracted") and "deals from page" in record.getMessage() or record.getMessage().startswith("No deals found on page")]


def test_a_page_is_counted_once(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. Each page said “Extracted N deals from page P” twice: once where the page is read and once more in the loop over the pages. Both counted the same thing, the deals the page gave. The line of the loop stays, on the logger of the ETL; since T-477 it goes out at DEBUG."""
    deals, _, etl = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")], [_Card("Tren a Sevilla", "Desde 19€", "hace 5 horas", href="/viajes/sevilla")], said_at=logging.DEBUG)

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma", "Tren a Sevilla"]  # the same deals as before
    assert _said_of_the_pages(caplog) == [("DEBUG", "Extracted 2 deals from page 1"), ("DEBUG", "Extracted 1 deals from page 2")]
    assert all(record.name == etl.logger.name for record in caplog.records if record.getMessage().startswith("Extracted") and "deals from page" in record.getMessage())


def test_a_page_whose_cards_give_no_deal_is_said_by_its_warning_alone(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. On the one path where the two lines said different things they spoke of a page that gave nothing: the inner one counted “Extracted 0 deals from page P” and the loop warned “No deals found on page P”. The warning says it, once."""
    deals, _, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas")], [_Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma", whole=False)], said_at=logging.DEBUG)

    assert [deal.title for deal in deals] == ["Hotel en la playa"]  # the deal that could be read is kept, as before
    assert _said_of_the_pages(caplog) == [("DEBUG", "Extracted 1 deals from page 1"), ("WARNING", "No deals found on page 2")]


# --- What a page is waited for ----------------------------------------------------------------------

A_WAIT_THAT_RAN_OUT = "Timeout waiting for selectors: TimeoutError: Timeout 10000ms exceeded."  # the line of the handler, with what error_text keeps of the browser's error of a wait of ten seconds (T-447)


def _lines_that_ran_out(etl: viajeros.ViajerosPrivatasETL, caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run that says a wait ran out, among those written under the logger of ``etl`` (its name is read off the instance, T-491)."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith("Timeout waiting for selectors")]


def test_a_page_is_waited_for_with_what_it_is_read_with(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. The wait of every page asked for "article, .deal, .offer, .post", and the reader never reads with two of the four. The wait asks now for the list of the reader, joined by commas, and for nothing else."""
    _, page, _ = _read_pages(monkeypatch, caplog, [])  # a page without deals: the reader tries every selector it has

    assert len(page.waited_for) == 1  # still one wait a page
    assert set(page.waited_for[0].split(", ")) <= set(page.read_with)  # nothing is waited for that the page is not read with
    assert set(page.read_with) <= set(page.waited_for[0].split(", "))  # and the whole list of the reader is waited for
    assert page.waited_for[0] == ", ".join(page.read_with)  # in the order of the reader


def test_the_wait_ends_on_a_page_whose_deals_are_under_the_first_selector(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. In the log of production the deals were under the first selector of the list on every page, and under none of the four the wait asked for: the wait ran out on every page, ten seconds each, and a warning said so before the reading went on. On such a page the wait ends now, and nothing says it ran out."""
    deals, _, etl = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")])

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma"]  # the same deals as before
    assert _lines_that_ran_out(etl, caplog) == []


def test_a_wait_that_runs_out_is_one_warning_and_the_reading_goes_on(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-417. The day the page changes again and no deal is there in time, the wait runs out: its handler stays, with its line at WARNING on the logger of the ETL, and the reading goes on as before."""
    deals, _, etl = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")], visible=frozenset(), said_at=logging.DEBUG)

    assert [deal.title for deal in deals] == ["Hotel en la playa", "Vuelo a Roma"]
    assert _lines_that_ran_out(etl, caplog) == [("WARNING", A_WAIT_THAT_RAN_OUT)]
    said = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert said.index(A_WAIT_THAT_RAN_OUT) < said.index(f"Found 2 elements with selector: {FIRST}")  # the warning first, then the reading


# --- What a handler says of the error it caught (T-447) ------------------------------------------------
#
# Eight handlers wrote the error as it was. The message of an error of the browser carries its call log, which names the address of the
# page that was asked for, and an address can carry a key; so can the message of an error of a write. Each line says now what
# ``error_text`` keeps of the error (T-410): the class of an error whose message names an address, the class and the message of a local
# one. The level, the logger and the rest of the wording stay, and each handler still catches what it caught. The handler of the debug
# page went with the page that was saved on every run (T-449); the one of the evidence that replaced it says the same. The handler of
# the transform could not be reached, and went too (T-477).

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
    """One of the eight handlers: where its stage is, what makes that stage raise, the level of its line, what the line says of the error's
    place before the error, and the class of the error it is given."""

    where: str  # in a page (the reading), in the transform, in the load
    break_it: Callable[..., None]
    level: str
    line: str
    kind: type[Exception]


def _the_evidence(monkeypatch, etl, page, mistake) -> None:
    """The page shows none of its deals in time and has none to read, so its HTML is kept as evidence (T-449): the browser raises for that HTML."""
    page.visible = frozenset()  # the wait for the deals runs out
    page.cards_by_page[1] = []  # and no card is there to read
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
    pytest.param(_Handler("in a page", _the_evidence, "WARNING", "The HTML of page 1 could not be kept as evidence", PlaywrightError), id="the-evidence"),
    pytest.param(_Handler("in a page", _the_wait, "WARNING", "Timeout waiting for selectors", PlaywrightTimeoutError), id="the-wait"),
    pytest.param(_Handler("in a page", _a_deal_of_the_loop, "WARNING", "Error extracting deal 1 on page 1", PlaywrightError), id="a-deal-of-the-loop"),
    pytest.param(_Handler("in a page", _the_cards, "ERROR", "Error extracting deals from page 1", PlaywrightError), id="the-cards-of-a-page"),
    pytest.param(_Handler("in a page", _the_html_of_a_card, "WARNING", "Error extracting single deal", PlaywrightError), id="a-single-deal"),
    pytest.param(_Handler("in the transform", _the_price, "ERROR", "Error parsing deal data for vp_1_1", KeyError), id="parse"),
    pytest.param(_Handler("in the load", _the_json_file, "ERROR", "Error saving JSON file", OSError), id="the-json-file"),
    pytest.param(_Handler("in the load", _the_csv_file, "ERROR", "Error saving CSV file", ValueError), id="the-csv-file"),
]


@pytest.mark.parametrize("handler", HANDLERS)
def test_a_handler_says_the_class_of_an_error_whose_message_names_an_address(monkeypatch, caplog: pytest.LogCaptureFixture, handler: _Handler) -> None:
    """T-447. The handler wrote the error as it was, and the message of an error of the browser repeats the address of the page. The line says what ``error_text`` keeps of it now: its class alone. The level, the logger and the rest of the wording stay, the handler still catches, and the address is in no line. The handler of the JSON file of the load says it and lets the error out as ``ETLError`` now: the run ends, and the file of the run before stays (T-506)."""
    mistake = an_error_naming_an_address(handler.kind)
    etl = viajeros.ViajerosPrivatasETL(max_pages=1)
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):  # the loud levels alone: an address at INFO stays (T-446)
        if handler.where == "in a page":
            deals, _, _ = _read_pages(monkeypatch, caplog, [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas")], break_it=lambda read_etl, page: handler.break_it(monkeypatch, read_etl, page, mistake))
            assert len(deals) == (0 if handler.line.startswith(("Error extracting", "The HTML")) else 1)  # a failure before the cards are read spares them; one of the reading costs the deal; a page lost as a whole has none
        else:
            handler.break_it(monkeypatch, etl, None, mistake)
            if handler.where == "in the transform":
                assert etl.transform([a_raw_deal()]) == []  # the deal is skipped, as before
            elif handler.line == "Error saving JSON file":
                with pytest.raises(ETLError) as caught:
                    etl.load([a_deal()])
                assert caught.value.__cause__ is mistake  # the error of the write is under the one the load ends with
                assert not (etl.output_dir / "viajeros_piratas_deals.json").exists()  # the file whose write failed is not there, as before
            else:
                etl.load([a_deal()])
                assert (etl.output_dir / "viajeros_piratas_deals.json").exists()  # the JSON is written; the CSV is the one that failed, as before

    loud = [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith(handler.line)]
    assert loud == [(handler.level, f"{handler.line}: {handler.kind.__name__}")]
    assert KEY not in caplog.text and THE_ADDRESS not in caplog.text  # the message of the error, with its address and its key, is in no line


# --- The transform has no handler of its own (T-477) ---------------------------------------------------
#
# ``transform()`` wrapped its call to the parser in a handler of five classes, and the parser catches the same five first and answers
# ``None``: with the real parser the line of that handler was never written, and a class outside the five came out of both and failed
# the run, as the fail-loudly rule of AGENTS.md wants. The handler is gone. A record the parser refuses is ``None`` and is not loaded,
# as before, and the parser alone says it; and whatever comes out of the parser comes out of the transform, and fails the run.

THE_FIVE_CLASSES = [pytest.param(kind, id=kind.__name__) for kind in (ValueError, TypeError, KeyError, AttributeError, OverflowError)]  # what the parser catches
OUTSIDE_THE_FIVE = [pytest.param(kind, id=kind.__name__) for kind in (RuntimeError, IndexError)]


@pytest.mark.parametrize("kind", THE_FIVE_CLASSES + OUTSIDE_THE_FIVE)
def test_whatever_comes_out_of_the_parser_comes_out_of_the_transform(monkeypatch, caplog: pytest.LogCaptureFixture, kind: type[Exception]) -> None:
    """T-477. The parser raises out of itself (here: it is doubled, for a class it would otherwise catch). Nothing hides it in the transform any more: the same object comes out, no deal is loaded, and no line of the transform says it was skipped. With the real parser none of the five classes comes out (the test after this one); an error outside them did come out before, and still does."""
    mistake = an_error_naming_an_address(kind)
    etl = viajeros.ViajerosPrivatasETL(max_pages=1)
    monkeypatch.setattr(etl, "_parse_deal_data", failing_at_once_with(mistake))

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(kind) as caught:
        etl.transform([a_raw_deal()])

    assert caught.value is mistake
    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING] == []  # the handler of the transform is gone, and its line with it (the line of the constructor stays at INFO)


def test_a_record_the_real_parser_refuses_is_not_loaded_and_the_parser_alone_says_it(caplog: pytest.LogCaptureFixture) -> None:
    """T-477. The price of a record is not text: reading it raises a ``TypeError`` inside the real parser, one of the five classes it catches. The parser answers ``None``, the record is not loaded and the next one is, as before. The parser alone says it, with the line it always wrote; the handler of the transform, gone, never wrote its own over a real record."""
    refused = a_raw_deal().model_copy(update={"price_text": 123})  # the copy is not validated: a record no page gives
    etl = viajeros.ViajerosPrivatasETL(max_pages=1)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        deals = etl.transform([refused, a_raw_deal()])

    assert [deal.title for deal in deals] == ["Hotel en la playa"]  # the record refused is not loaded, and the next one is
    loud = [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING]
    assert len(loud) == 1 and loud[0][0] == "ERROR" and loud[0][1].startswith("Error parsing deal data for vp_1_1: TypeError")


def test_what_is_said_of_each_page_is_said_at_debug_and_the_address_stays_at_info(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-477. Three lines went out at INFO for every page next to the one of its address: “Scraping page N/M”, “Found N elements with selector” and “Extracted N deals from page”; ten pages made thirty of them in a run. They go out at DEBUG now, with the same words and on the logger of the ETL. The line of the address (T-446) and the total of the reading stay at INFO."""
    deals, page, etl = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, [_Card("Tren a Sevilla", "Desde 19€", "hace 5 horas", href="/viajes/sevilla")], said_at=logging.DEBUG)

    assert [deal.title for deal in deals] == THE_TITLES + ["Tren a Sevilla"] and page.asked == [1, 2]
    said_at_info = [line for line in said_at(etl, "INFO", caplog) if not line[1].startswith("Initialized")]  # the line of the constructor, once a run, is not one of the pages: it stays
    assert said_at_info == [("INFO", "Generated URL: https://example.invalid/"), ("INFO", "Generated URL: https://example.invalid/?page=2"), ("INFO", "Extracted 3 total deals from 2 pages")]
    assert said_at(etl, "DEBUG", caplog) == [
        ("DEBUG", "Scraping page 1/2"),
        ("DEBUG", f"Found 2 elements with selector: {FIRST}"),
        ("DEBUG", "Extracted 2 deals from page 1"),
        ("DEBUG", "Scraping page 2/2"),
        ("DEBUG", f"Found 1 elements with selector: {FIRST}"),
        ("DEBUG", "Extracted 1 deals from page 2"),
    ]


# --- What a page that could not be read leaves (T-449) ------------------------------------------------
#
# The HTML of the first page was written to ``output/debug_viajeros_piratas.html`` on every run, with a line at INFO, and nothing
# read the file. Nothing is written while the pages load now. A page whose deals are lost leaves its HTML there, as evidence: one
# file, overwritten by the next page that fails, and one line at WARNING names it by its path from the root of the project.
#
# What fails, for this scraper: a navigation that runs out of time (the reading ends there), a navigation that raises another error
# (the page is lost and the next one is read), and a page that showed none of its deals in time and has none to read. A page that
# showed its listing with no deal in it is simply empty: its warnings say so, as before, and nothing is kept. Nor does a page that was
# read, when the pause after it cannot be made: what failed there is no page.

KEPT_PAGE = Path("data") / "viajeros_piratas" / "output" / "debug_viajeros_piratas.html"  # the file of the evidence, as its line names it
THE_LISTING = "<html><body>The listing as the browser holds it: made up for this file</body></html>"
THE_ERROR_PAGE = "<html><body>The page the browser shows for a navigation it refused: made up for this file</body></html>"
A_PAGE_OF_CARDS = [_Card("Hotel en la playa", "Desde 99€", "hace 21 horas"), _Card("Vuelo a Roma", "Desde 39€", "hace 2 horas", href="/vuelos/roma")]
THE_TITLES = ["Hotel en la playa", "Vuelo a Roma"]
EVIDENCE_OF = "could not be read: its HTML is kept as evidence in " + KEPT_PAGE.as_posix()  # what the line of the evidence says after the page


def the_evidence(etl: viajeros.ViajerosPrivatasETL, caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run, among those written under the logger of ``etl``, that speaks of the evidence."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and "evidence" in record.getMessage()]


def the_kept_page() -> Path:
    """Where the evidence is written: under the root of the project, which the fixture of this file sends to tmp_path."""
    return Path(get_settings().project_root) / KEPT_PAGE


def nothing_is_kept(caplog: pytest.LogCaptureFixture) -> None:
    """No file of evidence is under the root of the project, and no message of the run speaks of one."""
    assert not the_kept_page().exists()
    said = "\n".join(record.getMessage() for record in caplog.records).lower()
    assert "evidence" not in said and "debug" not in said, said


def said_at(etl: viajeros.ViajerosPrivatasETL, level: str, caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run at ``level``, among those written under the logger of ``etl``, in order."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelname == level]


def test_pages_that_load_and_are_read_leave_no_page_and_no_line(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The first page used to be saved on every run, with a line at INFO. Two pages give their deals: no file is written and no line speaks of one, at any level."""
    deals, page, _ = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, html={1: THE_LISTING, 2: THE_LISTING}, said_at=logging.DEBUG)

    assert [deal.title for deal in deals] == THE_TITLES * 2 and page.asked == [1, 2]
    nothing_is_kept(caplog)


def test_a_page_whose_navigation_runs_out_of_time_leaves_its_html_as_evidence(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The navigation of the second page runs out of time: the reading ends there, as before, with what the first page gave. The HTML the browser holds is kept, and one line at WARNING names the page and the file."""
    deals, page, etl = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, html={1: THE_LISTING}, navigation_raises={2: an_error_naming_an_address(PlaywrightTimeoutError)})

    assert [deal.title for deal in deals] == THE_TITLES and page.asked == [1, 2]
    assert said_at(etl, "ERROR", caplog) == [("ERROR", "Timeout on page 2")]  # the line of the reading, as before
    assert the_evidence(etl, caplog) == [("WARNING", f"Page 2 {EVIDENCE_OF}")]
    assert the_kept_page().read_text(encoding="utf-8") == THE_LISTING  # what the browser held when the reading ended: it never left the first page
    assert KEY not in caplog.text and THE_ADDRESS not in caplog.text


def test_a_page_whose_navigation_raises_leaves_its_html_as_evidence_and_the_next_one_is_read(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The navigation of the first page raises: the page is lost and the next one is read, as before. What the browser holds is kept for the page that was lost, and one line says so."""
    deals, page, etl = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, html={1: THE_ERROR_PAGE}, navigation_raises={1: an_error_naming_an_address(PlaywrightError)})

    assert [deal.title for deal in deals] == THE_TITLES and page.asked == [1, 2]  # the page that failed costs that page alone, as before
    assert said_at(etl, "ERROR", caplog) == [("ERROR", "Error on page 1: Error")]
    assert the_evidence(etl, caplog) == [("WARNING", f"Page 1 {EVIDENCE_OF}")]
    assert the_kept_page().read_text(encoding="utf-8") == THE_ERROR_PAGE
    assert KEY not in caplog.text and THE_ADDRESS not in caplog.text


def test_a_page_that_showed_no_deal_in_time_and_has_none_leaves_its_html_as_evidence(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The wait for the deals runs out and no card is read: the page is lost. Its warnings say so, as before; the HTML is kept, and one line says it, next to the warning of the page."""
    deals, page, etl = _read_pages(monkeypatch, caplog, [], visible=frozenset(), html={1: THE_LISTING})

    assert deals == [] and page.asked == [1]
    assert said_at(etl, "WARNING", caplog) == [("WARNING", A_WAIT_THAT_RAN_OUT), ("WARNING", "No deal elements found on page 1"), ("WARNING", f"Page 1 {EVIDENCE_OF}"), ("WARNING", "No deals found on page 1")]
    assert the_kept_page().read_text(encoding="utf-8") == THE_LISTING


def test_a_page_that_is_simply_empty_keeps_nothing(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The listing is there, with no deal in it: the wait ends and no card has the text of a deal. The page is not one that failed: its warnings say it, as before, no file is written and no line speaks of one."""
    deals, _, etl = _read_pages(monkeypatch, caplog, [], html={1: THE_LISTING}, said_at=logging.DEBUG)

    assert deals == []
    assert said_at(etl, "WARNING", caplog) == [("WARNING", "No deal elements found on page 1"), ("WARNING", "No deals found on page 1")]
    nothing_is_kept(caplog)


def test_when_the_evidence_cannot_be_kept_one_line_says_so_and_the_reading_goes_on(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The browser raises for the HTML of a page that was lost: one line at WARNING says it, with the class of the error and none of its address, no file is there, and each of the pages is still read."""
    refused = {number: an_error_naming_an_address(PlaywrightError) for number in (2, 3)}

    def losing_the_html(etl, page) -> None:
        page.content = failing_with(an_error_naming_an_address(PlaywrightError))

    deals, page, etl = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, html={1: THE_LISTING}, navigation_raises=refused, break_it=losing_the_html)

    assert [deal.title for deal in deals] == THE_TITLES and page.asked == [1, 2, 3]  # the reading goes on to the last page, as it does without the evidence
    assert the_evidence(etl, caplog) == [("WARNING", f"The HTML of page {number} could not be kept as evidence: Error") for number in (2, 3)]
    assert not the_kept_page().exists()
    assert KEY not in caplog.text and THE_ADDRESS not in caplog.text


def test_a_page_that_was_read_and_whose_pause_cannot_be_made_keeps_no_evidence(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The pause after a page is read raises: the loop catches the error, as before, and the page after it is read. The page was read, so its HTML is no evidence: nothing is kept."""
    mistake = ValueError("the pause cannot be made")  # a local error, as one of the browser is

    def losing_the_pause(etl, page) -> None:
        async def waiting(ms: int) -> None:
            if ms == 2000:  # the pause between two pages: the three seconds before a page is read stay
                raise mistake

        page.wait_for_timeout = waiting

    deals, page, etl = _read_pages(monkeypatch, caplog, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS, html={1: THE_LISTING}, break_it=losing_the_pause)

    assert [deal.title for deal in deals] == THE_TITLES * 2 and page.asked == [1, 2]
    assert said_at(etl, "ERROR", caplog) == [("ERROR", f"Error on page {number}: ValueError: the pause cannot be made") for number in (1, 2)]  # the line of the loop, as before
    nothing_is_kept(caplog)


# --- The reading gets a loop, and is made once (the twin of T-441 in Viajeros) --------------------------------
#
# ``extract()`` wrapped the whole reading in a handler of ``RuntimeError``, for the thread where asyncio has no loop to give, and
# answered with it any such error raised inside the reading, by the browser or by asyncio: a second run of the whole reading, with
# the browser entered twice. The scraper of Gumroad lost that shape first (T-441); this one gets the same.


def an_etl_over(monkeypatch, *pages: list[_Card]) -> tuple[viajeros.ViajerosPrivatasETL, _Browser]:
    """The ETL over ``pages``, as the cycle builds it, with the browser of this file installed: a test then calls ``extract()`` or ``run()`` itself."""
    browser = _Browser(_Page(dict(enumerate(pages, 1))))
    monkeypatch.setattr(viajeros, "async_playwright", lambda: browser)
    etl = viajeros.ViajerosPrivatasETL(max_pages=len(pages))
    etl.base_url = "https://example.invalid/"  # a made-up address: no site is asked
    return etl, browser


def calling_from_inside_a_loop(etl: viajeros.ViajerosPrivatasETL) -> list[TravelDealRawData]:
    """``extract()`` as a caller that has a loop of its own makes it: from a coroutine that a loop runs, through the helper (T-321)."""

    async def calling() -> list[TravelDealRawData]:
        return etl.extract()

    return run_coroutine(calling())


# The two threads ``extract()`` can be called from.
CALLERS = [pytest.param(lambda etl: etl.extract(), id="from-a-thread-where-no-loop-runs"), pytest.param(calling_from_inside_a_loop, id="from-inside-a-running-loop")]

# An error raised inside the reading, before its first navigation. ``RuntimeError`` is the class the old handler caught.
RAISED_INSIDE_THE_READING = [pytest.param(RuntimeError("Event loop is closed"), id="a-RuntimeError"), pytest.param(ValueError("the answer holds no price"), id="another-error")]


@pytest.mark.parametrize("call", CALLERS)
def test_extract_reads_once_whatever_thread_asks_for_it(monkeypatch, call: Callable[[viajeros.ViajerosPrivatasETL], list[TravelDealRawData]]) -> None:
    """A thread where no loop runs gets the reading on a loop of its own, and a thread where one runs gets it on another loop, in a thread of its own: the same deals come out, and the browser is entered once."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # the loop through the helper, in a thread (T-321)
    etl, browser = an_etl_over(monkeypatch, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS)

    deals = call(etl)

    assert [deal.title for deal in deals] == THE_TITLES * 2 and browser.readings == 1


@pytest.mark.parametrize("call", CALLERS)
@pytest.mark.parametrize("mistake", RAISED_INSIDE_THE_READING)
def test_an_error_raised_inside_the_reading_comes_out_and_the_reading_is_not_made_again(monkeypatch, call: Callable[[viajeros.ViajerosPrivatasETL], list[TravelDealRawData]], mistake: Exception) -> None:
    """The browser gives no context: the error is raised before any navigation, outside the handlers of the loop. ``extract()`` caught every ``RuntimeError`` there and answered it with a second run of the whole reading. The error comes out now, the same object, after one reading."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    etl, browser = an_etl_over(monkeypatch, A_PAGE_OF_CARDS)
    monkeypatch.setattr(browser, "new_context", failing_with(mistake))

    with pytest.raises(type(mistake)) as caught:
        call(etl)

    assert caught.value is mistake and browser.readings == 1
    assert browser.page.asked == []  # no page is asked for: the reading died before its first navigation


# --- A run reads every page, from the first one (a row of the next wave) ------------------------------------------------
#
# A checkpoint of a failed run said the page the reading had reached, and the next run started there with nothing read: ``load()``
# then overwrote the file of the deals with the tail alone, a file without its first pages and new by its mtime, so the freshness
# watcher said nothing. The source is ten pages and under a minute: a run reads every page now, from the first one, whatever a
# checkpoint left behind says. The checkpoint of the page goes with it. Nothing would read it, and the base class would still say
# “Resuming from checkpoint” over a run that starts again at the first page, and count it as resumed in its summary.

THE_TEN_TITLES = ["Hotel en la playa", "Vuelo a Roma", "Tren a Sevilla", "Crucero por el Nilo", "Escapada a Lisboa", "Ruta por los Pueblos Blancos", "Hotel rural en Asturias", "Vuelo a Nueva York", "Circuito por Japon", "Entrada a un parque"]  # one deal a page, ten pages
DEALS_FILE = Path("data") / "viajeros_piratas" / "output" / "viajeros_piratas_deals.json"  # the file the load writes


def a_checkpoint_left_behind(etl: viajeros.ViajerosPrivatasETL, page: int) -> str:
    """A checkpoint under ``checkpoints/latest.json``, as one stayed when a run died after the page ``page`` was read. The text written is returned."""
    left = etl_base.ETLCheckpoint(etl_name=etl.name, checkpoint_id=f"{etl.name}_left-behind", timestamp=viajeros.utc_now(), processed_count=page, metadata={"current_page": page})
    text = left.model_dump_json(indent=2)
    (etl.checkpoint_dir / "latest.json").write_text(text, encoding="utf-8")
    return text


def titles_in_the_file(etl: viajeros.ViajerosPrivatasETL) -> list[str]:
    """The titles of the deals in the file the load writes, in their order."""
    return [deal["title"] for deal in json.loads((Path(get_settings().project_root) / DEALS_FILE).read_text(encoding="utf-8"))]


def test_a_run_reads_from_the_first_page_whatever_a_checkpoint_left_behind_says_and_the_file_is_whole(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """A checkpoint left by a failed run says page 7. The next run asks for the ten pages, from the first one, and its file holds the ten deals: not the tail alone. Each page is counted once, as T-417 pinned; nothing says that the reading resumed, and the summary of the run counts it as a new run."""
    etl, browser = an_etl_over(monkeypatch, *[[_Card(title, "Desde 99€", "hace 21 horas")] for title in THE_TEN_TITLES])
    left = a_checkpoint_left_behind(etl, page=7)
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        etl.run()

    assert browser.page.asked == list(range(1, 11))  # every page, from the first one
    assert titles_in_the_file(etl) == THE_TEN_TITLES  # the file is whole
    assert _said_of_the_pages(caplog) == [("DEBUG", f"Extracted 1 deals from page {number}") for number in range(1, 11)]  # T-417: a page is counted once, by the loop (at DEBUG since T-477), and no page is said to have none
    assert "Resuming from" not in caplog.text  # nothing says the reading resumed: it did not
    assert json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))["checkpoint_status"] == "new_run"
    assert (etl.checkpoint_dir / "latest.json").read_text(encoding="utf-8") == left  # the checkpoint left behind is neither read nor removed: nothing reads such a file any more


def test_a_run_leaves_no_checkpoint_whatever_way_it_ends(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """A run whose transform fails after its pages were read ends with ``ETLError``, as before, and leaves no checkpoint of its pages: a later run would start again at the first page, so the file would say nothing true."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)  # no wait between the attempts of the base class
    etl, _ = an_etl_over(monkeypatch, A_PAGE_OF_CARDS, A_PAGE_OF_CARDS)
    monkeypatch.setattr(etl, "transform", failing_at_once_with(ValueError("the transform failed")))

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError):
        etl.run()

    assert not (etl.checkpoint_dir / "latest.json").exists()
