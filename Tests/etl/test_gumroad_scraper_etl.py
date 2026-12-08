"""The search of Gumroad: what the reading does when the end of the search cannot be read from a page (T-480), and what the load does
when the file of the run before cannot be read whole (T-493).

After every offset the scraper asks the page in front of it whether the search goes on. A page that is not the JSON of the search,
a read that raises, and an answer that names no total ended the search there without a word at WARNING: the run saved what it had
read and ended well, and the offsets behind were never read. They count now as an offset that could not be read: it is asked again,
three times, as for any page that fails (T-414), and the third failed ask ends the reading with an error.

A file of the run before that is there and cannot be read whole, or that holds a record the model refuses, ends the run with an error
before anything is written: until 2026-12-08 the load went on with what it could take of the file, and wrote the JSON and the CSV
with that, and the products it left out were lost.

Nothing here opens a browser. The loop of the ETL over the offsets is driven with the browser doubled on its module, over pages of
the search made up for this file. Every address a test gives is made up (the base is ``https://example.invalid/``, made up) and
everything the ETL writes goes under tmp_path, never data/.
"""

import asyncio
import inspect
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.etl.goldigging import gumroad_scraper_etl as module
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from Tests.conftest import run_coroutine

FILE = Path("data") / "gumroad_scraper" / "output" / "gumroad_free_products.json"  # where the load writes, under the root of the settings
KEPT_PAGE = Path("data") / "gumroad_scraper" / "output" / "debug_page_content.html"  # the evidence of a page that could not be read (T-449)
THE_ADDRESS = "https://example.invalid/products/search?key=NOT-A-REAL-KEY"  # made up, the key too: what the call log of the browser repeats
KEY = "NOT-A-REAL-KEY"

KEPT = {"product_id": "kept", "name": "Kept from the run before", "price": "Free", "url": "https://example.invalid/l/kept", "fetched_at": "2026-12-05 06:00:00.000000", "parsed_at": "2026-12-05 06:00:00.000000"}  # a product as a run before wrote it, at a made-up address
PREVIOUS_FILE = json.dumps([KEPT]).encode()  # the file of the run before, byte for byte


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path. No real browser either: a test that
    reaches one forgot to install the browser of this file. No wait between the attempts of the base class. And the loop of
    ``extract()`` through the helper of the suite, in a thread (T-321)."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(module, "async_playwright", no_browser)
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(asyncio, "run", run_coroutine)


def no_browser() -> Any:
    """In place of the browser, for a test that forgot to install the one of this file: it must never launch a real one."""

    raise AssertionError("a real browser was about to be launched: the test must install the browser of this file")


def a_page_of(offset: int, products: int, total: int | None = None) -> str:
    """A page of the search as the scraper reads it: ``products`` products of ``offset``, in a search said to hold ``total`` products
    (nothing said when it is None). The addresses of the products are made up: no site is asked."""
    listings = [{"permalink": f"{offset}-{number}", "name": f"Product {offset}-{number} of the page", "price_cents": 0, "url": f"https://example.invalid/l/{offset}-{number}"} for number in range(1, products + 1)]
    answer: dict[str, Any] = {"products": listings}
    if total is not None:
        answer["total"] = total
    return "<html><body><pre>" + json.dumps(answer) + "</pre></body></html>"


NOT_THE_SEARCH = "<html><body><h1>Un momento</h1><p>The page the site answers while it is not the search: made up for this file.</p></body></html>"  # a page that is not JSON
AN_EMPTY_PAGE = "<html><body></body></html>"


def what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the lines of the reading quote."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


class _Browser:
    """Playwright, its chromium, the context and the page: one object standing for all four, as the ETL drives them. ``pages`` maps an
    offset to the page its navigation answers, every time the offset is asked; an offset missing from it answers an empty page.
    ``refuses`` is asked before every read of the content of the page, with the offset, the number of that ask of the offset and the
    number of that read since the navigation (the first read after a navigation is the one of the products, the second the one of the
    end of the search): the error it answers is raised, and ``None`` lets the page answer. The offsets asked for are kept, in
    order, in ``asked``."""

    def __init__(self, pages: dict[int, str], refuses: Callable[[int, int, int], BaseException | None]) -> None:
        self.pages = pages
        self.refuses = refuses
        self.offset = 0
        self.read = 0  # the reads of the content since the last navigation
        self.asks: dict[int, int] = {}  # how many times each offset was asked for
        self.page = AN_EMPTY_PAGE
        self.asked: list[int] = []
        self.chromium = self

    async def __aenter__(self) -> "_Browser":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: Any) -> "_Browser":
        return self

    async def new_context(self, **options: Any) -> "_Browser":
        return self

    async def new_page(self) -> "_Browser":
        return self

    async def close(self) -> None:
        return None

    def set_default_timeout(self, ms: int) -> None:  # a plain call in Playwright too, not one its caller awaits
        return None

    async def goto(self, url: str, **options: Any) -> None:
        self.offset = int(parse_qs(urlsplit(url).query).get("from", ["0"])[0])
        self.read = 0
        self.asked.append(self.offset)
        self.asks[self.offset] = self.asks.get(self.offset, 0) + 1
        self.page = self.pages.get(self.offset, AN_EMPTY_PAGE)

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        return None

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def content(self) -> str:
        self.read += 1
        mistake = self.refuses(self.offset, self.asks[self.offset], self.read)
        if mistake is not None:
            raise mistake
        return self.page


def nothing(offset: int, ask: int, read: int) -> None:
    """No read of the content of a page raises."""
    return None


THE_READ_OF_THE_END = 2  # the second read of the content after a navigation: the one of the end of the search


def a_browser_over(monkeypatch, pages: dict[int, str], refuses: Callable[[int, int, int], BaseException | None] = nothing) -> _Browser:
    """Make ``async_playwright()`` answer, for the module, a browser over ``pages`` whose reads of the content raise as ``refuses`` says.
    The module imports the name at its top, so the browser is installed on the module itself."""
    browser = _Browser(pages, refuses)
    monkeypatch.setattr(module, "async_playwright", lambda: browser)
    return browser


def a_scraper_with_a_previous_file() -> module.GumroadScraperETL:
    """The scraper as the cycle runs it (a regular run, 500 products at most, three retries), asking a made-up address, with the file
    of the run before in place: a failed run must leave it as it is."""
    etl = module.GumroadScraperETL()
    etl.base_url = "https://example.invalid/products/search"  # a made-up address: no site is asked
    the_file().write_bytes(PREVIOUS_FILE)
    return etl


def the_file() -> Path:
    """The file the load writes, under the root of the project, which the fixture of this file sends to tmp_path."""
    return Path(get_settings().project_root) / FILE


def the_kept_page() -> Path:
    """Where the evidence is written: under the root of the project, which the fixture of this file sends to tmp_path."""
    return Path(get_settings().project_root) / KEPT_PAGE


def loud(etl: module.GumroadScraperETL, caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """``(level, message)`` of each line at WARNING or above that the logger of ``etl`` wrote, in order (its name is read off the instance, T-491)."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING]


def says_no_address(caplog: pytest.LogCaptureFixture) -> None:
    """No line holds the address the browser was asked for, nor its key."""
    assert THE_ADDRESS not in caplog.text and KEY not in caplog.text


def a_raised(error: BaseException) -> BaseException:
    """``error``, raised here and caught at once: it carries a frame, as the error of the browser does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


THE_READ_RUNS_OUT_OF_TIME = a_raised(PlaywrightTimeoutError(f'Page.content: Timeout 30000ms exceeded.\nCall log:\n  - waiting for "{THE_ADDRESS}"'))  # as Playwright writes it: the call log names the address
THE_PAGE_IS_GONE = a_raised(PlaywrightError(f'Page.content: Target page, context or browser has been closed\nCall log:\n  - navigating to "{THE_ADDRESS}", waiting until "load"'))

NO_TOTAL = "the JSON of the page names no total: it is not the JSON of the search"  # what the error of an answer without a total says
THE_DECODER = what_the_decoder_says(NOT_THE_SEARCH)  # a local message: the error of the decoder names no address


def the_end_of_every_ask_at(offset: int, mistake: BaseException) -> Callable[[int, int, int], BaseException | None]:
    """Every read of the end of the search at ``offset`` raises ``mistake``: the products of each ask are read, and its end is not."""
    return lambda at, ask, read: mistake if at == offset and read == THE_READ_OF_THE_END else None


class Unread(NamedTuple):
    """A way the end of the search cannot be read from the page of offset 2: the pages of the search, which reads of their content
    raise, what each ask of the offset says at ERROR, how the error of the run names its last ask, and the HTML the browser holds when
    the reading gives the offset up."""

    pages: dict[int, str]
    refuses: Callable[[int, int, int], BaseException | None]
    said: list[tuple[str, str]]
    how: str
    held: str

    @property
    def line(self) -> str:
        """What the scraper says when it gives the offset up: its line of ERROR, and the message of its error."""
        return f"Offset 2 asked 3 times in a row, the last time it failed with {self.how}: the run ends with 2 products read"


THE_FIRST_PAGE = a_page_of(0, 2, total=500)  # two products, in a search said to hold more: they are read before the offset that cannot be
THE_SECOND_PAGE = a_page_of(2, 2, total=500)  # two products of the second offset, in the same search: the page itself is fine, it is the read of its end that fails

# The three ways the end of the search cannot be read from the page of an offset (T-480): the page is not the JSON of the search; the
# read of the page raises, a time-out of the browser included; and the JSON names no total. A page that names no total is not the JSON
# of the search either: it counts as a page that could not be read, not as the end.
UNREAD = [
    pytest.param(
        Unread(pages={0: THE_FIRST_PAGE, 2: NOT_THE_SEARCH}, refuses=nothing, said=[("ERROR", f"Failed to parse JSON response at offset 2: JSONDecodeError: {THE_DECODER}"), ("ERROR", f"Error at offset 2: JSONDecodeError: {THE_DECODER}")], how=f"JSONDecodeError: {THE_DECODER}", held=NOT_THE_SEARCH),
        id="a-page-that-is-not-the-search",
    ),
    pytest.param(
        Unread(pages={0: THE_FIRST_PAGE, 2: THE_SECOND_PAGE}, refuses=the_end_of_every_ask_at(2, THE_READ_RUNS_OUT_OF_TIME), said=[("ERROR", "Error at offset 2: TimeoutError")], how="TimeoutError", held=THE_SECOND_PAGE),
        id="a-read-that-runs-out-of-time",
    ),
    pytest.param(
        Unread(pages={0: THE_FIRST_PAGE, 2: THE_SECOND_PAGE}, refuses=the_end_of_every_ask_at(2, THE_PAGE_IS_GONE), said=[("ERROR", "Error at offset 2: Error")], how="Error", held=THE_SECOND_PAGE),
        id="a-read-that-raises",
    ),
    pytest.param(
        Unread(pages={0: THE_FIRST_PAGE, 2: a_page_of(2, 2)}, refuses=nothing, said=[("ERROR", f"Error at offset 2: ValueError: {NO_TOTAL}")], how=f"ValueError: {NO_TOTAL}", held=a_page_of(2, 2)),  # two products, and no total: the products are read, the end is not
        id="an-answer-that-names-no-total",
    ),
]

EVIDENCE = f"Offset 2 could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}"  # the line of the evidence (T-449)


@pytest.mark.parametrize("unread", UNREAD)
def test_an_offset_whose_end_cannot_be_read_is_asked_three_times_and_the_reading_ends_with_an_error(monkeypatch, caplog: pytest.LogCaptureFixture, unread: Unread) -> None:
    """T-480. The end of the search cannot be read at offset 2: the offset is asked for again, with a pause before each new ask, as for a page that fails (T-414), and the third failed ask ends the reading with an ``ETLError`` that names the offset and what was read until then. Its HTML is kept as evidence once, when the reading gives the offset up (T-449)."""
    browser = a_browser_over(monkeypatch, unread.pages, unread.refuses)

    etl = a_scraper_with_a_previous_file()

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        with pytest.raises(ETLError) as caught:
            etl.extract()

    assert browser.asked == [0, 2, 2, 2]  # asked three times, and the reading ends there
    assert error_text(caught.value) == f"ETLError: {unread.line}" and caught.value.context == {"etl_name": "gumroad_scraper", "phase": "extract"}
    assert loud(etl, caplog) == [*unread.said * 3, ("ERROR", unread.line), ("WARNING", EVIDENCE)]
    assert the_kept_page().read_text(encoding="utf-8") == unread.held  # the page of the last ask, as the browser held it
    says_no_address(caplog)


@pytest.mark.parametrize("unread", UNREAD)
def test_through_the_base_class_the_run_fails_and_the_file_of_the_run_before_stays_as_it_was(monkeypatch, caplog: pytest.LogCaptureFixture, unread: Unread) -> None:
    """T-480. The base class asks the whole extraction again three times, and each attempt asks the offset three times. The run ends with ``ETLError``: nothing is loaded, the file of the run before stays byte for byte, and no line says that the search is over."""
    browser = a_browser_over(monkeypatch, unread.pages, unread.refuses)
    etl = a_scraper_with_a_previous_file()
    attempts = etl.max_retries + 1
    ended = None

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        try:
            etl.run()
        except ETLError as error:  # the way the run ends when its reading fails
            ended = error

    assert the_file().read_bytes() == PREVIOUS_FILE  # the file of the run before, byte for byte
    assert ended is not None and error_text(ended) == f"ETLError: ETL process 'gumroad_scraper' failed: ETLError: {unread.line}"
    assert browser.asked == [0, 2, 2, 2] * attempts  # three asks of the offset per attempt of the base class, and no more
    assert etl.metrics.is_successful is False and etl.metrics.records_loaded == 0
    assert loud(etl, caplog).count(("ERROR", unread.line)) == attempts
    assert "All results processed" not in caplog.text  # the search was never said to be over
    assert KEY not in caplog.text


def test_a_read_of_the_end_that_raises_once_and_answers_next_is_one_warning_and_the_search_goes_on(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-480. At offset 2 the read of the end of the search raises once: the ask counts as one that could not be read, the offset is asked again, and it answers. One line at WARNING names the offset and says how many asks before it failed; the search goes on to the next offset, and nothing is kept."""
    pages = {offset: a_page_of(offset, 2, total=6) for offset in (0, 2, 4)}
    browser = a_browser_over(monkeypatch, pages, lambda offset, ask, read: THE_PAGE_IS_GONE if (offset, ask, read) == (2, 1, THE_READ_OF_THE_END) else None)  # the end of the search at offset 2, on its first ask alone

    etl = a_scraper_with_a_previous_file()

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        products = etl.extract()

    assert [product.product_id for product in products] == ["0-1", "0-2", "2-1", "2-2", "4-1", "4-2"]  # every offset is read, once
    assert browser.asked == [0, 2, 2, 4]  # the offset is asked again, and the search goes on
    assert loud(etl, caplog) == [("ERROR", "Error at offset 2: Error"), ("WARNING", "The end of the search could not be read at offset 2 on 1 ask before this one: it is read now")]
    assert not the_kept_page().exists()  # an ask that fails and is followed by a good one keeps nothing (T-449)
    says_no_address(caplog)


def test_the_end_of_the_search_reached_ends_the_run_well_with_every_offset_read(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-480. A page that is the JSON of the search and says that the end is reached is the end, as it always was: the run ends well, as ``main()`` needs it to for the script to exit 0, each offset is asked once, the file holds what was read next to the products of the run before, and the search that is over is said once, at INFO."""
    browser = a_browser_over(monkeypatch, {0: a_page_of(0, 2, total=4), 2: a_page_of(2, 2, total=4)})
    etl = a_scraper_with_a_previous_file()

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        etl.run()

    assert etl.metrics.is_successful and etl.metrics.records_loaded == 4
    assert browser.asked == [0, 2]  # each offset once
    assert [product["product_id"] for product in json.loads(the_file().read_text(encoding="utf-8"))] == ["0-1", "0-2", "2-1", "2-2", "kept"]  # what it read first, then the run before
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("All results processed")] == ["All results processed: 4/4"]
    assert loud(etl, caplog) == [] and not the_kept_page().exists()  # the search that is over is no failure


# The limit of a run (T-480): what ``max_items`` means when the command line gives none
NO_LIMIT_GIVEN = [
    pytest.param(False, None, 500, id="a-regular-run-without-a-limit"),
    pytest.param(True, None, 10000, id="a-first-run-without-a-limit"),
    pytest.param(False, 48, 48, id="a-regular-run-with-a-limit"),
    pytest.param(True, 48, 48, id="a-first-run-with-a-limit"),
]


@pytest.mark.parametrize(("first_run", "given", "limit"), NO_LIMIT_GIVEN)
def test_a_run_that_is_given_no_limit_takes_the_default_of_its_kind_and_one_that_is_given_a_limit_keeps_it(first_run: bool, given: int | None, limit: int) -> None:
    """T-480. ``max_items`` is ``None`` when the command line gives no limit (``--max-items`` absent): the run then takes the default of its kind, 10000 products on a first run and 500 otherwise, and a limit given is the limit. The parameter says what it is, ``int | None``; what the run reads, ``max_items`` of the ETL, is always an ``int``."""
    parameter = inspect.signature(module.GumroadScraperETL.__init__).parameters["max_items"]

    assert parameter.annotation == int | None and parameter.default is None
    assert module.GumroadScraperETL(first_run=first_run, max_items=given).max_items == limit


# The file of the run before (T-493): three ways it cannot be read whole. The first two are a file a run left cut where it died,
# and JSON that is no list of products: nothing of either is taken. The third is one record the model refuses among the rest; until
# 2026-12-08 it was left out with a warning, and went out of the file in the writing that followed.
CUT = b'[{"product_id": "kept", "name": "Kept from the run bef'  # cut where a run died while writing: not JSON
NOT_A_LIST = b'{"products": []}'  # JSON, and no list of products: not the file of this ETL
WITHOUT_A_NAME = json.dumps([{key: value for key, value in KEPT.items() if key != "name"}]).encode()  # one record, with no name
ENDS_HERE = "the run ends here and leaves the file as it is"
NOT_READ_WHOLE = [
    pytest.param(CUT, f"The file of the run before could not be read whole (JSONDecodeError: {what_the_decoder_says(CUT.decode())}): {ENDS_HERE}", id="a-file-that-was-cut"),
    pytest.param(NOT_A_LIST, f"The file of the run before could not be read whole (ValueError: the file holds no list of products): {ENDS_HERE}", id="a-file-that-holds-no-list"),
    pytest.param(WITHOUT_A_NAME, f"Record 1 of the file of the run before is not a product the model takes (name: missing): {ENDS_HERE}", id="a-record-the-model-refuses"),
]
A_SEARCH_READ_TO_ITS_END = {0: a_page_of(0, 2, total=4), 2: a_page_of(2, 2, total=4)}  # two offsets, and the end: the search is fine, the file is not


@pytest.mark.parametrize(("held", "reason"), NOT_READ_WHOLE)
def test_a_file_of_the_run_before_that_cannot_be_read_whole_ends_its_reading_with_an_error(caplog: pytest.LogCaptureFixture, held: bytes, reason: str) -> None:
    """T-493. The file of the run before is there and cannot be read whole: one line at ERROR says which file and how, and ``ETLError`` comes out of the reading of the file. Nothing is written over it."""
    etl = a_scraper_with_a_previous_file()
    the_file().write_bytes(held)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        with pytest.raises(ETLError) as caught:
            etl._load_existing_data()

    assert error_text(caught.value) == f"ETLError: {reason}" and caught.value.context == {"etl_name": "gumroad_scraper", "phase": "load"}
    assert loud(etl, caplog) == [("ERROR", reason)]
    assert the_file().read_bytes() == held  # nothing was written over it


@pytest.mark.parametrize(("held", "reason"), NOT_READ_WHOLE)
def test_through_the_base_class_a_run_whose_file_of_the_run_before_cannot_be_read_ends_with_error_and_writes_nothing(monkeypatch, caplog: pytest.LogCaptureFixture, held: bytes, reason: str) -> None:
    """T-493. The search is read to its end, and then the load reads the file of the run before, which cannot be read whole. The base class asks the load again three times, and each ask fails the same way. The run ends with ``ETLError``: the file stays byte for byte, no CSV is written, and the search was read once."""
    browser = a_browser_over(monkeypatch, A_SEARCH_READ_TO_ITS_END)
    etl = a_scraper_with_a_previous_file()
    the_file().write_bytes(held)
    attempts = etl.max_retries + 1
    ended = None

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        try:
            etl.run()
        except ETLError as error:  # the way the run ends when its load fails
            ended = error

    assert the_file().read_bytes() == held  # the file of the run before, byte for byte: not what the run read alone
    assert not the_file().with_suffix(".csv").exists()
    assert ended is not None and error_text(ended) == f"ETLError: ETL process 'gumroad_scraper' failed: ETLError: {reason}"
    assert browser.asked == [0, 2]  # the search was read once: the base class asks the load again, not the search
    assert etl.metrics.is_successful is False and etl.metrics.records_loaded == 0
    asking_again = [line for attempt in range(1, attempts) for line in (("ERROR", reason), ("WARNING", f"load failed (attempt {attempt}/{attempts}): ETLError: {reason}. Retrying in {etl.retry_delay * 2 ** (attempt - 1)}s..."))]
    assert loud(etl, caplog) == [*asking_again, ("ERROR", reason), ("ERROR", f"load failed after {attempts} attempts: ETLError: {reason}")]
    says_no_address(caplog)


def test_with_no_file_of_a_run_before_the_run_writes_what_it_read(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-493. The file of the run before is missing, as before the first run that loads: that is no error, and the file holds what the run read."""
    browser = a_browser_over(monkeypatch, A_SEARCH_READ_TO_ITS_END)
    etl = module.GumroadScraperETL()
    etl.base_url = "https://example.invalid/products/search"  # a made-up address: no site is asked
    assert not the_file().exists()

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        etl.run()

    assert etl.metrics.is_successful and browser.asked == [0, 2]
    assert [product["product_id"] for product in json.loads(the_file().read_text(encoding="utf-8"))] == ["0-1", "0-2", "2-1", "2-2"]  # what it read, and nothing else
    assert loud(etl, caplog) == []
