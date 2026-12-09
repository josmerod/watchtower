"""The Pluralsight courses ETL: the stamp it writes names its zone, and its merge and its order read a stamp as an instant (T-409).

Nothing here asks the network: the search layer is doubled, page by page. ``extract`` answers the raw courses that the reader
builds from the hits of a page, and the run goes on from there: the model, the merge with the file of the run before, the
file, the order.

A course of the previous file that the run did not read again is written as it came, zone or not: this file keeps the stamps
without a zone of those courses until they are read again.

A file of the run before that cannot be read whole ends the run with ``ETLError`` before anything is written (T-496). The
reading itself is proven once for every ETL that keeps such a file, in ``Tests/etl/test_unreadable_previous_file.py``; here
the run is read whole, through the base class.

What the reading reads (T-511): the search layer of the catalog itself. Until 2026-12-09 the reading drove a browser over the
catalog page ``/browse?sort=new&page=N`` and waited for its course links; on the catalog of that day no course link is in the
HTML the page answers (measured here and in production: two hundred anchors, none under ``/courses/``, the courses' links
only as unrendered ``href="/${hit.url}"`` templates) and no link renders for a headless browser in thirty seconds of
polling. The page's own static HTML names the search layer it renders its grid from, an index with one replica per sort;
the reading asks that layer for the page's own query — the replica of the newest first, the page's own filter, twenty hits
a page, the page counted as the page counts it — with the plain client, and keeps the hits whose path is a course's.

What an ask carries (T-492's successor): one budget, measured — the layer answered in about half a second in the reading of
2026-12-09 — and no pause before the first ask. A page whose ask or whose answer fails costs that page alone (T-477): one
line at ERROR by the class of what failed, and the next page is asked. What is said per page and per hit is said at DEBUG;
the page number of each ask and the count of the run stay at INFO; no line names the address of the layer, whose query
carries the site's public search key.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

from src.config.settings import get_settings
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.goldigging import goldigging_pluralsight_courses as module
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.course import PluralsightCourseModel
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


def _hit(slug, title, **extra):
    """A hit of the search layer that is a course, as the layer spells its fields."""
    return {
        "title": title,
        "path": f"/courses/{slug}",
        "pageType": "Course",
        "sortDate": "1796768063",
        "learnAuthors": ["Someone"],
        "learnDuration": "1h 3m",
        "learnLevel": "Intermediate",
        "objectID": f"https://www.pluralsight.com/courses/{slug}",
        **extra,
    }


def _raw(slug, title):
    """A raw course as the reader builds it from a hit of the search layer."""
    etl = module.PluralsightETL(max_pages=1)
    return etl._course_from_hit(_hit(slug, title))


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


# --- What the reading asks of the search layer, and what it says per page (T-511, T-477) ---#

ENDPOINT = f"{module.SEARCH_HOST}/1/indexes/*/queries"  # the one address the reading asks; its query carries the site's public search key
THE_INDEX = module.SEARCH_INDEX  # the replica of the newest first, the one the page's own static HTML names for its ?sort=new
THE_FILTER = module.SEARCH_FILTER  # the page's own filter: the four kinds of content of its catalog
HITS_PER_PAGE = module.HITS_PER_PAGE  # twenty hits a page, as the page itself asks
BUDGET = module.ASK_TIMEOUT_S  # the seconds one ask may take, measured from the layer's own answers
OUT_OF_REACH = requests.exceptions.ConnectionError("the layer is out of reach")  # an ask nobody answered
NOT_JSON = "not json made for this file"  # an answer the reader of JSON refuses
NOT_FROM_JSON = "JSONDecodeError"  # what error_text keeps of it: the class of the client's own decoder, alone
UNREACHABLE = "ConnectionError"  # what error_text keeps of an ask nobody answered


class _BadHit:
    """A hit whose fields cannot be read: each of them raises."""

    def __init__(self, mistake: Exception) -> None:
        self.mistake = mistake

    def get(self, key: str, default: object = None) -> object:
        raise self.mistake


class _Page:
    """What one page of the catalog answers: its hits, or what fails, and where it fails."""

    def __init__(self, hits: list[dict] | None = None, ask_error: Exception | None = None, body: str | None = None, shapeless: bool = False) -> None:
        self.hits = hits if hits is not None else []
        self.ask_error, self.body, self.shapeless = ask_error, body, shapeless


class _Layer:
    """The search layer as the reading asks it, page by page: it answers what each page says, by the page the ask carries.

    Every ask is recorded: its address, its query of authentication, its body, its budget and its headers.
    """

    def __init__(self, pages: dict[int, _Page]) -> None:
        self.pages, self.asks = pages, []

    def post(self, url: str, **options: object) -> requests.Response:
        ask = options.get("json") or {}
        first = (ask.get("requests") or [{}])[0]  # the page the ask carries, as the layer counts its pages from zero
        number = int(first.get("page") or 0) + 1
        self.asks.append({"url": url, "number": number, **options})
        the_page = self.pages.get(number, _Page())
        if the_page.ask_error is not None:
            raise the_page.ask_error
        answer = requests.Response()
        answer.status_code = 200
        if the_page.body is not None:
            answer._content = the_page.body.encode()
        elif the_page.shapeless:
            answer._content = json.dumps({"no": "results in this answer"}).encode()
        else:
            answer._content = json.dumps({"results": [{"hits": the_page.hits}]}).encode()
        return answer


def _reading(monkeypatch: pytest.MonkeyPatch, *pages: _Page) -> tuple[module.PluralsightETL, _Layer]:
    """An ETL of as many pages as ``pages``, read against a search layer that answers as they say, with no pause between two pages."""
    layer = _Layer(dict(enumerate(pages, 1)))
    monkeypatch.setattr(module.requests, "post", layer.post)
    monkeypatch.setattr(module.random, "uniform", lambda low, high: 0)
    return module.PluralsightETL(max_pages=len(pages)), layer


def _read(etl: module.PluralsightETL) -> list[dict]:
    return etl.extract()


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


def test_a_run_where_every_page_answers_leaves_no_file_and_says_the_address_of_no_ask(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A page that answers costs its ask alone: what is said per page and per course is said at DEBUG, the page number of each ask and the
    line that closes the run stay at INFO, and no line at INFO names the address of the layer, whose query carries the site's public
    search key. Nothing is written into the folder of the run: the file of the courses is written by the load, as before."""
    etl, layer = _reading(monkeypatch, _Page([_hit("alpha", "Alpha")]), _Page([_hit("beta", "Beta"), _hit("gamma", "Gamma")]))
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    courses = _read(etl)

    assert _titles(courses) == ["Alpha", "Beta", "Gamma"] and [ask["number"] for ask in layer.asks] == [1, 2]
    assert _files(etl) == []  # the reading writes nothing: the load writes the file, as before
    assert _said(etl, caplog, logging.INFO) == ["Asking the search layer for page 1", "Asking the search layer for page 2", "Extracted 3 courses total"]
    assert not [message for message in _said(etl, caplog, logging.INFO) if "algolia" in message.lower()]  # no line names the layer by its address
    said_at_debug = _said(etl, caplog, logging.DEBUG)
    for line in ("Extracting from page 1", "Extracting from page 2", "Found 1 hits on page 1", "Found 2 hits on page 2", "Found 1 courses on page 1", "Found 2 courses on page 2", "Successfully extracted course: Alpha", "Successfully extracted course: Beta", "Successfully extracted course: Gamma"):
        assert any(message.startswith(line) for message in said_at_debug)  # said per page and per course, at DEBUG


def test_an_ask_carries_the_page_s_own_query_with_one_budget_and_no_pause_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-511. The reading asks the layer for the page's own query, as the page itself builds it for ``?sort=new&page=N``: the replica of the
    newest first that the page's static HTML names, the page's own filter of its four kinds of content, twenty hits a page, the page
    counted as the layer counts it, from zero. One ask carries one budget of thirty seconds, measured from the layer's own answers, and
    no pause is made before the first ask: the pause of courtesy is made between two pages, as before.

    Until 2026-12-09 the reading waited, in a browser, for the course links of the page attached, with a budget of fifteen seconds: no
    course link is in the HTML the page answers any more, and none renders for a headless browser in thirty seconds of polling.
    """
    etl, layer = _reading(monkeypatch, _Page([_hit("alpha", "Alpha")]), _Page([_hit("beta", "Beta")]))
    pauses: list[float] = []
    monkeypatch.setattr(module.time, "sleep", pauses.append)

    assert _titles(_read(etl)) == ["Alpha", "Beta"]

    assert len(layer.asks) == 2  # one ask per page
    for number, ask in enumerate(layer.asks, 1):
        assert ask["url"] == ENDPOINT  # the one address the reading asks
        assert ask["timeout"] == BUDGET  # the whole budget, on every ask
        assert ask["params"] == {"x-algolia-application-id": module.ALGOLIA_APPLICATION_ID, "x-algolia-api-key": module.SEARCH_KEY, "x-algolia-agent": module.ALGOLIA_AGENT}
        assert ask["headers"]["User-Agent"] == SCRAPER_DEFAULT_USER_AGENT
        assert ask["headers"]["Content-Type"] == "text/plain"  # as the page's own client sends it
        first = ask["json"]["requests"][0]
        assert first["indexName"] == THE_INDEX  # the replica of the newest first
        assert first["filters"] == THE_FILTER  # the page's own filter
        assert first["hitsPerPage"] == HITS_PER_PAGE and first["page"] == number - 1  # twenty a page, counted from zero
        assert first["query"] == ""  # no words asked: the whole newest catalog, as the page's grid shows it
    assert pauses == [0]  # one pause, between the two pages: none before the first ask


def test_the_reading_keeps_the_courses_alone_of_what_the_filter_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The filter of the ask is the page's own, and it answers the four kinds of content of the catalog: the reading keeps the hits whose
    path is a course's, as the reading of the pages kept the links under ``/courses/`` and nothing else (T-511). The record of a course
    keeps the fields the hit spells: the authors for the instructor, the duration and the level as the layer spells them, and the URL
    built whole from the path."""
    etl, layer = _reading(monkeypatch, _Page([_hit("alpha", "Alpha"), _hit("a-path", "A path", path="/paths/a-path", pageType="Learning path"), _hit("a-lab", "A lab", path="/labs/a-lab", pageType="Lab")]))
    monkeypatch.setattr(module, "utc_now", lambda: FROZEN.replace(tzinfo=None))

    courses = _read(etl)

    assert len(layer.asks) == 1
    assert _titles(courses) == ["Alpha"]
    assert courses[0]["url"] == "https://www.pluralsight.com/courses/alpha"  # built whole from the path
    assert courses[0]["course_id"] == "alpha"  # read off the URL, as before
    assert courses[0]["instructor"] == "Someone"  # the authors of the hit
    assert courses[0]["duration"] == "1h 3m" and courses[0]["level"] == "Intermediate"  # as the layer spells them
    assert courses[0]["provider"] == "Pluralsight"
    assert courses[0]["scraped_at"] == "2026-12-06T17:05:00+00:00"  # a stamp of ours, with its zone


def test_an_ask_that_cannot_be_made_costs_that_page_alone(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """T-477. The ask of a page raises, and the reading says so at ERROR by the class of what failed — a line of the client names the
    address that was asked for, and the site's public search key travels in it — and asks the next page, as a page that failed always
    did. The page that failed is kept nowhere: an ask of the layer has no page to keep."""
    etl, layer = _reading(monkeypatch, _Page(ask_error=OUT_OF_REACH), _Page([_hit("beta", "Beta")]))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    courses = _read(etl)

    assert _titles(courses) == ["Beta"] and [ask["number"] for ask in layer.asks] == [1, 2]  # the next page is asked, as before
    assert _files(etl) == []
    assert _loud(etl, caplog) == [("ERROR", f"Error extracting page 1: {UNREACHABLE}")]


def test_an_answer_that_is_not_json_costs_that_page_alone(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The answer of a page is a text that is not JSON: the reading says it at ERROR by the class of the client's own decoder, which
    quotes no message, and asks the next page, as before."""
    etl, layer = _reading(monkeypatch, _Page(body=NOT_JSON), _Page([_hit("beta", "Beta")]))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Beta"] and len(layer.asks) == 2

    assert _loud(etl, caplog) == [("ERROR", f"Error extracting page 1: {NOT_FROM_JSON}")]


def test_an_answer_that_holds_no_results_costs_that_page_alone(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The answer of a page is JSON of another shape than the layer's: the reading says so at ERROR by the class and the message, which
    names the page and no address, and asks the next page, as before."""
    etl, layer = _reading(monkeypatch, _Page(shapeless=True), _Page([_hit("beta", "Beta")]))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Beta"] and len(layer.asks) == 2

    assert _loud(etl, caplog) == [("ERROR", "Error extracting page 1: ValueError: the answer of page 1 holds no results")]


def test_an_answer_of_another_kind_than_the_client_raises_costs_that_page_alone(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """An answer whose status is no answer of the layer: the ask says it at ERROR by the class and the status, which name no address,
    and the next page is asked, as before."""
    refused = requests.exceptions.HTTPError("503 Service Unavailable")
    refused.response = requests.Response()
    refused.response.status_code = 503  # what raise_for_status leaves: the answer attached, and the status with it
    etl, layer = _reading(monkeypatch, _Page(ask_error=refused), _Page([_hit("beta", "Beta")]))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Beta"] and len(layer.asks) == 2

    assert _loud(etl, caplog) == [("ERROR", "Error extracting page 1: HTTPError 503")]


def test_a_page_whose_answer_holds_no_course_says_the_counts_at_debug_and_keeps_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A page that answers with hits and no course among them — the paths, the labs and the certifications of the filter — and a page
    that answers with no hit at all are empty answers: the counts are said at DEBUG, nothing at WARNING or above, and nothing is kept
    in the folder of the run."""
    etl, layer = _reading(monkeypatch, _Page(), _Page([_hit("a-path", "A path", path="/paths/a-path", pageType="Learning path")]))
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    assert _read(etl) == [] and len(layer.asks) == 2

    assert _files(etl) == []
    said_at_debug = _said(etl, caplog, logging.DEBUG)
    for line in ("Found 0 hits on page 1", "Found 0 courses on page 1", "Found 1 hits on page 2", "Found 0 courses on page 2"):
        assert line in said_at_debug  # the counts of an empty answer, at DEBUG
    assert _loud(etl, caplog) == []


def test_a_hit_that_cannot_be_read_costs_itself_alone_and_is_said_at_debug(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A hit of a page whose course raises out of its reading: the hit costs itself alone, the line says it at DEBUG by the class, and
    the other hits of the page are read, as an element that failed always did."""
    etl, layer = _reading(monkeypatch, _Page([_hit("alpha", "Alpha"), _hit("beta", "Beta"), _hit("gamma", "Gamma")]))
    real = etl._course_from_hit
    reads = {"n": 0}

    def reading(hit: dict) -> dict | None:
        reads["n"] += 1
        if reads["n"] == 2:
            raise RuntimeError("the hit is not what the layer gives")
        return real(hit)

    monkeypatch.setattr(etl, "_course_from_hit", reading)
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)

    assert _titles(_read(etl)) == ["Alpha", "Gamma"] and len(layer.asks) == 1

    assert "Error reading hit 2 of page 1: RuntimeError: the hit is not what the layer gives" in _said(etl, caplog, logging.DEBUG)


def test_the_course_of_a_hit_whose_fields_cannot_be_read_is_said_at_warning_and_gives_no_course(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A hit of the layer has fields that raise when the reading of the course reads them: the reading says it at WARNING by the class,
    and the hit gives no course, as an element whose course could not be read always did."""
    etl = module.PluralsightETL(max_pages=1)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert etl._course_from_hit(_BadHit(ValueError("the path of the hit is not a text"))) is None

    assert _loud(etl, caplog) == [("WARNING", "Error extracting course from hit: ValueError: the path of the hit is not a text")]


def test_a_run_where_every_ask_fails_reads_nothing_and_writes_nothing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The layer is out of reach for every page: the reading says so page by page, extracts nothing, and writes nothing into the folder
    of the run — no page is kept any more, and the file of the run before is the load's to keep (T-496)."""
    etl, layer = _reading(monkeypatch, _Page(ask_error=OUT_OF_REACH), _Page(ask_error=OUT_OF_REACH))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    assert _read(etl) == [] and len(layer.asks) == 2  # both pages are asked for: a page that fails costs that page alone

    assert _files(etl) == []
    assert _loud(etl, caplog) == [("ERROR", f"Error extracting page {page}: {UNREACHABLE}") for page in (1, 2)]
