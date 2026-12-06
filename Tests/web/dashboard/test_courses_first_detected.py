"""FIRST DETECTED is shown in Madrid time (T-185).

The cloud course ETLs stamp ``first_detected_at`` in UTC. The loaders used to drop the zone without moving the
hour: a course found at 13:20 CET read 12:20, and one found after 23:00 CET got the day before. Fixtures only:
the loaders read a file written under tmp_path, never data/.
"""

import json

import pandas as pd
import pytest

from src.web.dashboard.components import courses_tab

# Late in UTC, already the next day in Spain (winter time, UTC+1).
LATE = "2026-11-26T23:30:00+00:00"
MIDDAY = "2026-11-27T12:20:00+00:00"


def _catalog(*stamps):
    return pd.DataFrame({"title": [f"Course {index}" for index in range(len(stamps))], "url": "https://example.invalid/course", "first_detected_at": list(stamps)})


def test_gcp_shows_the_madrid_hour_and_day():
    frame = courses_tab._sort_by_first_detected(_catalog(LATE, MIDDAY), with_time=True)

    assert frame["title"].tolist() == ["Course 1", "Course 0"]  # newest first
    assert frame["detected_str"].tolist() == ["2026-11-27 13:20", "2026-11-27 00:30"]


def test_the_day_only_catalogs_give_the_madrid_day():
    frame = courses_tab._sort_by_first_detected(_catalog("2026-11-26T22:30:00+00:00", LATE))

    assert frame["detected_str"].tolist() == ["2026-11-27", "2026-11-26"]


def test_summer_time_is_two_hours_ahead():
    frame = courses_tab._sort_by_first_detected(_catalog("2026-07-26T23:30:00+00:00"), with_time=True)

    assert frame["detected_str"].tolist() == ["2026-07-27 01:30"]


def test_a_stamp_without_a_zone_is_read_as_utc():
    """The loaders used to raise on it, which left the subtab without a table."""
    frame = courses_tab._sort_by_first_detected(_catalog("2026-11-26T23:30:00"), with_time=True)

    assert frame["detected_str"].tolist() == ["2026-11-27 00:30"]


def test_a_catalog_without_stamps_says_so():
    frame = courses_tab._sort_by_first_detected(pd.DataFrame({"title": ["Course 0"]}))

    assert frame["detected_str"].tolist() == ["N/A"]


@pytest.mark.parametrize(
    ("loader", "path_name", "key", "expected"),
    [
        (courses_tab.load_ms_applied_skills_data, "MS_APPLIED_SKILLS_DATA_PATH", "ms_skills", ["2026-11-27", "2026-11-27"]),
        (courses_tab.load_aws_skill_builder_data, "AWS_SKILL_BUILDER_DATA_PATH", "aws_skills", ["2026-11-27", "2026-11-27"]),
        (courses_tab.load_gcp_skills_boost_data, "GCP_SKILLS_BOOST_DATA_PATH", "gcp_skills", ["2026-11-27 13:20", "2026-11-27 00:30"]),
    ],
)
def test_each_cloud_loader_shows_the_madrid_time(monkeypatch: pytest.MonkeyPatch, tmp_path, loader, path_name, key, expected) -> None:
    """What the three loaders hand to their tables, from a file shaped like the ETL's output."""
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps([{"title": "Found late", "url": "https://example.invalid/1", "first_detected_at": LATE}, {"title": "Found at midday", "url": "https://example.invalid/2", "first_detected_at": MIDDAY}]), encoding="utf-8")
    monkeypatch.setattr(courses_tab, path_name, str(path))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    loader()

    assert courses_tab.ALL_COURSES_DATA[key]["title"].tolist() == ["Found at midday", "Found late"]
    assert courses_tab.ALL_COURSES_DATA[key]["detected_str"].tolist() == expected


# --- One column, three ways (T-409) --------------------------------------------------------------------------
# From T-409 on a file mixes the rows a run kept from the one before, written without their zone, with the rows it rebuilt
# through a model, written with it: aws_skill_builder_etl.py keeps the rows it does not read again. The shapes differ too,
# because ``isoformat()`` writes the fraction of a second only when it is not zero, and a source may say ``Z``. pandas 3
# takes ONE format from the first value of a column when none is given, so the rest of a mixed column raised.
#
# The same five instants, each column saying them its way: the 28th at 12:20 UTC, the 27th at 12:20, the 26th at 23:30 and
# a fraction, the 25th at nine, and a row without a stamp.
COLUMNS = {
    "all with a zone": ["2026-11-26T23:30:00.123456+00:00", "2026-11-27T12:20:00+00:00", "2026-11-28T12:20:00Z", "2026-11-25T09:00:00+00:00", None],
    "all without": ["2026-11-26T23:30:00.123456", "2026-11-27T12:20:00", "2026-11-28T12:20:00", "2026-11-25T09:00:00", None],
    "MIXED": ["2026-11-26T23:30:00.123456", "2026-11-27T12:20:00+00:00", "2026-11-28T12:20:00Z", "2026-11-25T09:00:00", None],
}
COLUMN_IDS = list(COLUMNS)
ORDER = ["Course 2", "Course 1", "Course 0", "Course 3", "Course 4"]  # newest first, the row without a stamp last
DAYS = ["2026-11-28", "2026-11-27", "2026-11-27", "2026-11-25", "N/A"]  # the day in Madrid
HOURS = ["2026-11-28 13:20", "2026-11-27 13:20", "2026-11-27 00:30", "2026-11-25 10:00", "N/A"]
CLOUD_LOADERS = [
    (courses_tab.load_ms_applied_skills_data, "MS_APPLIED_SKILLS_DATA_PATH", "ms_skills", DAYS),
    (courses_tab.load_aws_skill_builder_data, "AWS_SKILL_BUILDER_DATA_PATH", "aws_skills", DAYS),
    (courses_tab.load_gcp_skills_boost_data, "GCP_SKILLS_BOOST_DATA_PATH", "gcp_skills", HOURS),
]


def _catalog_file(tmp_path, name, stamps):
    path = tmp_path / name
    path.write_text(json.dumps([{"title": f"Course {index}", "url": f"https://example.invalid/{index}", "first_detected_at": stamp} for index, stamp in enumerate(stamps)]), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("with_time", [False, True], ids=["the day", "the day and the hour"])
@pytest.mark.parametrize("column", COLUMNS.values(), ids=COLUMN_IDS)
def test_a_column_is_ordered_by_the_instant_whichever_way_its_stamps_say_it(column, with_time):
    frame = courses_tab._sort_by_first_detected(_catalog(*column), with_time=with_time)

    assert frame["title"].tolist() == ORDER
    assert frame["detected_str"].fillna("N/A").tolist() == (HOURS if with_time else DAYS)


@pytest.mark.parametrize("column", COLUMNS.values(), ids=COLUMN_IDS)
@pytest.mark.parametrize(("loader", "path_name", "key", "expected"), CLOUD_LOADERS, ids=["MS", "AWS", "GCP"])
def test_each_cloud_loader_reads_a_file_whichever_way_its_rows_say_their_stamps(monkeypatch, tmp_path, loader, path_name, key, expected, column) -> None:
    """Through ``pd.read_json``: it converts a column of one kind itself, and hands a mixed one over as text."""
    monkeypatch.setattr(courses_tab, path_name, _catalog_file(tmp_path, "catalog.json", column))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    loader()

    assert courses_tab.ALL_COURSES_DATA[key]["title"].tolist() == ORDER
    assert courses_tab.ALL_COURSES_DATA[key]["detected_str"].tolist() == expected


def test_the_whole_catalog_loads_when_a_file_mixes_both_kinds(monkeypatch, tmp_path):
    """What the first render of the tab does. A cloud catalog that raised left the two after it out of the catalog, and
    the render raised again on every visit."""
    nowhere = str(tmp_path / "none.json")
    monkeypatch.setattr(courses_tab, "COURSERA_DATA_PATHS", [nowhere])
    for name in ("COURSERA_DATA_PATH", "UDEMY_DATA_PATH", "LINKEDIN_LEARNING_DATA_PATH", "MS_APPLIED_SKILLS_DATA_PATH"):
        monkeypatch.setattr(courses_tab, name, nowhere)
    monkeypatch.setattr(courses_tab, "AWS_SKILL_BUILDER_DATA_PATH", _catalog_file(tmp_path, "aws.json", COLUMNS["MIXED"]))
    monkeypatch.setattr(courses_tab, "GCP_SKILLS_BOOST_DATA_PATH", _catalog_file(tmp_path, "gcp.json", COLUMNS["all without"]))
    monkeypatch.setattr(courses_tab, "ALL_COURSES_DATA", {})
    monkeypatch.setattr(courses_tab, "COURSES_DATA_LOADED", {})

    courses_tab.load_all_courses_data()

    assert courses_tab.COURSES_DATA_LOADED == dict.fromkeys(("coursera", "udemy", "linkedin_learning", "ms_skills", "aws_skills", "gcp_skills"), True)
    assert courses_tab.ALL_COURSES_DATA["aws_skills"]["title"].tolist() == ORDER
    assert courses_tab.ALL_COURSES_DATA["gcp_skills"]["title"].tolist() == ORDER
