"""Class Central's Coursera catalog, oldest first (goldigging_deeplearningai_courses): a run that reads no course fails (the T-362 rule).

Until now a page error, a browser that could not launch or a catalog that held no course ended the run with a warning
("No courses to save") and exit code 0, so the cycle printed SUCCESS while nothing was read. A crawl that read some
pages and then failed keeps what it read, as it always did. No test launches a browser: ``async_playwright()``
answers fakes, and the scraper's files go to tmp_path.

What a run keeps under data/classcentral/debug/ (T-477): only a page that could not be read, its HTML and its screenshot when the browser
gave one, under fixed names that the next page that fails overwrites. A page that loads, with courses or without, leaves nothing there,
and the folder is created only when such a dump is written.

The freshness watcher dates the catalog by ``scraped_at``, read as UTC (T-390): the stamp of a course is the instant of
the run in UTC, whatever the clock of the machine. The test of that hands the module a ``datetime`` whose clock is
Madrid's (``Tests.etl.clocks``), because the zone of the machine that runs the tests is not decided here.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from src.etl.goldigging import goldigging_deeplearningai_courses as etl
from src.etl.goldigging.goldigging_deeplearningai_courses import ClassCentralScraper
from Tests.etl.clocks import madrid_clock

HOME = "https://www.classcentral.com/"
OUTPUT = "data/classcentral"  # BASE_OUTPUT_DIR of the module
TIMEOUT = PlaywrightError("Page.goto: Timeout 60000ms exceeded.")
LAUNCH_ERROR = PlaywrightError("Executable doesn't exist at /nowhere/chrome.exe")
CLOSED = PlaywrightError("Page.content: Target page, context or browser has been closed")  # what the browser raises once its page is gone
SCREENSHOT_CLOSED = PlaywrightError("Page.screenshot: Target page, context or browser has been closed")  # the same, when the page is gone by the time of the screenshot
# Pages the site may serve in order that list no course; the third still links to the next page.
EMPTY_GRID = "<html><body><div class='catalog-grid__results'></div></body></html>"
MAINTENANCE = "<html><body><h1>We will be back soon</h1></body></html>"
EMPTY_GRID_WITH_NEXT = "<html><head><link rel='next' href='?sort=created-up&page=2'></head><body><div class='catalog-grid__results'></div></body></html>"

# What a good run left: a failed run must leave the three files as they are, and add nothing next to them.
PREVIOUS_CATALOG = b'[{"title": "Yesterday Course", "url": "https://www.classcentral.com/course/yesterday/", "scraped_at": "2026-12-04T06:00:00.000000"}]'
PREVIOUS_CSV = b"title,url\nYesterday Course,https://www.classcentral.com/course/yesterday/\n"
PREVIOUS_LAST_RUN = b'{"timestamp": "2026-12-04T06:00:00.000000", "courses_count": 1}'


def _course(slug: str, title: str) -> str:
    """One listing as the catalog page carries it: the title links to the course, then its institution and its facts."""
    return (
        '<li class="course-list-course">'
        f'<a href="/course/{slug}/"><h2 class="text-1">{title}</h2></a>'
        '<a href="/institution/example-university/">Example University</a>'
        '<p class="text-2"><a>A description of the course</a></p>'
        "<ul>"
        '<li><i class="icon-provider-charcoal"></i>Coursera</li>'
        '<li><i class="icon-clock-charcoal"></i>25 hours</li>'
        '<li><i class="icon-calendar-charcoal"></i>Jan 5th</li>'
        '<li><i class="icon-tag-charcoal"></i>Free</li>'
        "</ul>"
        "<span data-track-props='{\"course_subject\": \"Computer Science\", \"course_language\": \"English\", \"course_certificate\": true}'></span>"
        "</li>"
    )


def _catalog(*courses: str, next_page: bool = False) -> str:
    """A catalog page; with ``next_page`` it links to the next one, as every page but the last does."""
    head = "<head><link rel='next' href='?sort=created-up&page=2'></head>" if next_page else ""
    return f"<html>{head}<body><ul class='catalog'>{''.join(courses)}</ul></body></html>"


def _expected(slug: str, title: str) -> dict:
    """The record the scraper builds from one listing, its time stamp aside."""
    return {
        "title": title,
        "url": f"https://www.classcentral.com/course/{slug}/",
        "institution": "Example University",
        "description": "A description of the course",
        "provider": "Coursera",
        "duration": "25 hours",
        "start_date": "Jan 5th",
        "cost": "Free",
        "is_free": True,
        "subject": "Computer Science",
        "language": "English",
        "certificate_offered": True,
    }


# --- Fakes of the browser the scraper drives ---


class _FakeSite:
    """What the site answers page by page: its content, or an error, which the navigation raises.

    The pages are told by the number in the address; 0 is the home page the scraper visits first. With ``content_error`` the browser
    holds nothing: reading its page raises. A screenshot is asked for by its path, and the site writes a file there, as a browser does.
    """

    def __init__(self, pages: dict[int, str | Exception], content_error: Exception | None = None) -> None:
        self.pages, self.urls, self._content = pages, [], ""
        self.content_error, self.screenshots = content_error, []

    @property
    def visited(self) -> list[int]:
        """The pages asked so far, by number (0: the home page)."""
        numbers = []
        for url in self.urls:
            found = re.search(r"page=(\d+)", url)
            numbers.append(int(found.group(1)) if found else 0)
        return numbers

    @property
    def held(self) -> str:
        """What the browser holds: the content of the last page that loaded."""
        return self._content

    async def goto(self, url, timeout=None):
        self.urls.append(url)
        answer = self.pages.get(self.visited[-1], MAINTENANCE)
        if isinstance(answer, Exception):
            raise answer
        self._content = answer

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        if self.content_error is not None:
            raise self.content_error
        return self._content

    async def screenshot(self, path=None):
        self.screenshots.append(path)
        Path(path).write_bytes(b"a screenshot, as far as these tests go")


class _FakeContext:
    def __init__(self, page: _FakeSite) -> None:
        self.page = page

    async def add_init_script(self, script) -> None:
        pass

    async def new_page(self) -> _FakeSite:
        return self.page


class _FakeBrowser:
    def __init__(self, page: _FakeSite) -> None:
        self.page, self.closed = page, False

    async def new_context(self, **options) -> _FakeContext:
        return _FakeContext(self.page)

    async def close(self) -> None:
        self.closed = True


class _FakeChromium:
    """``p.chromium``: it launches the browser unless ``launch_error`` is set."""

    def __init__(self, page: _FakeSite, launch_error: Exception | None = None) -> None:
        self.page, self.launch_error = page, launch_error

    async def launch(self, **options) -> _FakeBrowser:
        if self.launch_error is not None:
            raise self.launch_error
        return _FakeBrowser(self.page)


class _FakeManager:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium


class _FakePlaywright:
    """``async_playwright()`` as the scraper uses it."""

    def __init__(self, manager: _FakeManager) -> None:
        self.manager = manager

    async def __aenter__(self) -> _FakeManager:
        return self.manager

    async def __aexit__(self, *exc) -> None:
        return None


# --- Fixtures and helpers ---


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``: the scraper's paths and folders land there, never under data/.

    ``ensure_directories`` makes the folders it is asked for under the root the scraper is given, as the real one does under the root of the
    project: until T-477 the tests leaned on the debug folder, which the scraper created beside the catalog on every run, for the folder of
    the catalog to exist.
    """
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda directories: [Path(etl.get_project_root()).joinpath(directory).mkdir(parents=True, exist_ok=True) for directory in directories])
    return tmp_path


def _site(monkeypatch: pytest.MonkeyPatch, pages: dict[int, str | Exception], launch_error: Exception | None = None, content_error: Exception | None = None) -> _FakeSite:
    """Make ``async_playwright()`` answer a browser that serves ``pages`` (any other: a maintenance page)."""
    site = _FakeSite(pages, content_error)
    manager = _FakeManager(_FakeChromium(site, launch_error))
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _FakePlaywright(manager))
    return site


def _saved(root: Path) -> dict[str, bytes]:
    """The files directly under the output folder (its debug folder aside), by name and byte for byte."""
    return {path.name: path.read_bytes() for path in (root / OUTPUT).iterdir() if path.is_file()}


def _previous_run(root: Path) -> dict[str, bytes]:
    """The three files a good run left; the same dictionary is what a failed run must leave."""
    (root / OUTPUT).mkdir(parents=True)
    (root / OUTPUT / "coursera_courses.json").write_bytes(PREVIOUS_CATALOG)
    (root / OUTPUT / "coursera_courses.csv").write_bytes(PREVIOUS_CSV)
    (root / OUTPUT / "last_run_info.json").write_bytes(PREVIOUS_LAST_RUN)
    return _saved(root)


def _titles(root: Path) -> list[str]:
    """The titles in the catalog, in its order."""
    return [course["title"] for course in json.loads((root / OUTPUT / "coursera_courses.json").read_text(encoding="utf-8"))]


def _lines(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == "src.etl.goldigging.goldigging_deeplearningai_courses" and record.levelno == level]


def _loud_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What the ETL said at WARNING or above: the level and the line."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING]


# --- What a run keeps under debug/ (T-477) ---

DEBUG = Path(OUTPUT) / "debug"  # the folder of the dumps, under the root of the test
KEPT_HTML = "data/classcentral/debug/page_failed.html"  # as the line of a page that could not be read names the file
KEPT_SCREENSHOT = "data/classcentral/debug/page_failed.png"


def _debug_files(root: Path) -> list[str]:
    """The files under the debug folder of the output, by name; none when the folder was never created."""
    folder = root / DEBUG
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def test_a_run_where_every_page_loads_saves_nothing_under_debug(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-477: every run saved the HTML and a screenshot of its first page under data/classcentral/debug/ and said so at INFO, and nothing read them.
    A page that loads leaves nothing there: the folder itself is not created."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), next_page=True), 2: _catalog(_course("beta", "Beta Course"))})
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    run_coroutine(etl.main_async(max_pages=2))

    assert site.visited == [0, 1, 2]
    assert _debug_files(root) == [] and not (root / DEBUG).exists()
    assert site.screenshots == []  # no screenshot of a page that loads
    assert not [message for message in _lines(caplog, logging.INFO) if message.startswith("Saved debug info")]  # and the line that said so is gone
    assert set(_saved(root)) == {"coursera_courses.json", "coursera_courses.csv", "last_run_info.json"}


def test_a_page_that_loads_and_brings_no_course_is_an_empty_answer(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-477: a page without courses was an ERROR, and its HTML and a screenshot were kept under debug/. The page loaded: it is an empty answer.
    Nothing is kept and nothing is said of it at WARNING or above; the run ends as before with what it read before the page."""
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), next_page=True), 2: MAINTENANCE})

    run_coroutine(etl.main_async(max_pages=3))  # ends normally: exit 0

    assert site.visited == [0, 1, 2]
    assert _debug_files(root) == [] and site.screenshots == []
    assert _loud_lines(caplog) == [("WARNING", "Found only 1 courses, which is suspiciously low. Check scraping.")]  # what the save says of a short read, as before
    assert [message for message in _lines(caplog, logging.INFO) if "courses found" in message or "stopping" in message] == ["No courses found on page 2", "No next page link found, stopping"]
    assert _titles(root) == ["Alpha Course"]


def test_a_page_that_cannot_be_read_keeps_its_dump_and_one_line_names_it_by_its_path(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-477: the page that fails keeps its dump, the HTML the browser holds and its screenshot when the browser gave one, under fixed names.
    One line at WARNING names the page by its number and the files by their path from the root of the project, never an address. The crawl ends at
    that page and the run keeps what it read before, as before."""
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), _course("zeta", "Zeta Course"), next_page=True), 2: TIMEOUT})

    run_coroutine(etl.main_async(max_pages=3))  # ends normally: exit 0

    assert site.visited == [0, 1, 2]
    assert _debug_files(root) == ["page_failed.html", "page_failed.png"]  # what the browser held, then its screenshot: nothing else
    assert (root / DEBUG / "page_failed.html").read_text(encoding="utf-8") == site.held
    assert [Path(path) for path in site.screenshots] == [root / DEBUG / "page_failed.png"]
    assert _loud_lines(caplog) == [
        ("ERROR", f"Error processing page 2: Error: {TIMEOUT}"),  # the type of the error, then its message: this one names no address (T-410)
        ("WARNING", f"Page 2 could not be read: its HTML is kept as evidence in {KEPT_HTML} and its screenshot in {KEPT_SCREENSHOT}"),
        ("WARNING", "Found only 2 courses, which is suspiciously low. Check scraping."),  # what the save says of a short read, as before
    ]
    assert _titles(root) == ["Alpha Course", "Zeta Course"]


def test_the_next_page_that_fails_overwrites_the_dump(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """T-477: the names are fixed, so a dump never piles up: the page that fails after another one overwrote what that one left."""
    _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), next_page=True), 2: TIMEOUT})
    run_coroutine(etl.main_async(max_pages=2))
    later = _catalog(_course("beta", "Beta Course"), next_page=True)
    site = _site(monkeypatch, {1: later, 2: TIMEOUT})

    run_coroutine(etl.main_async(max_pages=2))  # a second run: the record of the first is there, and the argument rules all the same

    assert _debug_files(root) == ["page_failed.html", "page_failed.png"]
    assert (root / DEBUG / "page_failed.html").read_text(encoding="utf-8") == later == site.held


def test_when_the_screenshot_cannot_be_taken_the_html_is_kept_alone(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The screenshot is part of the dump only when the browser gives one: the page can be gone by the time it is asked for, and the call raises.
    The HTML is kept and named alone, with one line at WARNING for the screenshot, and the crawl ends at that page as before."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), next_page=True), 2: TIMEOUT})

    async def refusing(self, path=None):
        raise SCREENSHOT_CLOSED

    monkeypatch.setattr(_FakeSite, "screenshot", refusing)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    run_coroutine(etl.main_async(max_pages=3))  # ends normally: exit 0

    assert _debug_files(root) == ["page_failed.html"]
    assert _loud_lines(caplog) == [
        ("ERROR", f"Error processing page 2: Error: {TIMEOUT}"),
        ("WARNING", f"The screenshot of page 2 could not be kept as evidence: Error: {SCREENSHOT_CLOSED}"),
        ("WARNING", f"Page 2 could not be read: its HTML is kept as evidence in {KEPT_HTML}"),
        ("WARNING", "Found only 1 courses, which is suspiciously low. Check scraping."),  # what the save says of a short read, as before
    ]
    assert _titles(root) == ["Alpha Course"]


def test_when_the_browser_holds_nothing_one_line_says_so_and_no_file_is_written(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The evidence never decides how the run ends: when the HTML cannot be had, one line at WARNING says so by the class of the error, the folder
    of the dumps is not created, and the run ends as the error makes it. Here nothing was read, and the run fails (T-362)."""
    previous = _previous_run(root)
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"))}, content_error=CLOSED)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.main_async(max_pages=1))

    assert site.visited == [0, 1]
    assert _debug_files(root) == [] and site.screenshots == []  # the folder itself is not created
    assert _loud_lines(caplog) == [
        ("ERROR", f"Error processing page 1: Error: {CLOSED}"),
        ("WARNING", f"The HTML of page 1 could not be kept as evidence: Error: {CLOSED}"),  # by the class of the error and its message: neither names an address
    ]
    assert _saved(root) == previous


# --- The run ---


def test_a_page_with_courses_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A page with courses: the run ends, and the catalog, the run's record and the CSV hold them as they always did."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), _course("zeta", "Zeta Course"))})

    run_coroutine(etl.main_async(max_pages=1))

    saved = json.loads((root / OUTPUT / "coursera_courses.json").read_text(encoding="utf-8"))
    assert [{key: value for key, value in course.items() if key != "scraped_at"} for course in saved] == [_expected("alpha", "Alpha Course"), _expected("zeta", "Zeta Course")]  # the order of the page
    assert all(course["scraped_at"] for course in saved)
    last_run = json.loads((root / OUTPUT / "last_run_info.json").read_text(encoding="utf-8"))
    assert last_run["courses_count"] == 2 and datetime.fromisoformat(last_run["timestamp"]).tzinfo is not None  # the time of the run, with its zone
    assert set(_saved(root)) == {"coursera_courses.json", "coursera_courses.csv", "last_run_info.json"}
    assert site.urls == [HOME, f"{etl.ClassCentralScraper.BASE_URL}?sort=created-up&page=1"]  # the cookie visit, then the one page asked for


# --- The stamp of a course ---


def test_the_stamp_of_a_course_is_the_instant_of_the_run_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The freshness watcher dates the catalog by "scraped_at", read as UTC. Until the change the scraper stamped each course with the hour of
    its own clock, without a zone: an hour or two later than it is."""
    seen = datetime(2026, 12, 5, 9, 7, 49, 123456, tzinfo=UTC)
    clock = madrid_clock(seen)
    assert clock.now().isoformat() != seen.isoformat()  # the clock of the test is not UTC's
    monkeypatch.setattr(etl, "datetime", clock)
    soup = BeautifulSoup(_catalog(_course("alpha", "Alpha Course")), "html.parser")

    course = ClassCentralScraper.__new__(ClassCentralScraper).extract_course_info(soup.find("li", class_="course-list-course"), soup)

    assert {key: value for key, value in course.items() if key != "scraped_at"} == _expected("alpha", "Alpha Course")  # the rest of the record is as before
    moment = datetime.fromisoformat(course["scraped_at"])
    assert moment.tzinfo is not None and moment.utcoffset() == timedelta(0)  # the string names its zone, and it is UTC
    assert moment == seen  # and it means the instant of the run


@pytest.mark.parametrize(
    ("pages", "launch_error", "visits"),
    [
        ({1: TIMEOUT}, None, [0, 1]),  # a page that raises ends the crawl, as it always did
        ({}, LAUNCH_ERROR, []),
        ({0: TIMEOUT}, None, [0]),
    ],
    ids=["page 1 times out", "the browser cannot launch", "the cookie visit times out"],
)
def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, pages: dict, launch_error: Exception | None, visits: list[int]) -> None:
    """The first page fails, so no course was read: the run ends with an error instead of a warning and exit 0."""
    previous = _previous_run(root)
    site = _site(monkeypatch, pages, launch_error)

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.main_async(max_pages=2))

    assert site.visited == visits
    assert _saved(root) == previous


@pytest.mark.parametrize(
    ("page", "visits"),
    [
        (EMPTY_GRID, [0, 1]),
        (MAINTENANCE, [0, 1]),
        (EMPTY_GRID_WITH_NEXT, [0, 1, 2]),  # an empty page that links to the next one sends the scraper on: still no course
    ],
    ids=["an empty results grid", "a maintenance page", "an empty grid that links to the next page"],
)
def test_a_page_without_courses_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, page: str, visits: list[int]) -> None:
    """The request succeeded and no page lists a course: nothing was read, and nothing is saved or stamped again. The page loaded: it is an empty
    answer (T-477), not a failure whose evidence is kept."""
    previous = _previous_run(root)
    site = _site(monkeypatch, {1: page})
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.main_async(max_pages=3))

    assert site.visited == visits
    assert _saved(root) == previous  # the catalog, its CSV and the record of the last good run
    assert _debug_files(root) == [] and site.screenshots == []  # what the browser got is not kept: the page loaded
    assert [message for message in _lines(caplog, logging.INFO) if "courses found" in message] == [f"No courses found on page {number}" for number in visits[1:]]  # said at INFO, once per page that lists none: it was an ERROR
    assert not [line for line in _loud_lines(caplog) if "courses found" in line[1]]  # and nothing of it at WARNING or above


@pytest.mark.parametrize("second_page", [TIMEOUT, EMPTY_GRID], ids=["the next page fails", "the end of the catalog"])
def test_a_crawl_that_read_some_pages_keeps_what_it_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, second_page: str | Exception) -> None:
    """One page gave its courses and the crawl stops at the next one, on an error or at the end: the run ends normally, as it always did."""
    caplog.set_level(logging.ERROR, logger="src.etl.goldigging.goldigging_deeplearningai_courses")
    _previous_run(root)
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), _course("zeta", "Zeta Course"), next_page=True), 2: second_page})

    run_coroutine(etl.main_async(max_pages=3))  # ends normally: exit 0

    assert _titles(root) == ["Alpha Course", "Zeta Course"]  # this scraper replaces the catalog with what it read
    assert json.loads((root / OUTPUT / "last_run_info.json").read_text(encoding="utf-8"))["courses_count"] == 2
    assert site.visited == [0, 1, 2]  # no third page was asked
    if second_page is TIMEOUT:
        assert _lines(caplog, logging.ERROR) == [f"Error processing page 2: Error: {TIMEOUT}"]  # the type of the error, then its message: this one names no address (T-410)
    else:
        assert _lines(caplog, logging.ERROR) == []  # a page that brings no course is an empty answer (T-477): it was an ERROR


def test_the_script_exits_1_and_saves_nothing_when_no_course_was_read(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The orchestrator runs the script as a process: a run that read nothing ends with code 1."""
    previous = _previous_run(root)
    _site(monkeypatch, {1: TIMEOUT})
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the helper, in a thread

    with pytest.raises(SystemExit) as stopped:
        etl.main(max_pages=1)

    assert stopped.value.code == 1
    assert _saved(root) == previous


def test_a_failed_write_fails_the_run_and_leaves_the_previous_catalog(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The catalog cannot be written (the disk is full): the run ends with that error instead of exit 0, and the previous
    catalog is not emptied (the write used to open the file in place, which truncated it before failing)."""
    previous = _previous_run(root)
    _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"))})

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(etl.json, "dump", refuse)

    with pytest.raises(OSError, match="No space left on device"):
        run_coroutine(etl.main_async(max_pages=1))

    assert _saved(root) == previous  # the catalog of the last good run, its CSV and its record; no temporary file left


# --- A failed run is logged once ---


READ_NOTHING = "Class Central Coursera courses ETL read nothing: no course was read from the provider catalog; nothing was saved and the previous file is kept"


def test_a_failed_run_is_logged_once_with_one_traceback(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Until T-378 a run that read nothing was logged by ``main_async`` with its traceback and again by ``main`` with another: two lines and
    two tracebacks for one failure. One line carries the trace, and the exit code is 1."""
    previous = _previous_run(root)
    _site(monkeypatch, {1: TIMEOUT})
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the helper, in a thread
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(SystemExit) as stopped:
        etl.main(max_pages=1)

    (failed,) = [record for record in caplog.records if record.getMessage().startswith("Class Central courses ETL failed")]  # one record: the line, then the frames
    # The frames follow the line in the text of the record (T-410): the record carries no traceback object, which quotes every message of the chain
    assert failed.getMessage().startswith(f"Class Central courses ETL failed: RuntimeError: {READ_NOTHING}\nTraceback (most recent call last):\n")
    assert failed.exc_info is None and "in run\n" in failed.getMessage()  # where the error was raised
    assert stopped.value.code == 1 and _saved(root) == previous


# --- How many pages a run reads ---


def test_the_command_line_leaves_the_number_of_pages_to_the_scraper(monkeypatch: pytest.MonkeyPatch, root: Path, tmp_path: Path) -> None:
    """What production does (T-378): ``--max-pages`` has no default, so the scraper decides: 50 pages on its first run, when nothing
    records a previous one, and 10 after. Kept as it is: a default would change what a fresh volume reads."""
    parser = etl._argument_parser()
    assert parser.parse_args([]).max_pages is None
    assert parser.parse_args(["--max-pages", "3"]).max_pages == 3
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path / "first"))  # no record of a run there
    assert etl.ClassCentralScraper().max_pages == etl.MAX_PAGES_FIRST_RUN == 50
    _previous_run(root)
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    assert etl.ClassCentralScraper().max_pages == etl.MAX_PAGES_SUBSEQUENT_RUN == 10
