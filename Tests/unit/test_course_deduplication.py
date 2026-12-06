"""The course deduplication utility (``src/utils/course_deduplication.py``).

Its only caller is the Coursera catalog scraper, which merges each run's scrape into the catalog it keeps: the copy of a course
it has already seen must give way to the fresh one, or the course never updates. Until 2026-12-05 the opposite happened. Since
a stamp names its zone (T-409) the catalog holds stamps of both kinds, and the newest copy is the newest instant.
"""

import json

import pytest

from src.etl.goldigging.goldigging_coursera_courses import CourseraScraper
from src.utils.course_deduplication import deduplicate_courses

URL = "https://www.classcentral.com/course/a"
OLD = {"url": URL, "title": "An old title", "scraped_at": "2026-01-01T00:00:00"}
NEW = {"url": URL.upper(), "title": "A new title", "scraped_at": "2026-12-05T10:00:00"}  # the key is compared without case


def test_the_newer_copy_of_a_course_is_kept_when_asked_for():
    kept, removed = deduplicate_courses([OLD, NEW], key_field="url", prefer_newer=True)

    assert [course["title"] for course in kept] == ["A new title"] and removed == 1


def test_the_order_of_the_list_does_not_decide_which_copy_is_kept():
    for given in ([OLD, NEW], [NEW, OLD]):
        kept, _removed = deduplicate_courses(given, key_field="url", prefer_newer=True)

        assert [course["title"] for course in kept] == ["A new title"]


# What a catalog holds since a stamp names its zone (T-409): the courses of the runs before, dated without it, next to those
# written through ``utc_stamp()``. On the same day the order of the TEXTS is not the order of the instants: ``T`` sorts after
# a space whatever the hour.
LATE_AS_BEFORE = "2026-12-06 23:00:00.000000"  # the late copy, as ``str`` of a datetime without its zone writes it
EARLY_AS_TODAY = "2026-12-06T01:00:00+00:00"  # the early copy, as a stamp of ours names its zone
COPIES = {LATE_AS_BEFORE: "A new title", EARLY_AS_TODAY: "An old title"}  # the stamp of each copy, and its title


@pytest.mark.parametrize("given", [(LATE_AS_BEFORE, EARLY_AS_TODAY), (EARLY_AS_TODAY, LATE_AS_BEFORE)], ids=["late copy first", "early copy first"])
def test_the_newest_copy_is_the_newest_instant_whatever_way_the_two_stamps_are_written(given):
    """Two copies of one course on the same day, each written the way its own run wrote a stamp: the late copy is kept, whichever comes first.
    Sorted by their texts the early one won, and the course would have gone on showing the copy of before."""
    assert EARLY_AS_TODAY > LATE_AS_BEFORE  # by their texts, the early copy is the "newest"

    kept, removed = deduplicate_courses([{"url": URL, "title": COPIES[stamp], "scraped_at": stamp} for stamp in given], key_field="url", prefer_newer=True)

    assert [course["title"] for course in kept] == ["A new title"] and removed == 1


@pytest.mark.parametrize("stamp", [None, "", "not a date"], ids=["without a stamp", "an empty stamp", "a stamp that names no moment"])
def test_a_course_whose_stamp_names_no_moment_loses_against_a_dated_one(stamp):
    """It sorts last, as a course without a stamp always did. Sorted by text, ``not a date`` came after any date and won."""
    unstamped = {"url": URL, "title": "No stamp"}
    if stamp is not None:
        unstamped["scraped_at"] = stamp

    kept, removed = deduplicate_courses([unstamped, OLD], key_field="url", prefer_newer=True)

    assert [course["title"] for course in kept] == ["An old title"] and removed == 1


def test_without_a_preference_the_first_copy_given_is_kept():
    kept_first, removed_first = deduplicate_courses([OLD, NEW], key_field="url", prefer_newer=False)
    kept_other, removed_other = deduplicate_courses([NEW, OLD], key_field="url", prefer_newer=False)

    assert [course["title"] for course in kept_first] == ["An old title"] and removed_first == 1
    assert [course["title"] for course in kept_other] == ["A new title"] and removed_other == 1


def test_courses_that_are_not_duplicates_are_all_kept_in_the_order_given():
    other = {"url": "https://www.classcentral.com/course/b", "title": "Another course", "scraped_at": "2026-06-01T00:00:00"}

    kept, removed = deduplicate_courses([other, OLD, NEW], key_field="url", prefer_newer=True)

    assert removed == 1 and sorted(course["title"] for course in kept) == ["A new title", "Another course"]


def test_the_coursera_catalog_takes_the_fresh_copy_of_a_course_it_sees_again(tmp_path):
    """What production showed on 2026-12-05: the catalog is rewritten every cycle, and no course carried a stamp later than
    2026-09-27, because the copy kept was always the one already there."""
    scraper = CourseraScraper.__new__(CourseraScraper)  # only the three paths save_courses() reads: no folder of the project is touched
    scraper.output_dir = str(tmp_path)
    scraper.courses_file = str(tmp_path / "coursera_courses.json")
    scraper.last_run_file = str(tmp_path / "last_run_info.json")
    unseen = {"url": "https://www.classcentral.com/course/c", "title": "A course seen for the first time", "scraped_at": "2026-12-05T10:07:49"}
    tmp_path.joinpath("coursera_courses.json").write_text(json.dumps([OLD]), encoding="utf-8")

    scraper.save_courses([NEW, unseen])

    catalog = json.loads(tmp_path.joinpath("coursera_courses.json").read_text(encoding="utf-8"))
    by_url = {course["url"].upper(): course for course in catalog}
    assert by_url[URL.upper()]["title"] == "A new title" and by_url[URL.upper()]["scraped_at"] == "2026-12-05T10:00:00"
    assert len(catalog) == 2 and by_url[unseen["url"].upper()] == unseen
    info = json.loads(tmp_path.joinpath("last_run_info.json").read_text(encoding="utf-8"))
    assert (info["courses_count"], info["new_courses_added"], info["duplicates_removed"]) == (2, 2, 1)
