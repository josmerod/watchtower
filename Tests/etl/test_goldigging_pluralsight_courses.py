"""The Pluralsight courses ETL: the stamp it writes names its zone, and its merge and its order read a stamp as an instant (T-409).

Nothing here opens a browser: no page is asked for. ``extract`` answers the raw courses that the extractor builds from an
element, and the run goes on from there: the model, the merge with the file of the run before, the file, the order.

A course of the previous file that the run did not read again is written as it came, zone or not: this file keeps the stamps
without a zone of those courses until they are read again.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.config.settings import get_settings
from src.etl.goldigging import goldigging_pluralsight_courses as module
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
