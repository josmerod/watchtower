"""The course deduplication utility (``src/utils/course_deduplication.py``).

Its only caller is the Coursera catalog scraper, which merges each run's scrape into the catalog it keeps: the copy of a course
it has already seen must give way to the fresh one, or the course never updates. Until 2026-12-05 the opposite happened.
"""

import json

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


def test_a_course_without_a_stamp_loses_against_a_dated_one():
    unstamped = {"url": URL, "title": "No stamp"}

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
