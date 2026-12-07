"""Class Central's Coursera catalog (goldigging_coursera_courses): a run that reads no course fails (the T-362 rule).

Until now a page error, a browser that could not launch or a catalog that held no course ended the run with a warning
("No courses to save") and exit code 0, so the cycle printed SUCCESS while nothing was read. A crawl that read some
pages and then failed keeps what it read, as it always did. No test launches a browser: ``async_playwright()``
answers fakes, and the scraper's files go to tmp_path.

The freshness watcher dates the catalog by ``scraped_at``, read as UTC (T-390): the stamp of a course is the instant of
the run in UTC, whatever the clock of the machine. The test of that hands the module a ``datetime`` whose clock is
Madrid's (``Tests.etl.clocks``), because the zone of the machine that runs the tests is not decided here.

What a run keeps under data/coursera/debug/ (T-449): the HTML of a page that lists no course, the evidence of the failure,
and nothing else. Every run used to save the HTML and a screenshot of its first page there, and said so at INFO.

What the three broad handlers say of the error (the rule of T-397, as of T-410): the listing whose extraction fails, the CSV that could not be
written and the save that failed. Their lines said the exception as it came, and the exception of a request quotes the address that was asked, key
included. They say what ``error_text`` keeps: the class of the error, and the message only of a local one.

The logger is named by the path of its module, as every script of the cycle is since T-388: ``CourseraCoursesETL`` was a name by hand (T-378).
"""

import ast
import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as log_types
from src.etl.goldigging import goldigging_coursera_courses as etl
from src.etl.goldigging import goldigging_deeplearningai_courses as deeplearningai
from src.etl.goldigging.goldigging_coursera_courses import CourseraScraper
from src.watchers.data_freshness_watcher import newest_item_epoch
from Tests.etl.clocks import madrid_clock

OUTPUT = "data/coursera"  # BASE_OUTPUT_DIR of the module
TIMEOUT = PlaywrightError("Page.goto: Timeout 60000ms exceeded.")
LAUNCH_ERROR = PlaywrightError("Executable doesn't exist at /nowhere/chrome.exe")
# Pages the site may serve in order that list no course. Neither carries the challenge marker: that path calls cloudscraper.
EMPTY_GRID = "<html><body><div class='catalog-grid__results'></div></body></html>"
MAINTENANCE = "<html><body><h1>We will be back soon</h1></body></html>"

# What a good run left: a failed run must leave the three files as they are, and add nothing next to them.
PREVIOUS_CATALOG = b'[{"title": "Yesterday Course", "url": "https://www.classcentral.com/course/yesterday/", "scraped_at": "2026-12-04T06:00:00.000000"}]'
PREVIOUS_CSV = b"title,url\nYesterday Course,https://www.classcentral.com/course/yesterday/\n"
PREVIOUS_LAST_RUN = b'{"timestamp": "2026-12-04T06:00:00.000000", "courses_count": 1, "new_courses_added": 1, "duplicates_removed": 0}'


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


def _catalog(*courses: str) -> str:
    return f"<html><body><ul class='catalog'>{''.join(courses)}</ul></body></html>"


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


def _unstamped(courses: list[dict]) -> list[str]:
    """The records of a catalog without their time stamp, as sorted JSON lines: the catalog is compared whatever its order."""
    return sorted(json.dumps({key: value for key, value in course.items() if key != "scraped_at"}, sort_keys=True) for course in courses)


def _lines(*records: dict) -> list[str]:
    """The expected records in the same form."""
    return sorted(json.dumps(record, sort_keys=True) for record in records)


# --- Fakes of the browser the scraper drives ---


class _FakeSite:
    """What the site answers page by page: its content, or an error, which the navigation raises.

    The pages are told by the number in the address; 0 is the home page the scraper visits first.
    """

    def __init__(self, pages: dict[int, str | Exception]) -> None:
        self.pages, self.visited, self._content = pages, [], ""
        self.screenshots: list = []  # every screenshot the scraper asked for

    async def goto(self, url, timeout=None):
        found = re.search(r"page=(\d+)", url)
        number = int(found.group(1)) if found else 0
        self.visited.append(number)
        answer = self.pages.get(number, MAINTENANCE)
        if isinstance(answer, Exception):
            raise answer
        self._content = answer

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return self._content

    async def screenshot(self, path=None):
        self.screenshots.append(path)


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
    project: until T-449 the tests leaned on the debug folder, which the scraper created beside the catalog, for the folder of the catalog to exist.
    """
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda directories: [Path(etl.get_project_root()).joinpath(directory).mkdir(parents=True, exist_ok=True) for directory in directories])
    return tmp_path


def _site(monkeypatch: pytest.MonkeyPatch, pages: dict[int, str | Exception], launch_error: Exception | None = None) -> _FakeSite:
    """Make ``async_playwright()`` answer a browser that serves ``pages`` (any other: a maintenance page)."""
    site = _FakeSite(pages)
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


def _catalog_as_saved(root: Path) -> list[dict]:
    return json.loads((root / OUTPUT / "coursera_courses.json").read_text(encoding="utf-8"))


# --- The run ---


def test_a_page_with_courses_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A page with courses: the run ends, and the catalog, the run's record and the CSV hold them as they always did."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course"), _course("zeta", "Zeta Course"))})

    run_coroutine(etl.main_async(max_pages=1))

    saved = _catalog_as_saved(root)
    assert _unstamped(saved) == _lines(_expected("alpha", "Alpha Course"), _expected("zeta", "Zeta Course"))
    assert all(course["scraped_at"] for course in saved)
    last_run = json.loads((root / OUTPUT / "last_run_info.json").read_text(encoding="utf-8"))
    assert last_run["new_courses_added"] == 2 and datetime.fromisoformat(last_run["timestamp"]).tzinfo is not None  # the time of the run, with its zone
    assert set(_saved(root)) == {"coursera_courses.json", "coursera_courses.csv", "last_run_info.json"}
    assert site.visited == [0, 1]  # the cookie visit, then the one page asked for


# --- The debug folder (T-449) ---


def _debug_files(root: Path) -> list[str]:
    """The files under the debug folder of the output, by name; none when the folder was never created."""
    folder = root / OUTPUT / "debug"
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def _loud_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What the ETL said at WARNING or above: the level and the line."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.levelno >= logging.WARNING]


def test_a_run_where_every_page_loads_saves_nothing_under_debug(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-449: every run saved the HTML and a screenshot of its first page under data/coursera/debug/ and said so at INFO, and nothing read them.
    A page that loads leaves nothing there: the folder itself is not created."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course")), 2: _catalog(_course("beta", "Beta Course"))})
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    run_coroutine(etl.main_async(max_pages=2))

    assert site.visited == [0, 1, 2]
    assert _debug_files(root) == [] and not (root / OUTPUT / "debug").exists()
    assert site.screenshots == []  # no screenshot of a page that loads
    assert not [record.getMessage() for record in caplog.records if record.getMessage().startswith("Saved debug info")]  # and the line that said so is gone
    assert set(_saved(root)) == {"coursera_courses.json", "coursera_courses.csv", "last_run_info.json"}


def test_a_page_that_lists_no_course_keeps_its_html_and_says_so_at_warning(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-449: the evidence of the failure stays, the HTML the site answered; the screenshot goes, and the line is a WARNING by the number
    of the page, never by its address (it was an ERROR: the run does not fail for a page after the first)."""
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course")), 2: MAINTENANCE})
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    run_coroutine(etl.main_async(max_pages=3))  # the crawl ends at the page without courses; the run ends well with what it read before

    assert site.visited == [0, 1, 2]
    assert _debug_files(root) == ["page_2_failed.html"]  # one file, the HTML: no page of a run that loaded, no screenshot
    assert (root / OUTPUT / "debug" / "page_2_failed.html").read_text(encoding="utf-8") == MAINTENANCE
    assert site.screenshots == []
    assert _loud_lines(caplog) == [
        ("WARNING", "No courses found on page 2; its HTML was kept as data/coursera/debug/page_2_failed.html"),  # by its number, never by its address
        ("WARNING", "Found only 1 courses, which is suspiciously low. Check scraping."),  # what the save says of a short read, as before
    ]
    assert [course["title"] for course in _catalog_as_saved(root)] == ["Alpha Course"]


# --- The stamp of a course ---


def test_the_stamp_of_a_course_is_the_instant_of_the_run_in_utc_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The freshness watcher dates the catalog by "scraped_at", read as UTC. Until the change the scraper stamped each course with the hour of
    its own clock, without a zone: an hour or two later than it is."""
    seen = datetime(2026, 12, 5, 9, 7, 49, 123456, tzinfo=UTC)
    clock = madrid_clock(seen)
    assert clock.now().isoformat() != seen.isoformat()  # the clock of the test is not UTC's
    monkeypatch.setattr(etl, "datetime", clock)
    soup = BeautifulSoup(_catalog(_course("alpha", "Alpha Course")), "html.parser")

    course = CourseraScraper.__new__(CourseraScraper).extract_course_info(soup.find("li", class_="course-list-course"), soup)

    assert _unstamped([course]) == _lines(_expected("alpha", "Alpha Course"))  # the rest of the record is as before
    moment = datetime.fromisoformat(course["scraped_at"])
    assert moment.tzinfo is not None and moment.utcoffset() == timedelta(0)  # the string names its zone, and it is UTC
    assert moment == seen  # and it means the instant of the run


def test_a_catalog_stamped_before_the_change_takes_the_new_stamps_next_to_its_own(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Production holds a catalog whose courses carry a stamp without a zone: the ETL wrote the hour of its clock until T-390. The runs after the
    change write stamps with a zone next to them. The merge still ends, a course not seen again keeps its record as it was, and the freshness
    watcher dates the catalog by the newest instant, whichever of the two forms it has."""
    seen = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(etl, "datetime", madrid_clock(seen))
    catalog = tmp_path / "coursera_courses.json"
    old = {**_expected("old", "Stamped the day before"), "url": "https://www.classcentral.com/course/old/", "scraped_at": "2026-12-05T23:30:00.000000"}
    catalog.write_text(json.dumps([old]), encoding="utf-8")
    scraper = CourseraScraper.__new__(CourseraScraper)
    scraper.output_dir, scraper.courses_file, scraper.last_run_file = str(tmp_path), str(catalog), str(tmp_path / "last_run_info.json")

    scraper.save_courses([{**_expected("new", "Stamped today"), "url": "https://www.classcentral.com/course/new/", "scraped_at": seen.isoformat()}])

    saved = json.loads(catalog.read_text(encoding="utf-8"))
    assert [course["title"] for course in saved] == ["Stamped today", "Stamped the day before"]  # newest first
    assert saved[1] == old  # a course not seen again keeps its record, its stamp without a zone included
    assert newest_item_epoch(catalog, "scraped_at") == seen.timestamp()  # what the freshness watcher reads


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


@pytest.mark.parametrize("page", [EMPTY_GRID, MAINTENANCE], ids=["an empty results grid", "a maintenance page"])
def test_a_page_without_courses_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, page: str) -> None:
    """The request succeeded and the page lists no course: nothing was read, and nothing is saved or stamped again."""
    previous = _previous_run(root)
    site = _site(monkeypatch, {1: page})
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.main_async(max_pages=2))

    assert site.visited == [0, 1]
    assert _saved(root) == previous  # the catalog, its CSV and the record of the last good run
    assert _debug_files(root) == ["page_1_failed.html"]  # what the browser got, for a look, and the only file there
    assert (root / OUTPUT / "debug" / "page_1_failed.html").read_text(encoding="utf-8") == page
    assert site.screenshots == []
    assert _loud_lines(caplog) == [("WARNING", "No courses found on page 1; its HTML was kept as data/coursera/debug/page_1_failed.html")]


def test_a_crawl_that_read_some_pages_keeps_what_it_read(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """One page gave its courses and the next one fails: the crawl stops there, the run ends normally, as it always did."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    _previous_run(root)
    site = _site(monkeypatch, {1: _catalog(_course("alpha", "Alpha Course")), 2: TIMEOUT})

    run_coroutine(etl.main_async(max_pages=3))  # ends normally: exit 0

    assert sorted(course["title"] for course in _catalog_as_saved(root)) == ["Alpha Course", "Yesterday Course"]  # merged into the catalog
    assert site.visited == [0, 1, 2]  # the failed page ended the crawl: no third page was asked
    assert f"Error processing page 2: Error: {TIMEOUT}" in [record.getMessage() for record in caplog.records if record.name == etl.logger.name]  # the type of the error, then its message: this one names no address (T-410)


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


# --- What the three broad handlers say of the error ---


# An address with a key in its query string, as the message of a failed request repeats it. Both are made up for these tests.
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
THE_ADDRESS = f"https://{HOST}/coursera/courses.json?key={KEY}"
NOTHING_LEFT = "No space left on device"  # the message of an error of this machine: it names no address

# How each handler is made to fail: by the error of a request nobody answered, whose message quotes the address and the key, or by a local error.
# The third column is what ``error_text`` keeps of it: the class alone, or the class and the message.
REFUSALS = [
    pytest.param(lambda: log_types.http_error(THE_ADDRESS, kind=requests.exceptions.ConnectionError), requests.exceptions.ConnectionError, "ConnectionError", id="a failed request"),
    pytest.param(lambda: OSError(NOTHING_LEFT), OSError, f"OSError: {NOTHING_LEFT}", id="a local error"),
]


def _lines_starting_with(caplog: pytest.LogCaptureFixture, start: str) -> list[tuple[str, str]]:
    """What the ETL said in the lines that start with ``start``: their level and their text."""
    return [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name and record.getMessage().startswith(start)]


def _nothing_of_the_address(caplog: pytest.LogCaptureFixture) -> None:
    """Nothing captured holds the host that was asked for, nor the key."""
    assert HOST not in caplog.text and KEY not in caplog.text, caplog.text


def _a_listing() -> dict:
    """A course as the crawl hands it to the save: its record and the stamp of the run."""
    return {**_expected("alpha", "Alpha Course"), "scraped_at": "2026-12-07T09:00:00+00:00"}


def _scraper(tmp_path: Path) -> CourseraScraper:
    """A scraper whose three files are under ``tmp_path``."""
    scraper = CourseraScraper.__new__(CourseraScraper)
    scraper.output_dir, scraper.courses_file, scraper.last_run_file = str(tmp_path), str(tmp_path / "coursera_courses.json"), str(tmp_path / "last_run_info.json")
    return scraper


@pytest.mark.parametrize(("refusal", "kind", "said"), REFUSALS)
def test_a_listing_whose_extraction_fails_is_left_out_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, refusal, kind: type[Exception], said: str) -> None:
    """The line said the exception as it came. It says what ``error_text`` keeps, and the listing is left out as before: a run does not fail for one course."""
    # The stamp of the listing is the last thing the extraction reads: there is where it is made to fail

    def now(tz: object) -> None:
        raise refusal()

    monkeypatch.setattr(etl, "datetime", SimpleNamespace(now=now))
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)
    soup = BeautifulSoup(_catalog(_course("alpha", "Alpha Course")), "html.parser")

    course = CourseraScraper.__new__(CourseraScraper).extract_course_info(soup.find("li", class_="course-list-course"), soup)

    assert course is None
    assert _lines_starting_with(caplog, "Error extracting course info: ") == [("ERROR", f"Error extracting course info: {said}")]
    _nothing_of_the_address(caplog)


@pytest.mark.parametrize(("refusal", "kind", "said"), REFUSALS)
def test_a_csv_that_cannot_be_written_is_one_line_naming_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, refusal, kind: type[Exception], said: str) -> None:
    """The CSV is a convenience beside the catalog: when it cannot be written, the catalog and the record of the run are already there and the run
    ends well. The WARNING said the exception as it came; it says what ``error_text`` keeps."""
    import pandas as pd

    def refuse(*args: object, **kwargs: object) -> None:
        raise refusal()

    monkeypatch.setattr(pd.DataFrame, "to_csv", refuse)
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    _scraper(tmp_path).save_courses([_a_listing()])

    assert [course["title"] for course in json.loads((tmp_path / "coursera_courses.json").read_text(encoding="utf-8"))] == ["Alpha Course"]  # the catalog was written before the CSV
    assert (tmp_path / "last_run_info.json").exists() and not (tmp_path / "coursera_courses.csv").exists()
    assert _lines_starting_with(caplog, "Could not save courses to CSV: ") == [("WARNING", f"Could not save courses to CSV: {said}")]
    assert _lines_starting_with(caplog, "Error saving courses: ") == []  # the save itself did not fail
    _nothing_of_the_address(caplog)


@pytest.mark.parametrize(("refusal", "kind", "said"), REFUSALS)
def test_a_save_that_fails_names_the_type_of_the_error_and_fails_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, refusal, kind: type[Exception], said: str) -> None:
    """The record of the run cannot be written: the save raises the error, as before, and its one ERROR line says what ``error_text`` keeps."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise refusal()

    monkeypatch.setattr(etl, "write_json_whole", refuse)
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    with pytest.raises(kind):
        _scraper(tmp_path).save_courses([_a_listing()])

    assert _lines_starting_with(caplog, "Error saving courses: ") == [("ERROR", f"Error saving courses: {said}")]
    _nothing_of_the_address(caplog)


# --- The logger ---


def test_the_logger_is_named_by_the_path_of_its_module_written_out() -> None:
    """The name of the logger was written by hand (``CourseraCoursesETL``, T-378): it said which catalog the lines were about, and neither the package nor
    the script. It is the path of the module now, as for every script of the cycle (T-388): ``src.etl.goldigging.goldigging_coursera_courses``. The path
    is written out in the line, not read from ``__name__``: that is ``__main__`` when the orchestrator runs the script by path."""
    assert etl.logger.name == "src.etl.goldigging.goldigging_coursera_courses" == etl.__name__  # imported here, the module is named by its path
    tree = ast.parse(Path(etl.__file__).read_text(encoding="utf-8"))
    (given,) = [node.value for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "logger" for target in node.targets)]
    assert isinstance(given, ast.Call) and isinstance(given.func, ast.Name) and given.func.id == "get_logger"  # the logger of the module is the one this line builds
    # The argument of the call as the tree holds it: the string written out, or the name of a variable
    assert [argument.value if isinstance(argument, ast.Constant) else argument.id if isinstance(argument, ast.Name) else "?" for argument in given.args] == [etl.__name__]


def test_each_course_scraper_logs_under_its_own_name() -> None:
    """Until T-378 both course scrapers logged as ``classcentral_scraper``, the site's name: one name for two scripts, and neither said which
    course catalog it was about. Each has its own still; what the other one is named is its own test's to say."""
    assert etl.logger.name != deeplearningai.logger.name


# --- A failed run is logged once ---


READ_NOTHING = "Coursera courses ETL read nothing: no course was read from the Class Central catalog; nothing was saved and the previous file is kept"


def test_a_failed_run_is_logged_once_with_one_traceback(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Until T-378 a run that read nothing was logged by ``main_async`` with its traceback and again by ``main`` with another: two lines and
    two tracebacks for one failure. One line carries the trace, and the exit code is 1."""
    previous = _previous_run(root)
    _site(monkeypatch, {1: TIMEOUT})
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the helper, in a thread
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(SystemExit) as stopped:
        etl.main(max_pages=1)

    (failed,) = [record for record in caplog.records if record.getMessage().startswith("Coursera courses ETL failed")]  # one record: the line, then the frames
    # The frames follow the line in the text of the record (T-410): the record carries no traceback object, which quotes every message of the chain
    assert failed.getMessage().startswith(f"Coursera courses ETL failed: RuntimeError: {READ_NOTHING}\nTraceback (most recent call last):\n")
    assert failed.exc_info is None and "in run\n" in failed.getMessage()  # where the error was raised
    assert stopped.value.code == 1 and _saved(root) == previous


# --- How many pages a run reads ---


def test_the_command_line_reads_ten_pages_on_every_run() -> None:
    """What production does (T-378): the orchestrator runs the script with no argument, ``--max-pages`` defaults to 10, and the scraper's
    first-run branch (150 pages) is never reached from the command line. Kept as it is: another default would change what a fresh volume
    reads."""
    parser = etl._argument_parser()
    assert parser.parse_args([]).max_pages == 10
    assert parser.parse_args(["--max-pages", "3"]).max_pages == 3


def test_the_scraper_built_without_a_limit_reads_150_pages_on_its_first_run_and_10_after(monkeypatch: pytest.MonkeyPatch, root: Path, tmp_path: Path) -> None:
    """The first-run branch belongs to the scraper alone: it is reached when nothing records a previous run and no limit is given."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path / "first"))  # no record of a run there
    assert etl.CourseraScraper(max_pages=10).max_pages == 10  # what the command line gives: ten pages on a first run too
    assert etl.CourseraScraper().max_pages == etl.MAX_PAGES_FIRST_RUN == 150
    _previous_run(root)
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    assert etl.CourseraScraper().max_pages == etl.MAX_PAGES_SUBSEQUENT_RUN == 10
