"""The Pluralsight courses ETL: the stamp it writes names its zone, and its merge and its order read a stamp as an instant (T-409).

Nothing here opens a browser: no page is asked for. ``extract`` answers the raw courses that the extractor builds from an
element, and the run goes on from there: the model, the merge with the file of the run before, the file, the order.

A course of the previous file that the run did not read again is written as it came, zone or not: this file keeps the stamps
without a zone of those courses until they are read again.

A file of the run before that cannot be read whole ends the run with ``ETLError`` before anything is written (T-496). The
reading itself is proven once for every ETL that keeps such a file, in ``Tests/etl/test_unreadable_previous_file.py``; here
the run is read whole, through the base class.

What the reading keeps and what it says per page (T-477): a browser made for these tests answers page by page, and the reading
is the coroutine the ETL runs. A page that loads leaves nothing in the folder of the run, and what is said per page and per
course is said at DEBUG; only a page that could not be read keeps its HTML, with one line at WARNING.

What a page is waited for (T-492): its course links, attached, with one budget and no pause before it. The cause was read on the
catalog on 2026-12-08: the old wait asked for the first match, in the order of the document, of a list of four selectors to be
visible, and that one was a ``div`` inside a menu of the header that the page keeps hidden. A test pins what the reading asks of the
page.
"""

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.config.settings import get_settings
from src.etl.goldigging import goldigging_pluralsight_courses as module
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.course import PluralsightCourseModel
from Tests.conftest import run_coroutine
from Tests.etl.clocks import madrid_clock, utc_clock

FILE = Path("data") / "pluralsight_courses" / "output" / "pluralsight_courses.json"  # where the run writes, under the root of the settings
COURSES = "https://example.invalid/courses/"  # a made-up address: no site is asked
FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # what utc_now() answers: 18:05 in Madrid in December

# One instant, 06:00:00, as three runs could have written it.
ZONED = "2026-12-06T06:00:00.000000+00:00"
ZULU = "2026-12-06T06:00:00Z"
PLAIN = "2026-12-06T06:00:00.000000"  # as this ETL wrote a stamp before the zone


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def _raw(slug, title):
    """A raw course as the extractor builds it from an element of a page."""
    etl = module.PluralsightETL(max_pages=1)
    return etl._extract_course_from_element({"href": f"/courses/{slug}", "text": f"{title} by Someone Libraries: Python", "type": "playwright_element"})


def _etl_writing_under(tmp_path):
    """An ETL whose file is under ``tmp_path``."""
    etl = module.PluralsightETL(max_pages=1)
    etl.output_dir = tmp_path / "pluralsight_courses" / "output"
    etl.output_dir.mkdir(parents=True)
    return etl


def _file(etl):
    return json.loads((etl.output_dir / "pluralsight_courses.json").read_text(encoding="utf-8"))


def _stored(etl, courses):
    """The file of the run before."""
    (etl.output_dir / "pluralsight_courses.json").write_text(json.dumps(courses), encoding="utf-8")


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
def test_the_run_writes_the_stamp_of_the_course_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    monkeypatch.setattr(module, "datetime", clock(FROZEN))
    monkeypatch.setattr(module, "utc_now", lambda: FROZEN.replace(tzinfo=None))
    etl = module.PluralsightETL(max_pages=1)
    etl.max_retries = 0
    etl.extract = lambda: [_raw("python-essentials", "Python Essentials")]

    etl.run()

    saved = json.loads((Path(get_settings().project_root) / FILE).read_text(encoding="utf-8"))
    assert [course["title"] for course in saved] == ["Python Essentials"]
    assert saved[0]["scraped_at"] == "2026-12-06T17:05:00+00:00"  # the same text under both clocks
    assert datetime.fromisoformat(saved[0]["scraped_at"]) == FROZEN
    assert saved[0]["created_at"].endswith("+00:00")  # the model's own stamp: it takes the real clock, and it names its zone


CUT = b'[{"title": "Kept from the run bef'  # cut where a run died while writing: not JSON


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as refused:
        json.loads(text)
    return str(refused.value)


def test_through_the_base_class_a_run_whose_file_of_the_run_before_cannot_be_read_ends_with_error_and_writes_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """T-496. The run reads one course, and then its load reads the file of the run before, which was cut where a run died. Until 2026-12-09 a line of warning said so and the run saved its one course over the file: every course only the file held was lost, and the run ended well. The load fails, and the run ends with ``ETLError``: the file stays byte for byte, no CSV is written, and the page was read once."""
    etl = module.PluralsightETL(max_pages=1)
    etl.max_retries = 0  # one ask of the load: the base class asks again what failed, and what it says then is read in the file of Gumroad
    reads: list[int] = []
    etl.extract = lambda: reads.append(1) or [_raw("python-essentials", "Python Essentials")]
    the_file = etl.output_dir / "pluralsight_courses.json"  # the base class made the folder when the ETL was built
    the_file.write_bytes(CUT)
    reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(CUT.decode())}): the run ends here and leaves the file as it is"

    caplog.set_level(logging.WARNING, logger=etl.logger.name)
    with pytest.raises(ETLError) as caught:
        etl.run()

    assert error_text(caught.value) == f"ETLError: ETL process 'pluralsight_courses' failed: ETLError: {reason}"
    assert the_file.read_bytes() == CUT  # the file of the run before, byte for byte: not what the run read alone
    assert not (etl.output_dir / "pluralsight_courses.csv").exists()
    assert reads == [1]  # the page was read once: the base class asks the load again, not the reading
    assert etl.metrics.is_successful is False and etl.metrics.records_loaded == 0
    assert _loud(etl, caplog) == [("ERROR", reason), ("ERROR", f"load failed after 1 attempt: ETLError: {reason}")]


@pytest.mark.parametrize("kept", [ZONED, ZULU, PLAIN], ids=["with +00:00", "with Z", "without a zone"])
def test_one_instant_read_from_a_stamp_of_each_kind_decides_alike(tmp_path, kept) -> None:
    """A course read again replaces the record of its URL only when its stamp is a later instant, whatever way the file said the instant.

    The merge compared the stamps as text: ``06:00:00Z`` is more than ``06:00:00.500000+00:00`` as text, and half a second
    less as an instant.
    """
    etl = _etl_writing_under(tmp_path)
    _stored(etl, [{"title": "In the file", "url": f"{COURSES}a", "scraped_at": kept}])

    etl.load([PluralsightCourseModel(title="Read again, the same instant", url=f"{COURSES}a", scraped_at=datetime(2026, 12, 6, 6, 0))])

    assert _file(etl)[0]["title"] == "In the file"  # one instant: the record of the file stays

    etl.load([PluralsightCourseModel(title="Read again, half a second later", url=f"{COURSES}a", scraped_at=datetime(2026, 12, 6, 6, 0, 0, 500000))])

    assert _file(etl)[0]["title"] == "Read again, half a second later"


def test_the_order_of_the_file_is_the_order_of_the_instants_whatever_way_each_stamp_is_written(tmp_path) -> None:
    """Newest first, by the instant: a stamp with ``+00:00``, one with ``Z``, one without a zone and one that ``str`` wrote with a space."""
    etl = _etl_writing_under(tmp_path)
    _stored(
        etl,
        [
            {"title": "Zulu, ten past six", "url": f"{COURSES}zulu", "scraped_at": "2026-12-06T18:10:00Z"},
            {"title": "Plain, five past six", "url": f"{COURSES}plain", "scraped_at": "2026-12-06T18:05:00.000000"},
            {"title": "Zoned, a quarter of a second past ten", "url": f"{COURSES}zoned", "scraped_at": "2026-12-06T18:10:00.250000+00:00"},
            {"title": "As str wrote it, one past six", "url": f"{COURSES}str", "scraped_at": "2026-12-06 18:01:00.123456"},
        ],
    )

    etl.load([PluralsightCourseModel(title="New, twenty past six", url=f"{COURSES}new", scraped_at=datetime(2026, 12, 6, 18, 20))])

    saved = _file(etl)
    assert [course["title"] for course in saved] == ["New, twenty past six", "Zoned, a quarter of a second past ten", "Zulu, ten past six", "Plain, five past six", "As str wrote it, one past six"]
    # the new course is written by the model, with the zone; the four others are written as the file had them
    assert [course["scraped_at"] for course in saved] == ["2026-12-06T18:20:00+00:00", "2026-12-06T18:10:00.250000+00:00", "2026-12-06T18:10:00Z", "2026-12-06T18:05:00.000000", "2026-12-06 18:01:00.123456"]


def test_a_course_without_a_stamp_is_the_oldest_and_takes_the_stamp_of_the_run_that_reads_it_again(tmp_path) -> None:
    """No ``scraped_at`` is no instant: in a file ordered newest first the course is last, and any stamp of a run that reads it again is later."""
    etl = _etl_writing_under(tmp_path)
    _stored(etl, [{"title": "Without a stamp", "url": f"{COURSES}undated"}, {"title": "Plain, five past six", "url": f"{COURSES}plain", "scraped_at": "2026-12-06T18:05:00.000000"}])

    etl.load([PluralsightCourseModel(title="Read again, six sharp", url=f"{COURSES}undated", scraped_at=datetime(2026, 12, 6, 18, 0))])

    saved = _file(etl)
    assert [course["title"] for course in saved] == ["Plain, five past six", "Read again, six sharp"]
    assert [course["scraped_at"] for course in saved] == ["2026-12-06T18:05:00.000000", "2026-12-06T18:00:00+00:00"]


# --- What the reading keeps, and what it says per page (T-477) ---#

KEPT_PAGE = "data/pluralsight_courses/output/debug_page_failed_playwright.html"  # as the line of a page that could not be read names the file
KEPT_NAME = "debug_page_failed_playwright.html"
COURSE_LINKS = 'a[href*="/courses/"]'  # what the reading waits for and takes its elements from (T-492): the one the double answers
TIMED_OUT = PlaywrightError("Page.goto: Timeout 60000ms exceeded.")  # a page that does not load
THE_WAIT_RAN_OUT = PlaywrightTimeoutError("Page.wait_for_selector: Timeout 15000ms exceeded.")  # the course links did not show in time
RAN_OUT = "The course links of page 1 did not show in 15 s: the page is read as it is"  # what the reading says then
THE_BROWSER_IS_GONE = PlaywrightError("Page.wait_for_selector: Target page, context or browser has been closed")  # a private subclass of Error, which the import of the package does not give
GONE = PlaywrightError("Page.content: Target page, context or browser has been closed")  # the browser holds nothing
A_PAGE = "<html><body>A page made for this file</body></html>"


class _Element:
    """An element the browser gave, as the reading reads it: by its link and its text."""

    def __init__(self, slug: str, title: str) -> None:
        self.href, self.text = f"/courses/{slug}", f"{title} by Someone Libraries: Python"

    async def get_attribute(self, name: str) -> str | None:
        return self.href if name == "href" else None

    async def text_content(self) -> str:
        return self.text


class _Answer:
    """What one page of the catalog answers: its elements, and what raises where. ``held`` is what the browser holds of it."""

    def __init__(self, elements: list[_Element] | None = None, navigation: Exception | None = None, wait: Exception | None = None, content_error: Exception | None = None, held: str = A_PAGE) -> None:
        self.elements, self.navigation, self.wait, self.content_error, self.held = elements, navigation, wait, content_error, held


class _Page:
    """The page of the browser as the reading drives it: one object for the whole run, which answers each navigation as ``pages`` says, by the number in the address."""

    def __init__(self, pages: dict[int, _Answer]) -> None:
        self.pages, self.current, self.visited = pages, _Answer(), []
        self.waits: list[tuple[str, str, int | None]] = []  # what each wait asked for: its selector, its state and its budget
        self.pauses: list[int] = []  # the pauses the reading made, in milliseconds
        self.asked_for: list[str] = []  # the selectors the reading asked the page for, in order

    async def goto(self, url: str, timeout: int | None = None) -> None:
        found = re.search(r"page=(\d+)", url)
        self.visited.append(int(found.group(1)) if found else 1)
        self.current = self.pages.get(self.visited[-1], _Answer())
        if self.current.navigation is not None:
            raise self.current.navigation

    async def wait_for_timeout(self, ms: int) -> None:
        self.pauses.append(ms)

    async def wait_for_selector(self, selector: str, timeout: int | None = None, state: str = "visible") -> None:
        self.waits.append((selector, state, timeout))
        if self.current.wait is not None:
            raise self.current.wait

    async def content(self) -> str:
        if self.current.content_error is not None:
            raise self.current.content_error
        return self.current.held

    async def query_selector_all(self, selector: str) -> list[_Element]:
        self.asked_for.append(selector)
        return list(self.current.elements or []) if selector == COURSE_LINKS else []


class _Browser:
    """``async_playwright()`` as the reading uses it: one browser, one context, one page."""

    def __init__(self, page: _Page) -> None:
        self.page = page
        self.chromium = self

    async def __aenter__(self) -> "_Browser":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: object) -> "_Browser":
        return self

    async def new_context(self, **options: object) -> "_Browser":
        return self

    async def new_page(self) -> _Page:
        return self.page

    async def close(self) -> None:
        return None


def _reading(monkeypatch: pytest.MonkeyPatch, *answers: _Answer) -> tuple[module.PluralsightETL, _Page]:
    """An ETL of as many pages as ``answers``, read in a browser that answers as they say and with no wait between two pages."""
    page = _Page(dict(enumerate(answers, 1)))
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _Browser(page))
    monkeypatch.setattr(module.random, "uniform", lambda low, high: 0)
    return module.PluralsightETL(max_pages=len(answers)), page


def _read(etl: module.PluralsightETL) -> list[dict]:
    """The reading, in a loop of its own through the helper of the tests."""
    return run_coroutine(etl._extract_async())


def _titles(courses: list[dict]) -> list[str]:
    return [course["title"] for course in courses]


def _files(etl: module.PluralsightETL) -> list[str]:
    """What the folder of the run holds, by name."""
    return sorted(path.name for path in etl.output_dir.iterdir())


def _said(etl: module.PluralsightETL, caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """What the ETL said at ``level``, one line per record, among those written under its logger (its name is read off the instance, T-491)."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == level]


def _loud(etl: module.PluralsightETL, caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What the ETL said at WARNING or above, among those written under its logger: the level and the line."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING]


def test_a_run_where_every_page_loads_leaves_no_file_and_says_nothing_of_a_page_at_info(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Until T-477 every run saved ``debug_page_1_playwright.html`` with a line at INFO, and wrote one line at INFO per page and per course. A page that loads leaves
    nothing in the folder of the run; what is said per page and per course is said at DEBUG, with the same words; the address of each page (T-446) and the line
    that closes the run stay at INFO."""
    etl, page = _reading(monkeypatch, _Answer([_Element("alpha", "Alpha")]), _Answer([_Element("beta", "Beta"), _Element("gamma", "Gamma")]))
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    courses = _read(etl)

    assert _titles(courses) == ["Alpha", "Beta", "Gamma"] and page.visited == [1, 2]
    assert _files(etl) == []  # no debug page of a run where every page loads
    assert _said(etl, caplog, logging.INFO) == [f"Navigating to: {etl.browse_url}?sort=new&page={number}" for number in (1, 2)] + ["Extracted 3 courses total"]
    said_at_debug = _said(etl, caplog, logging.DEBUG)
    for line in ("Extracting from page 1", "Extracting from page 2", "Found 1 elements with selector:", "Found 2 elements with selector:", "Found 1 course elements on page 1", "Found 2 course elements on page 2", "Successfully extracted course: Alpha", "Successfully extracted course: Beta", "Successfully extracted course: Gamma"):
        assert any(message.startswith(line) for message in said_at_debug)  # said per page and per course, at DEBUG
    assert not [message for message in said_at_debug if message.startswith("Saved debug HTML")]  # the line that said where the page was saved is gone


def test_a_page_read_by_the_parser_says_its_line_at_debug(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """No selector gave an element and the parser found the course links in the HTML: the line that says how many is said at DEBUG, with its words."""
    etl, page = _reading(monkeypatch, _Answer(held='<html><body><a href="/courses/delta">Delta</a></body></html>'))
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Delta"]

    assert [message for message in _said(etl, caplog, logging.DEBUG) if message.startswith("Found ")] == ["Found 1 course links via BeautifulSoup", "Found 1 course elements on page 1"]
    assert "Found 1 course links via BeautifulSoup" not in _said(etl, caplog, logging.INFO)


def test_a_page_that_cannot_be_read_keeps_its_html_and_one_line_names_the_file_by_its_path(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-477: the page that fails keeps its HTML as evidence, under the one name that the next page that fails overwrites, and one line at WARNING names the file by
    its path from the root of the project, never an address. The page gives no course and the next one is read, as before."""
    etl, page = _reading(monkeypatch, _Answer([_Element("alpha", "Alpha")]), _Answer(navigation=TIMED_OUT), _Answer([_Element("gamma", "Gamma")]))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    courses = _read(etl)

    assert _titles(courses) == ["Alpha", "Gamma"] and page.visited == [1, 2, 3]
    assert _files(etl) == [KEPT_NAME]  # the page that loaded left nothing
    assert (etl.output_dir / KEPT_NAME).read_text(encoding="utf-8") == A_PAGE  # what the browser held
    assert _loud(etl, caplog) == [
        ("ERROR", f"Error extracting page 2: Error: {TIMED_OUT}"),
        ("WARNING", f"Page 2 could not be read: its HTML is kept as evidence in {KEPT_PAGE}"),
    ]


def test_the_next_page_that_fails_overwrites_the_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-477: the name is fixed, so a dump never piles up: the page that fails after another one overwrote what that one left."""
    etl, page = _reading(monkeypatch, _Answer(navigation=TIMED_OUT))
    _read(etl)
    later = "<html><body>Another page made for this file</body></html>"
    etl, page = _reading(monkeypatch, _Answer(navigation=TIMED_OUT, held=later))

    _read(etl)  # a second reading: the dump of the first is there, and it is replaced

    assert _files(etl) == [KEPT_NAME]
    assert (etl.output_dir / KEPT_NAME).read_text(encoding="utf-8") == later


def test_a_page_is_waited_for_by_its_course_links_attached_with_one_budget_and_no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-492. The reading asks the page for its course links, attached, with one budget of fifteen seconds, and for nothing before it.

    Until 2026-12-08 it paused five seconds after the navigation and then asked for the first match, in the order of the document, of a list of
    four selectors to be visible. On the catalog of that day the first match was a ``div`` inside a menu of the header that the page keeps
    hidden (an ancestor with ``display: none``): the wait ran out on every page, fifteen seconds in all, with a line that said no selector had
    been found, while the ten course links were there and visible. The reading went on and took them through the second selector of its list, the
    links, the only one the catalog matched: that is the selector it waits for now and the first of its list, and the one the double answers.
    """
    etl, page = _reading(monkeypatch, _Answer([_Element("alpha", "Alpha")]), _Answer([_Element("beta", "Beta")]))

    assert _titles(_read(etl)) == ["Alpha", "Beta"]

    assert page.waits == [(COURSE_LINKS, "attached", 15000)] * 2  # one ask per page: the links, attached, the whole budget
    assert page.pauses == []  # no pause of courtesy before the wait
    assert page.asked_for[0] == COURSE_LINKS  # the reading takes its elements from the selector it waited for


def test_a_page_that_showed_no_course_in_time_and_has_none_keeps_its_html(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The wait for the course links ran out, and the page gave no course either: the page could not be read, and its HTML is the evidence of what
    the site answered, as in Viajeros Piratas since T-449. The line of the wait says what happened (T-492): not that no selector was found."""
    etl, page = _reading(monkeypatch, _Answer(wait=THE_WAIT_RAN_OUT))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _read(etl) == []

    assert _files(etl) == [KEPT_NAME]
    assert _loud(etl, caplog) == [
        ("WARNING", RAN_OUT),
        ("WARNING", f"Page 1 could not be read: its HTML is kept as evidence in {KEPT_PAGE}"),
    ]


def test_a_page_whose_wait_ran_out_and_then_gave_its_courses_keeps_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The wait ran out and the reading went on, as it does, and found the courses: the page was read, and nothing is kept of it (T-449)."""
    etl, page = _reading(monkeypatch, _Answer([_Element("alpha", "Alpha")], wait=THE_WAIT_RAN_OUT))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Alpha"]

    assert _files(etl) == [] and _loud(etl, caplog) == [("WARNING", RAN_OUT)]


def test_a_page_that_loads_and_brings_no_course_keeps_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The page loaded and shows none of its selectors nor any course link: an empty answer. Nothing is kept and nothing is said at WARNING or above."""
    etl, page = _reading(monkeypatch, _Answer())
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _read(etl) == []

    assert _files(etl) == [] and _loud(etl, caplog) == []


def test_when_the_html_cannot_be_read_one_line_says_so_and_no_file_is_written(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The evidence never decides how the run ends: the browser holds nothing, one line at WARNING says so by the class of the error, and no file is written.
    The page gives no course, as before."""
    etl, page = _reading(monkeypatch, _Answer(content_error=GONE))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _read(etl) == []

    assert _files(etl) == []
    assert _loud(etl, caplog) == [
        ("ERROR", f"Error extracting page 1: Error: {GONE}"),
        ("WARNING", f"The HTML of page 1 could not be kept as evidence: Error: {GONE}"),
    ]


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (THE_WAIT_RAN_OUT, RAN_OUT),  # the wait ran out
        (THE_BROWSER_IS_GONE, f"The wait for the course links of page 1 ended with Error: {THE_BROWSER_IS_GONE}: the page is read as it is"),  # the page or the browser is gone: its class, then its message, which names no address
    ],
    ids=["TimeoutError", "Error"],
)
def test_the_wait_for_the_course_links_catches_the_errors_of_the_browser_and_goes_on(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, raised: Exception, said: str) -> None:
    """The wait for the course links catches what the browser raises: the two classes its package gives, ``TimeoutError`` and ``Error``, under which its private
    ``TargetClosedError`` sits. It does what it did inside: one line at WARNING, which says what ended the wait (T-492), and the reading goes on."""
    etl, page = _reading(monkeypatch, _Answer([_Element("alpha", "Alpha")], wait=raised))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Alpha"]

    assert _loud(etl, caplog) == [("WARNING", said)]


def test_an_error_of_another_class_out_of_the_wait_is_not_hidden_by_it(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Until T-477 a bare ``except`` took anything out of the wait, a task cancelled or an interrupt included, and the reading went on as if no selector had shown.
    An error of another class comes out of the wait now, and the handler of the page says it by its class, as every error of a page."""
    etl, page = _reading(monkeypatch, _Answer(wait=RuntimeError("not the error of a browser")))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _read(etl) == []

    assert _loud(etl, caplog) == [
        ("ERROR", "Error extracting page 1: RuntimeError: not the error of a browser"),
        ("WARNING", f"Page 1 could not be read: its HTML is kept as evidence in {KEPT_PAGE}"),
    ]
    assert _files(etl) == [KEPT_NAME]  # the page could not be read: its HTML is kept
