"""The readers that compare or sort a stamp of ours read from a file read it the same with its zone and without it (T-409).

A state file and the file of a run before hold the stamps of many runs: those of before the zone was added were written without one,
those of today name it. Each reader here takes the three texts of one instant for that instant, and sorts a stamp of before next to
one of today, where a naive value next to an aware one would be refused. A stamp written without its zone a half hour after
midnight UTC belongs to the new day: on a machine that is not on UTC it would be read as the evening before.

Nothing is asked of a site and nothing is read under ``data/``: every file is written under ``tmp_path``.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.etl.games import games_tracker_common as trackers
from src.etl.github import trendshift_etl as trendshift
from src.etl.goldigging import goldigging_youtube_posts as youtube
from src.etl.price_watch import state
from src.etl.skills_mcp import common as skills
from src.etl.stl import common as stl
from Tests.etl.clocks import madrid_clock, utc_clock

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # what the clocks read: 18:05 in Madrid in December
CLOCKS = [madrid_clock, utc_clock]
CLOCK_IDS = ["under Madrid's clock", "under UTC's clock"]

ZONED = "2026-12-06T17:05:00+00:00"  # the clock, as a stamp of ours is written
BARE = "2026-12-06T17:05:00"  # the same instant, as the files of before were written: the naive clock through str
FROM_MADRID = "2026-12-06T18:05:00+01:00"  # the same instant again, named from another zone
FROM_MADRID_MOMENT = datetime.fromisoformat(FROM_MADRID)
AFTER_MIDNIGHT = "2026-12-07T00:30:00"  # written without its zone, a half hour after midnight UTC

# ``(the stamp of the last reading, a clock of the same UTC day)``: the reading is of today.
READINGS = [
    pytest.param(ZONED, datetime(2026, 12, 6, 23, 45, tzinfo=UTC), id="with +00:00"),
    pytest.param(BARE, datetime(2026, 12, 6, 23, 45, tzinfo=UTC), id="without a zone"),
    pytest.param(FROM_MADRID, datetime(2026, 12, 6, 23, 45, tzinfo=UTC), id="with +01:00"),
    pytest.param(AFTER_MIDNIGHT, datetime(2026, 12, 7, 12, 0, tzinfo=UTC), id="after midnight UTC, without a zone"),
]

THEME = "zz-stamps"  # a theme that is not a main one: it is fetched once a UTC day


def _json(path: Path, records: list[dict]) -> Path:
    path.write_text(json.dumps(records), encoding="utf-8")
    return path


# --- Price watch: when every platform was last read -------------------------------------------------------------------


@pytest.mark.parametrize("stamp, same_day", READINGS)
def test_price_watch_reads_the_last_reading_of_a_platform_at_its_instant(stamp: str, same_day: datetime) -> None:
    """``is_due`` compares the UTC day of the stamp with the UTC day of the clock: a reading of today leaves the platform alone and
    one of yesterday reads it, whatever way the stamp is written and whatever way the clock comes."""
    assert state.is_due("amazon", stamp, same_day) is False
    assert state.is_due("amazon", stamp, same_day + timedelta(days=1)) is True
    assert state.is_due("amazon", stamp, same_day.replace(tzinfo=None)) is False  # a clock without its zone is UTC too


def test_price_watch_reads_a_state_file_that_keeps_the_readings_of_before_next_to_those_of_today(tmp_path: Path) -> None:
    """Mixed: the platform read yesterday, without its zone, is due; the ones read today are not, with their zone and without."""
    path = tmp_path / "etl_state.json"  # the state file is a flat dictionary, not a list
    path.write_text(json.dumps({"mx/amazon": "2026-12-05T17:05:00", "mx/steam": ZONED, "mx/fanatical": BARE, "mx/chollometro": ZONED}), encoding="utf-8")

    readings = state.read_state(path)
    due = {key: state.is_due(key.split("/", 1)[1], stamp, datetime(2026, 12, 6, 18, 0, tzinfo=UTC)) for key, stamp in readings.items()}

    assert due == {"mx/amazon": True, "mx/steam": False, "mx/fanatical": False, "mx/chollometro": True}


@pytest.mark.parametrize("clock", [FROZEN.replace(tzinfo=None), FROZEN, FROM_MADRID_MOMENT], ids=["without its zone", "in UTC", "in Madrid's zone"])
def test_price_watch_dates_a_reading_with_its_zone_whatever_way_the_clock_comes(clock: datetime) -> None:
    assert state.record({}, "mx", "amazon", clock) == {"mx/amazon": ZONED}


# --- YouTube posts: when every theme was last fetched -----------------------------------------------------------------


@pytest.mark.parametrize("stamp, same_day", READINGS)
def test_youtube_dates_the_last_fetch_of_a_theme_at_its_instant(stamp: str, same_day: datetime) -> None:
    """``theme_is_due`` compares the UTC day of the stamp with the UTC day of the run: a theme fetched today is left alone and one
    fetched yesterday is fetched again, whatever way the stamp is written and whatever way the clock comes."""
    assert youtube.theme_is_due(THEME, {THEME: stamp}, same_day) is False
    assert youtube.theme_is_due(THEME, {THEME: stamp}, same_day + timedelta(days=1)) is True
    assert youtube.theme_is_due(THEME, {THEME: stamp}, same_day.replace(tzinfo=None)) is False  # a clock without its zone is UTC too


def test_youtube_orders_the_themes_of_a_mixed_state_by_their_last_fetch_and_dates_a_new_one_with_its_zone(tmp_path: Path) -> None:
    """Mixed: the theme fetched last is the one whose stamp was written without its zone; the longest waiting goes first. A fetch
    recorded today is dated with its zone, next to the stamp of before."""
    path = tmp_path / "etl_state.json"
    mixed = youtube.record_fetch({"zz-bare": "2026-12-05T22:00:00", "zz-zoned": "2026-12-05T10:00:00+00:00"}, THEME, datetime(2026, 12, 6, 17, 5, tzinfo=UTC))
    youtube.write_fetch_state(path, mixed)

    read = youtube.read_fetch_state(path)
    assert read == {"zz-bare": "2026-12-05T22:00:00", "zz-zoned": "2026-12-05T10:00:00+00:00", THEME: "2026-12-06T17:05:00+00:00"}
    assert youtube.run_order(["zz-zoned", THEME, "zz-bare", "zz-never"], read) == ["zz-never", "zz-zoned", "zz-bare", THEME]
    evening = datetime(2026, 12, 6, 23, 45, tzinfo=UTC)
    assert [youtube.theme_is_due(theme, read, evening) for theme in ("zz-zoned", "zz-bare", THEME, "zz-never")] == [True, True, False, True]


# --- First seen, kept from the previous files: trendshift, skills and MCPs, STL ------------------------------------------------


FIRST_SEEN = [
    pytest.param(trendshift.load_first_seen, "full_name", id="trendshift"),
    pytest.param(skills.load_first_seen, "url", id="skills and MCPs"),
    pytest.param(stl.load_first_seen, "url", id="STL"),
]


@pytest.mark.parametrize("reader, key", FIRST_SEEN)
def test_the_oldest_sighting_is_kept_whatever_way_the_previous_files_wrote_it(tmp_path: Path, reader, key: str) -> None:
    """One item on two files: the file of before dates it without its zone, the one of today with it. The older sighting is the one
    at the earlier instant, whichever file is read first, and a stamp without its zone is UTC."""
    before = _json(tmp_path / "before_latest.json", [{key: "a/one", "first_seen": "2026-11-20T08:30:00"}, {key: "a/two", "first_seen": "2026-11-21T08:30:00"}])
    today = _json(tmp_path / "today_latest.json", [{key: "a/one", "first_seen": "2026-11-27T08:30:00+00:00"}, {key: "a/three", "first_seen": "2026-11-19T08:30:00Z"}])
    expected = {"a/one": datetime(2026, 11, 20, 8, 30, tzinfo=UTC), "a/two": datetime(2026, 11, 21, 8, 30, tzinfo=UTC), "a/three": datetime(2026, 11, 19, 8, 30, tzinfo=UTC)}

    assert reader([before, today]) == expected
    assert reader([today, before]) == expected


@pytest.mark.parametrize("reader, key", FIRST_SEEN)
def test_one_file_can_hold_the_sightings_of_before_next_to_those_of_today(tmp_path: Path, reader, key: str) -> None:
    """A file that was written again since the zone came holds both kinds in one list; the oldest of them is kept."""
    both = _json(tmp_path / "latest.json", [{key: "a/one", "first_seen": "2026-12-05T22:00:00"}, {key: "a/one", "first_seen": "2026-12-05T10:00:00+00:00"}, {key: "a/two", "first_seen": "2026-12-05T09:00:00Z"}])

    stamps = reader([both])

    assert stamps == {"a/one": datetime(2026, 12, 5, 10, 0, tzinfo=UTC), "a/two": datetime(2026, 12, 5, 9, 0, tzinfo=UTC)}


# --- The keyed trackers of games: what a run keeps and what it writes again -----------------------------------------------


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_a_keyed_tracker_dates_the_run_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    monkeypatch.setattr(trackers, "datetime", clock(FROZEN))

    assert trackers.utc_now_iso() == ZONED
    assert trackers.utc_now_iso(FROZEN.replace(tzinfo=None)) == ZONED  # a clock without its zone is UTC too


def test_a_keyed_tracker_keeps_the_first_detection_of_a_known_record_as_the_file_wrote_it_and_dates_the_last_sighting() -> None:
    """Measured and left. ``stamp_records`` copies ``first_detected_at`` of a record the previous file already holds as the text it
    finds, without reading it: a record first seen before the zone came keeps its stamp without one until it leaves the file, next
    to the stamps of today. ``last_seen_at`` is the clock of every run, and names its zone."""
    previous = [{"deal_id": "bare", "first_detected_at": "2026-11-01T00:00:00"}, {"deal_id": "zoned", "first_detected_at": "2026-11-02T00:00:00+00:00"}]
    fresh = [{"deal_id": "bare", "title": "A"}, {"deal_id": "zoned", "title": "B"}, {"deal_id": "new", "title": "C"}]

    stamped = trackers.stamp_records([dict(row) for row in fresh], "deal_id", previous, ZONED)

    assert [(row["deal_id"], row["first_detected_at"], row["last_seen_at"]) for row in stamped] == [("bare", "2026-11-01T00:00:00", ZONED), ("zoned", "2026-11-02T00:00:00+00:00", ZONED), ("new", ZONED, ZONED)]
