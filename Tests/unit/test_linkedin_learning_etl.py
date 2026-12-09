"""Unit tests for the LinkedIn Learning ETL."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from src.config.settings import get_settings
from src.etl.courses import linkedin_learning_etl
from src.etl.courses.linkedin_learning_etl import LinkedInLearningETL
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.course import LinkedInLearningCourseModel
from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

MADRID_IN_WINTER = timezone(timedelta(hours=1))


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """BaseETL creates data/<name>/checkpoints and /output under the cached settings' project root as soon as it is built (T-218).

    That root is tmp_path here, as in Tests/etl/test_base_etl.py (T-108), so building one in a test leaves nothing under the checkout.
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    yield


def test_transform_validates_course_data() -> None:
    """Transform should produce LinkedInLearningCourseModel from raw dicts."""
    etl = LinkedInLearningETL(max_pages=1)

    transformed = etl.transform(
        [
            {
                "title": "Python Essential Training",
                "url": "https://www.classcentral.com/course/linkedin-learning-python",
                "provider": "LinkedIn Learning",
                "duration": "3h 20m",
                "subject": "Software Development",
                "language": "English",
                "rating": 4.5,
                "is_free": False,
            }
        ]
    )

    assert len(transformed) == 1
    course = transformed[0]
    assert isinstance(course, LinkedInLearningCourseModel)
    assert course.title == "Python Essential Training"
    assert course.provider == "LinkedIn Learning"
    assert course.subject == "Software Development"
    assert course.rating == 4.5


def test_transform_skips_missing_title_or_url() -> None:
    """Courses without title or URL should be silently dropped."""
    etl = LinkedInLearningETL(max_pages=1)

    transformed = etl.transform(
        [
            {"url": "https://example.com/no-title"},
            {"title": "No URL Course"},
            {"title": "Valid", "url": "https://example.com/valid"},
        ]
    )

    assert len(transformed) == 1
    assert transformed[0].title == "Valid"


def test_transform_rejects_bad_rating() -> None:
    """Ratings outside 0-5 should be clamped to None."""
    etl = LinkedInLearningETL(max_pages=1)

    transformed = etl.transform(
        [{"title": "Bad Rating", "url": "https://example.com", "rating": 9.0}]
    )

    assert len(transformed) == 1
    assert transformed[0].rating is None


CUT = b'[{"title": "Kept from the run bef'  # cut where a run died while writing: not JSON


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def test_load_with_a_file_of_the_run_before_that_cannot_be_read_ends_with_error_and_writes_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """T-496. The load merges what the run read into the file of the run before, which was cut where a run died. Until 2026-12-09 a line of warning answered an empty list, and the load wrote the file, its CSV and the file about the run with the courses of this run alone: every course of the runs before was lost. The load ends with ``ETLError`` before anything is written: the file stays byte for byte."""
    etl = LinkedInLearningETL(max_pages=1)
    output_file = etl.data_dir / "linkedin_learning_courses.json"
    output_file.write_bytes(CUT)
    courses = etl.transform([{"title": "A course of this run", "url": "https://example.invalid/courses/a-course"}])  # a made-up address: no site is asked
    reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(CUT.decode())}): the run ends here and leaves the file as it is"

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        with pytest.raises(ETLError) as caught:
            etl.load(courses)

    assert error_text(caught.value) == f"ETLError: {reason}" and caught.value.context == {"etl_name": "linkedin_learning", "phase": "load"}
    assert output_file.read_bytes() == CUT  # the file of the run before, byte for byte: not what the run read alone
    assert not (etl.data_dir / "linkedin_learning_courses.csv").exists() and not (etl.data_dir / "last_run_info.json").exists()
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", reason, False)]


def test_parse_provider_page_extracts_courses() -> None:
    """_parse_provider_page should extract courses from Class Central HTML."""
    etl = LinkedInLearningETL(max_pages=1)

    html = """
    <html><body>
      <div class="catalog-grid__results">
        <li class="course-list-course">
          <a href="/course/linkedin-learning-python-essential">
            <h2 class="text-1">Python Essential Training</h2>
          </a>
          <a href="/institution/linkedin">LinkedIn Learning</a>
          <p class="text-2">Learn Python from scratch</p>
          <ul>
            <li><i class="icon-clock-charcoal"></i>3h 20m</li>
            <li><i class="icon-calendar-charcoal"></i>Self-Paced</li>
            <li><i class="icon-tag-red"></i>Free</li>
          </ul>
        </li>
      </div>
    </body></html>
    """

    courses = etl._parse_provider_page(html, page_num=1)

    assert len(courses) == 1
    c = courses[0]
    assert c["title"] == "Python Essential Training"
    assert c["url"] == "https://www.classcentral.com/course/linkedin-learning-python-essential"
    assert c["duration"] == "3h 20m"
    assert c["is_free"] is True
    assert "published_date" not in c


def test_parse_filters_non_date_calendar_values() -> None:
    """Non-date calendar text like 'No Longer Offered' should not be published_date."""
    etl = LinkedInLearningETL(max_pages=1)

    html = """
    <html><body>
      <li class="course-list-course">
        <a href="/course/x"><h2 class="text-1">Old Course</h2></a>
        <ul>
          <li><i class="icon-calendar-charcoal"></i>No Longer Offered</li>
        </ul>
      </li>
    </body></html>
    """

    courses = etl._parse_provider_page(html, page_num=1)
    assert len(courses) == 1
    assert "published_date" not in courses[0]


def test_parse_empty_page_returns_empty_list() -> None:
    """Pages with no course elements should return an empty list."""
    etl = LinkedInLearningETL(max_pages=1)

    courses = etl._parse_provider_page("<html><body>No courses here</body></html>", page_num=5)
    assert courses == []


def test_load_creates_output_file(tmp_path) -> None:
    """Load should write JSON with course data."""
    import json

    etl = LinkedInLearningETL(max_pages=1)
    etl.data_dir = tmp_path / "linkedin_learning"
    etl.output_dir = etl.data_dir / "output"
    etl.data_dir.mkdir(parents=True, exist_ok=True)
    etl.output_dir.mkdir(parents=True, exist_ok=True)

    courses = [
        LinkedInLearningCourseModel(title="Course A", url="https://example.com/a"),
        LinkedInLearningCourseModel(title="Course B", url="https://example.com/b"),
    ]

    etl.load(courses)

    output_file = etl.data_dir / "linkedin_learning_courses.json"
    assert output_file.exists()

    data = json.loads(output_file.read_text())
    assert len(data) == 2
    titles = {d["title"] for d in data}
    assert titles == {"Course A", "Course B"}

    last_run = etl.data_dir / "last_run_info.json"
    assert last_run.exists()
    run_info = json.loads(last_run.read_text())
    assert run_info["courses_count"] == 2


def test_load_deduplicates_by_url(tmp_path) -> None:
    """Load should merge with existing data and dedupe by URL."""
    import json

    etl = LinkedInLearningETL(max_pages=1)
    etl.data_dir = tmp_path / "linkedin_learning"
    etl.output_dir = etl.data_dir / "output"
    etl.data_dir.mkdir(parents=True, exist_ok=True)
    etl.output_dir.mkdir(parents=True, exist_ok=True)

    output_file = etl.data_dir / "linkedin_learning_courses.json"
    existing = [
        {"title": "Old Course", "url": "https://example.com/a", "scraped_at": "2020-01-01T00:00:00"},
    ]
    output_file.write_text(json.dumps(existing))

    new_courses = [
        LinkedInLearningCourseModel(title="New Course A", url="https://example.com/a"),
        LinkedInLearningCourseModel(title="Course B", url="https://example.com/b"),
    ]

    etl.load(new_courses)

    data = json.loads(output_file.read_text())
    assert len(data) == 2
    course_a = next(d for d in data if d["url"] == "https://example.com/a")
    assert course_a["title"] == "New Course A"


def _etl_writing_under(tmp_path) -> LinkedInLearningETL:
    """An ETL whose folders are under ``tmp_path``, as the two tests of ``load`` above build it."""
    etl = LinkedInLearningETL(max_pages=1)
    etl.data_dir = tmp_path / "linkedin_learning"
    etl.output_dir = etl.data_dir / "output"
    etl.data_dir.mkdir(parents=True, exist_ok=True)
    etl.output_dir.mkdir(parents=True, exist_ok=True)
    return etl


def _file(etl: LinkedInLearningETL) -> list[dict]:
    return json.loads((etl.data_dir / "linkedin_learning_courses.json").read_text(encoding="utf-8"))


def _stored(etl: LinkedInLearningETL, courses: list[dict]) -> None:
    """The file of the run before. Its stamps are the text ``str`` makes of a datetime, as ``load`` writes them."""
    (etl.data_dir / "linkedin_learning_courses.json").write_text(json.dumps(courses), encoding="utf-8")


@pytest.mark.parametrize(
    "kept, offered, replaces",
    [
        pytest.param("2026-12-06 05:30:00.000000", datetime(2026, 12, 6, 6, 0, tzinfo=MADRID_IN_WINTER), False, id="a stamp with an offset next to one without"),
        pytest.param("2026-12-06 06:00:00.000000", datetime(2026, 12, 6, 6, 0), False, id="a stamp with microseconds next to one without"),
        pytest.param("2026-12-06 05:30:00.000000", datetime(2026, 12, 6, 6, 0), True, id="a later instant"),
    ],
)
def test_a_course_replaces_the_record_of_its_url_only_when_its_stamp_is_a_later_instant(tmp_path, kept, offered, replaces) -> None:
    """The merge compared the stamps as text: 06:00:00+01:00 is more than 05:30:00 as text, and half an hour less as an instant.

    A stamp without a zone is an instant in UTC, as every reader of a date takes it (T-390); two that are one instant tie.
    """
    etl = _etl_writing_under(tmp_path)
    _stored(etl, [{"title": "In the file", "url": "https://example.com/a", "scraped_at": kept}])

    etl.load([LinkedInLearningCourseModel(title="Offered", url="https://example.com/a", scraped_at=offered)])

    assert _file(etl)[0]["title"] == ("Offered" if replaces else "In the file")


def test_the_file_is_ordered_by_the_instants_of_the_stamps(tmp_path) -> None:
    """Newest first. As text 06:00:00+01:00 came before 05:30:00; as instants it is half an hour earlier. No stamp, last."""
    etl = _etl_writing_under(tmp_path)
    _stored(
        etl,
        [
            {"title": "With an offset", "url": "https://example.com/offset", "scraped_at": "2026-12-06 06:00:00+01:00"},
            {"title": "Half past five", "url": "https://example.com/half-past-five", "scraped_at": "2026-12-06 05:30:00.000000"},
            {"title": "Four o'clock", "url": "https://example.com/four", "scraped_at": "2026-12-06 04:00:00.000000"},
            {"title": "Without a stamp", "url": "https://example.com/undated"},
        ],
    )

    etl.load([LinkedInLearningCourseModel(title="The newest", url="https://example.com/new", scraped_at=datetime(2026, 12, 7, 6, 0))])

    assert [course["title"] for course in _file(etl)] == ["The newest", "Half past five", "With an offset", "Four o'clock", "Without a stamp"]


def test_two_courses_stamped_with_one_instant_keep_the_order_of_the_file(tmp_path) -> None:
    """``06:00:00.000000`` and ``06:00:00`` are one instant. As text the first is more; by instants they tie and the sort is stable."""
    etl = _etl_writing_under(tmp_path)
    _stored(
        etl,
        [
            {"title": "Without the fraction", "url": "https://example.com/plain", "scraped_at": "2026-12-06 06:00:00"},
            {"title": "With it", "url": "https://example.com/fraction", "scraped_at": "2026-12-06 06:00:00.000000"},
        ],
    )

    etl.load([LinkedInLearningCourseModel(title="The newest", url="https://example.com/new", scraped_at=datetime(2026, 12, 7, 6, 0))])

    assert [course["title"] for course in _file(etl)] == ["The newest", "Without the fraction", "With it"]


# --- What a page that could not be read leaves, and how its failure ends the reading (T-410, T-499) -----------------------------
#
# A browser error names the address it could not open, a key in it included: no line of the ETL says its message. A page that fails
# ends the reading with its error (T-499): until 2026-12-09 the error was said here and the loop stopped with what the pages before it
# gave, and the run ended well with those courses. The error comes out of ``extract()`` now: the base class fails the run and ``load``
# is never reached. The HTML of a page that could not be read is kept as evidence, under one fixed name, with one line that says so.
# No test launches a browser: ``async_playwright()`` answers a fake.

KEYED_PROVIDER = "https://example.invalid/provider?key=NOT-A-REAL-KEY"  # a made-up address and key
FIRST_PAGE = f"{KEYED_PROVIDER}?sort=created-down&page=1"
KEPT_NAME = "debug_page_failed_playwright.html"
KEPT_PAGE = f"data/linkedin_learning/output/{KEPT_NAME}"  # as the line of a page that could not be read names the file
EVIDENCE = f"Page 1 could not be read: its HTML is kept as evidence in {KEPT_PAGE}"  # the line of the evidence of page 1
EMPTY_PAGE = "<html><body></body></html>"  # what the fake holds for a page that opened


def _browser_error(url: str) -> RuntimeError:
    """What the browser raises for a page it cannot open: its message names the address."""
    return RuntimeError(f'Page.goto: net::ERR_NAME_NOT_RESOLVED at {url}\nCall log:\n  - navigating to "{url}"')


class _FakePage:
    """A page whose ``goto`` raises a browser error for the openings at the positions in ``fails`` (counted from 1); any other opens a page
    whose content is ``content``, or whose content raises ``content_error``."""

    def __init__(self, fails: frozenset[int] = frozenset(), content_error: Exception | None = None, content: str = EMPTY_PAGE) -> None:
        self.fails = fails
        self.content_error = content_error
        self._content = content
        self.opened: list[str] = []

    async def goto(self, url: str, timeout: int | None = None) -> None:
        self.opened.append(url)
        if len(self.opened) in self.fails:
            raise _browser_error(url)

    async def wait_for_timeout(self, milliseconds: int) -> None:
        return None

    async def content(self) -> str:
        if self.content_error is not None:
            raise self.content_error
        return self._content


class _Pages(_FakePage):
    """A page that opened: its content is that of the page of the listing it is on (the first opening is the visit that establishes cookies)."""

    def __init__(self, *contents: str) -> None:
        super().__init__()
        self._contents = contents

    async def content(self) -> str:
        return self._contents[min(len(self.opened) - 2, len(self._contents) - 1)]


class _FakePlaywright:
    """``async_playwright()`` as the scraper uses it: the browser, its context and its page are one object. ``closed`` counts the closes."""

    def __init__(self, page: _FakePage) -> None:
        self._page = page
        self.closed = 0

    async def __aenter__(self) -> _FakePlaywright:
        return self

    async def __aexit__(self, *exc_info) -> bool:
        return False

    @property
    def chromium(self) -> _FakePlaywright:
        return self

    async def launch(self, **kwargs) -> _FakePlaywright:
        return self

    async def new_context(self, **kwargs) -> _FakePlaywright:
        return self

    async def add_init_script(self, script: str) -> None:
        return None

    async def new_page(self) -> _FakePage:
        return self._page

    async def close(self) -> None:
        self.closed += 1


def _scraper_with(monkeypatch, page: _FakePage) -> tuple[LinkedInLearningETL, _FakePlaywright]:
    """An ETL of three pages whose browser is ``page`` (and the fake that closed it), whose listing is at a made-up address that carries a key.

    ``extract()`` runs its coroutine through the helper of the suite (T-321): once the browser specs have run, the "running
    loop" marker of asyncio stays set in pytest's thread, and a plain ``asyncio.run()`` there fails with "cannot be called from
    a running event loop". The wrapper is what these tests read, so the helper goes under it.
    """
    browser = _FakePlaywright(page)
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: browser)
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    etl = LinkedInLearningETL(max_pages=3)
    etl.base_url = KEYED_PROVIDER
    return etl, browser


def _files(etl: LinkedInLearningETL) -> list[str]:
    """What the folder of the run holds, by name: the summaries of the base class, and the HTML of a page that could not be read."""
    return sorted(path.name for path in etl.output_dir.iterdir())


def test_the_first_visit_that_fails_ends_the_reading_and_nothing_is_asked_after_it(monkeypatch, caplog) -> None:
    """The visit that establishes the cookies. Until T-499 its error was said and the run went on to read nothing: an empty run, ended well."""
    page = _FakePage(fails=frozenset({1}))
    etl, browser = _scraper_with(monkeypatch, page)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match="ERR_NAME_NOT_RESOLVED"):
        etl.extract()

    assert len(page.opened) == 1 and browser.closed == 1  # the first page of the listing is never asked; the browser is closed on the way out
    assert _files(etl) == []  # the visit is no page of the listing: there is nothing to keep
    assert s.loud(caplog, etl.logger.name) == []  # the base class says the error: nothing of it here, and never the address


def test_a_page_of_the_listing_that_cannot_be_opened_ends_the_reading_and_its_html_is_kept(monkeypatch, caplog) -> None:
    """Until T-499 the error was said by its class and the loop stopped with what the pages before it gave, and the run ended well."""
    page = _FakePage(fails=frozenset({2}))
    etl, browser = _scraper_with(monkeypatch, page)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match="ERR_NAME_NOT_RESOLVED"):
        etl.extract()

    assert len(page.opened) == 2 and page.opened[1] == FIRST_PAGE and browser.closed == 1  # the reading ends at the page that failed: page 2 is never asked
    assert _files(etl) == [KEPT_NAME]
    assert (etl.output_dir / KEPT_NAME).read_text(encoding="utf-8") == EMPTY_PAGE  # the HTML the browser held for the page that could not be opened
    assert s.loud(caplog, etl.logger.name) == [s.Said("WARNING", EVIDENCE, False)]
    assert "NOT-A-REAL-KEY" not in caplog.text


def test_a_local_error_on_a_page_ends_the_reading_and_the_evidence_decides_nothing(monkeypatch, caplog) -> None:
    """An error of this machine, not of a request. The HTML cannot be read a second time to be kept: one line says so, and the error ends
    the reading all the same."""
    etl, browser = _scraper_with(monkeypatch, _FakePage(content_error=OSError("disk full")))

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(OSError, match="disk full"):
        etl.extract()

    assert browser.closed == 1 and _files(etl) == []
    assert s.loud(caplog, etl.logger.name) == [s.Said("WARNING", "The HTML of page 1 could not be kept as evidence: OSError: disk full", False)]


def test_the_run_fails_before_writing_and_the_file_of_the_run_before_stays(monkeypatch, caplog) -> None:
    """Through ``run()``: a page that fails fails the run, nothing is written, and what the base class says is the class of the error."""
    etl, _ = _scraper_with(monkeypatch, _FakePage(fails=frozenset({2})))
    _stored(etl, [{"title": "In the file", "url": "https://example.com/a", "scraped_at": "2026-12-06 06:00:00"}])
    last_run = etl.data_dir / "last_run_info.json"
    last_run.write_text('{"timestamp": "2026-12-06T06:00:00+00:00"}', encoding="utf-8")
    etl.max_retries = 0

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError, match="RuntimeError"):
        etl.run()

    assert _file(etl) == [{"title": "In the file", "url": "https://example.com/a", "scraped_at": "2026-12-06 06:00:00"}]
    assert last_run.read_text(encoding="utf-8") == '{"timestamp": "2026-12-06T06:00:00+00:00"}'
    assert not (etl.data_dir / "linkedin_learning_courses.csv").exists()  # ``load`` is never reached
    assert KEPT_NAME in _files(etl)
    assert s.loud(caplog, etl.logger.name) == [s.Said("WARNING", EVIDENCE, False), s.Said("ERROR", "extract failed after 1 attempt: RuntimeError", False)]
    assert "NOT-A-REAL-KEY" not in caplog.text


def test_a_first_page_that_gives_no_course_is_kept_as_evidence_and_the_run_is_an_empty_run(monkeypatch, caplog) -> None:
    """The page opened and says no course: what the site answered is the evidence, as with a page that could not be opened (T-449).

    Until T-499 the first page was written on every run, as ``debug_page_1.html``, and this was the one case that made it worth something.
    The run is an empty run, as before: the base class fails the third in a row (T-214).
    """
    page = _FakePage()
    etl, browser = _scraper_with(monkeypatch, page)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.extract() == []

    assert len(page.opened) == 2 and browser.closed == 1  # the visit and the first page: no page behind an empty first one
    assert _files(etl) == [KEPT_NAME]
    assert s.loud(caplog, etl.logger.name) == [s.Said("WARNING", "No course elements found on page 1", False), s.Said("WARNING", EVIDENCE, False)]


def test_a_later_page_that_gives_no_course_is_the_end_of_the_listing_and_keeps_nothing(monkeypatch, caplog) -> None:
    """A page with no course behind pages with courses is where the listing ends: nothing is kept of it."""
    page = _Pages(ONE_COURSE_PAGE, EMPTY_PAGE, ONE_COURSE_PAGE)
    etl, _ = _scraper_with(monkeypatch, page)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        courses = etl.extract()

    assert len(courses) == 1 and len(page.opened) == 3  # the visit, page 1 and page 2: page 3 is never asked
    assert _files(etl) == []
    assert s.loud(caplog, etl.logger.name) == [s.Said("WARNING", "No course elements found on page 2", False)]


def test_a_run_that_reads_every_page_keeps_no_page(monkeypatch, caplog) -> None:
    """Until T-499 every run wrote the first page of the catalog, about 400 KB, with a line at INFO, and nothing read it."""
    page = _Pages(ONE_COURSE_PAGE, ONE_COURSE_PAGE)
    etl, browser = _scraper_with(monkeypatch, page)
    etl.max_retries = 0

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        etl.run()

    assert len(_file(etl)) == 1 and len(page.opened) == 4 and browser.closed == 1  # the visit and the three pages, one course each: one by its URL
    assert not [name for name in _files(etl) if name.endswith(".html")]
    assert not [message for message in caplog.messages if "debug" in message.lower() or "evidence" in message]


# --- The stamps a course carries name their zone (T-409) --------------------------------------------------------------
#
# A stamp Watchtower writes into data/ says UTC. ``scraped_at`` of a course and ``timestamp`` of the last run are written
# through ``utc_stamp()``; the merge and the order read a stamp as an instant whatever way the file says it. A course
# of the previous file that the run did not read again is written as it came, zone or not: this file keeps the stamps
# without a zone of those courses until they are read again.

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=timezone.utc)  # what utc_now() answers: 18:05 in Madrid in December

ONE_COURSE_PAGE = """
<html><body>
  <div class="catalog-grid__results">
    <li class="course-list-course">
      <a href="/course/linkedin-learning-python-essential"><h2 class="text-1">Python Essential Training</h2></a>
    </li>
  </div>
</body></html>
"""


class _ListingPage(_FakePage):
    """A browser page whose content is a listing of one course."""

    def __init__(self, listing: str) -> None:
        super().__init__()
        self._listing = listing

    async def content(self) -> str:
        return self._listing


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
def test_the_run_writes_the_stamps_of_ours_with_their_zone_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """``scraped_at`` of the course and ``timestamp`` of the last run end with ``+00:00`` and name the instant of the frozen clock."""
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _FakePlaywright(_ListingPage(ONE_COURSE_PAGE)))
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # the loop through the helper: the browser specs leave the running-loop marker set (T-321)
    monkeypatch.setattr(linkedin_learning_etl, "datetime", clock(FROZEN))
    monkeypatch.setattr(linkedin_learning_etl, "utc_now", lambda: FROZEN.replace(tzinfo=None))
    etl = LinkedInLearningETL(max_pages=1)
    etl.base_url = KEYED_PROVIDER
    etl.max_retries = 0

    etl.run()

    course = _file(etl)[0]
    assert course["title"] == "Python Essential Training"
    assert course["scraped_at"] == "2026-12-06T17:05:00+00:00"  # the same text under both clocks
    assert datetime.fromisoformat(course["scraped_at"]) == FROZEN
    assert course["created_at"].endswith("+00:00")  # the model's own stamp: it takes the real clock, and it names its zone
    last_run = json.loads((etl.data_dir / "last_run_info.json").read_text(encoding="utf-8"))
    assert last_run["timestamp"] == "2026-12-06T17:05:00+00:00"
    assert datetime.fromisoformat(last_run["timestamp"]) == FROZEN


@pytest.mark.parametrize("kept", ["2026-12-06T06:00:00.000000+00:00", "2026-12-06T06:00:00Z", "2026-12-06T06:00:00.000000"], ids=["with +00:00", "with Z", "without a zone"])
def test_one_instant_read_from_a_stamp_of_each_kind_decides_alike(tmp_path, kept) -> None:
    """A course read again replaces the record of its URL only when its stamp is a later instant, whatever way the file said the instant."""
    etl = _etl_writing_under(tmp_path)
    _stored(etl, [{"title": "In the file", "url": "https://example.com/a", "scraped_at": kept}])
    later = LinkedInLearningCourseModel(title="Read again, half a second later", url="https://example.com/a", scraped_at=datetime(2026, 12, 6, 6, 0, 0, 500000))

    etl.load([LinkedInLearningCourseModel(title="Read again, the same instant", url="https://example.com/a", scraped_at=datetime(2026, 12, 6, 6, 0))])

    assert _file(etl)[0]["title"] == "In the file"  # one instant: the record of the file stays

    etl.load([later])

    assert _file(etl)[0]["title"] == "Read again, half a second later"


def test_the_order_of_the_file_is_the_order_of_the_instants_whatever_way_each_stamp_is_written(tmp_path) -> None:
    """Newest first, by the instant and not by the text: a stamp with ``+00:00``, one with ``Z`` and one without a zone."""
    etl = _etl_writing_under(tmp_path)
    _stored(
        etl,
        [
            {"title": "Zoned, a quarter to six", "url": "https://example.com/zoned", "scraped_at": "2026-12-06T17:45:00+00:00"},
            {"title": "Zulu, half past five", "url": "https://example.com/zulu", "scraped_at": "2026-12-06T17:30:00Z"},
            {"title": "Plain, five past six", "url": "https://example.com/plain", "scraped_at": "2026-12-06T18:05:00.000000"},
        ],
    )

    etl.load([LinkedInLearningCourseModel(title="Read again, ten to six", url="https://example.com/zoned", scraped_at=datetime(2026, 12, 6, 17, 50))])

    saved = _file(etl)
    assert [course["title"] for course in saved] == ["Plain, five past six", "Read again, ten to six", "Zulu, half past five"]
    # the course read again is written by the model, with the zone; the two others are written as the file had them
    assert [course["scraped_at"] for course in saved] == ["2026-12-06T18:05:00.000000", "2026-12-06T17:50:00+00:00", "2026-12-06T17:30:00Z"]
