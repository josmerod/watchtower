"""The date readers that stay read a stamp of ours the same with Z, with an offset and without a zone (T-460).

The guard of the date readers (T-428, ``Tests/unit/test_stamp_readers.py``) enters every line that reads a date by hand. T-460 read
the entries of the ETL packages: a line that stays reads no stamp of ours (``SOURCE:``), or reads one and is right for every shape
the file can hold (``OURS:``). Each test here pins one line of the second kind on the three texts of one instant, through the
function of its module: a stamp written with ``Z``, one written with another offset, and one written without a zone, which is UTC.
Where the module compares the stamps of a file side by side, a second test hands it the three shapes at once.

Nothing is asked of a site and nothing is read under ``data/``: every file is written under ``tmp_path``.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.etl.skills_mcp import common as skills
from src.etl.stl import common as stl

INSTANT = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # 18:05 in Madrid in December
# One instant as the files of Watchtower say it: with Z, with an offset, and without a zone (UTC, as the files carried it before).
SHAPES = [
    pytest.param("2026-12-06T17:05:00Z", id="with Z"),
    pytest.param("2026-12-06T18:05:00+01:00", id="with +01:00"),
    pytest.param("2026-12-06T17:05:00", id="without a zone"),
]


# --- STL: the first sighting of a model, kept from the previous files -------------------------------------------------


@pytest.mark.parametrize("text", SHAPES)
def test_stl_reads_the_first_sighting_at_its_instant(text: str) -> None:
    """``as_datetime`` answers an aware moment, and a value without its zone is taken as UTC (T-460)."""
    assert stl.as_datetime(text) == INSTANT


def test_stl_keeps_the_oldest_sighting_of_a_file_that_says_one_instant_three_ways(tmp_path: Path) -> None:
    path = tmp_path / "printables_popular_latest.json"
    rows = [{"url": "a/one", "first_seen": "2026-11-21T08:30:00"}, {"url": "a/one", "first_seen": "2026-11-20T09:30:00+01:00"}, {"url": "a/one", "first_seen": "2026-11-20T08:30:00Z"}]
    path.write_text(json.dumps(rows), encoding="utf-8")

    assert stl.load_first_seen([path]) == {"a/one": datetime(2026, 11, 20, 8, 30, tzinfo=UTC)}


# --- Skills & MCPs: the first sighting of an item, kept from the previous files --------------------------------------

ONE = "https://example.invalid/one"  # a test address: the domain is never asked


@pytest.mark.parametrize("text", SHAPES)
def test_skills_mcp_reads_the_first_sighting_at_its_instant(text: str) -> None:
    """``datetime_or_none`` answers an aware moment, and a value without its zone is taken as UTC (T-460)."""
    assert skills.datetime_or_none(text) == INSTANT


def test_skills_mcp_keeps_the_oldest_sighting_of_a_file_that_says_one_instant_three_ways(tmp_path: Path) -> None:
    path = tmp_path / "registry_top_latest.json"
    rows = [{"url": ONE, "first_seen": "2026-11-21T08:30:00"}, {"url": ONE, "first_seen": "2026-11-20T09:30:00+01:00"}, {"url": ONE, "first_seen": "2026-11-20T08:30:00Z"}]
    path.write_text(json.dumps(rows), encoding="utf-8")

    assert skills.load_first_seen([path]) == {ONE: datetime(2026, 11, 20, 8, 30, tzinfo=UTC)}
