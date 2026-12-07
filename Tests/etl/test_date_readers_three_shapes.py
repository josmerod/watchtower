"""The date readers that stay read a stamp of ours the same with Z, with an offset and without a zone (T-460).

The guard of the date readers (T-428, ``Tests/unit/test_stamp_readers.py``) enters every line that reads a date by hand. T-460 read
the entries of the ETL packages: a line that stays reads no stamp of ours (``SOURCE:``), or reads one and is right for every shape
the file can hold (``OURS:``). Each test here pins one line of the second kind on the three texts of one instant, through the
function of its module: a stamp written with ``Z``, one written with another offset, and one written without a zone, which is UTC.
Where the module compares the stamps of a file side by side, a second test hands it the three shapes at once.

Nothing is asked of a site and nothing is read under ``data/``: every file is written under ``tmp_path``.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.config.settings import get_settings
from src.etl.arxiv import hf_daily_papers_etl as hf
from src.etl.courses import aws_skill_builder_etl as aws
from src.etl.courses import gcp_skills_boost_etl as gcp
from src.etl.courses.ms_applied_skills_etl import MsAppliedSkillsETL
from src.etl.github import trendshift_etl as trendshift
from src.etl.goldigging import goldigging_youtube_posts as youtube
from src.etl.news.valencia_events import dates as events
from src.etl.news.valencia_events import normalise
from src.etl.news.valencia_events import stamps as detections
from src.etl.opensource import opensource_projects_etl as opensource
from src.etl.opensource.opensource_projects_etl import OpenSourceProjectsETL
from src.etl.price_watch import state
from src.etl.skills_mcp import common as skills
from src.etl.stl import common as stl
from src.models.course import AwsSkillBuilderModel

INSTANT = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # 18:05 in Madrid in December
# One instant as the files of Watchtower say it: with Z, with an offset, and without a zone (UTC, as the files carried it before).
ZONED, OFFSET, BARE = "2026-12-06T17:05:00Z", "2026-12-06T18:05:00+01:00", "2026-12-06T17:05:00"
SHAPES = [pytest.param(ZONED, id="with Z"), pytest.param(OFFSET, id="with +01:00"), pytest.param(BARE, id="without a zone")]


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


# --- Price watch: when a platform was last read, kept in the state file ---------------------------------------------------

# One reading, half past midnight in Madrid, which is the evening before in UTC: the three shapes of one instant again.
BEFORE_MIDNIGHT = [pytest.param("2026-12-05T23:30:00Z", id="with Z"), pytest.param("2026-12-06T00:30:00+01:00", id="with +01:00"), pytest.param("2026-12-05T23:30:00", id="without a zone")]
AFTER_MIDNIGHT = datetime(2026, 12, 6, 0, 15, tzinfo=UTC)  # a quarter past midnight in Madrid, on the 5th still in UTC
SAME_UTC_DAY = datetime(2026, 12, 5, 23, 45, tzinfo=UTC)


@pytest.mark.parametrize("text", SHAPES)
def test_price_watch_reads_the_last_reading_at_its_instant(text: str) -> None:
    """``_parse`` answers an aware moment in UTC, whichever way the state file says it (T-460)."""
    assert state._parse(text) == INSTANT


@pytest.mark.parametrize("text", BEFORE_MIDNIGHT)
def test_price_watch_counts_the_day_of_a_reading_in_utc(text: str) -> None:
    """A platform read before midnight of Madrid is read again by the first run after it: its day was the one before in UTC."""
    assert state.is_due("steam", text, AFTER_MIDNIGHT) is True
    assert state.is_due("steam", text, SAME_UTC_DAY) is False  # the same UTC day: not due


# --- Open source: when GitHub was last asked about a repository, kept in the file ------------------------------------

NAIVE = INSTANT.replace(tzinfo=None)  # the clock of this module: UTC without its zone


@pytest.mark.parametrize("text", SHAPES)
def test_opensource_reads_the_last_check_at_its_instant(text: str) -> None:
    """``_naive_utc_text`` answers the clock of the module, whichever way the file says the stamp (T-460)."""
    assert opensource._naive_utc_text(text) == NAIVE


@pytest.mark.parametrize("text", SHAPES)
def test_opensource_asks_github_again_a_week_after_the_last_check_however_it_was_written(text: str) -> None:
    """A stamp read with its zone next to the naive clock of the module would raise; a week less a second is not yet."""
    record = {"published_at": "2026-12-05T02:00:00", "github_checked_at": text}

    assert opensource._github_due(record, NAIVE + timedelta(days=7, seconds=-1)) is False
    assert opensource._github_due(record, NAIVE + timedelta(days=7)) is True


def test_opensource_finds_the_newest_stored_post_whatever_way_the_file_wrote_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dates of a file are compared side by side: three records that say one instant three ways give one boundary."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))  # BaseETL resolves every path from the cached settings
    etl = OpenSourceProjectsETL(max_retries=0)
    stored = {f"key{index}": {"published_at": text} for index, text in enumerate((ZONED, OFFSET, BARE))}
    feed_items = [{"published_at": "2026-12-01T00:00:00Z"}]

    assert etl._boundaries(stored, feed_items) == (NAIVE, datetime(2026, 12, 1))


# --- Trendshift: the first sighting of a repository, kept from the previous files ----------------------------------


@pytest.mark.parametrize("text", SHAPES)
def test_trendshift_reads_the_first_sighting_at_its_instant(text: str) -> None:
    """``_datetime_or_none`` answers an aware moment, and a value without its zone is taken as UTC (T-460)."""
    assert trendshift._datetime_or_none(text) == INSTANT


def test_trendshift_keeps_the_oldest_sighting_of_a_file_that_says_one_instant_three_ways(tmp_path: Path) -> None:
    path = tmp_path / "trendshift_daily_latest.json"
    rows = [{"full_name": "one/repo", "first_seen": "2026-11-21T08:30:00"}, {"full_name": "one/repo", "first_seen": "2026-11-20T09:30:00+01:00"}, {"full_name": "one/repo", "first_seen": "2026-11-20T08:30:00Z"}]
    path.write_text(json.dumps(rows), encoding="utf-8")

    assert trendshift.load_first_seen([path]) == {"one/repo": datetime(2026, 11, 20, 8, 30, tzinfo=UTC)}


# --- arXiv: when the citations of a paper were last checked, kept in the cache ---------------------------------------


@pytest.mark.parametrize("text", SHAPES)
def test_hf_daily_papers_reads_the_last_check_at_its_instant(text: str) -> None:
    """``_cache_entry_is_fresh`` counts from the instant of the stamp, whichever way the cache says it (T-460)."""
    entry = {"citation_count": 5, "checked_at": text}
    week_less_a_second = INSTANT.timestamp() + hf.CITATION_CACHE_TTL_SECONDS - 1

    assert hf._cache_entry_is_fresh(entry, INSTANT.timestamp()) is True
    assert hf._cache_entry_is_fresh(entry, week_less_a_second) is True
    assert hf._cache_entry_is_fresh(entry, week_less_a_second + 1) is False  # the cache lives seven days


# --- Courses: when a course was first detected, kept from the previous file ----------------------------------------

COURSE = "https://example.invalid/course/one"  # a test address: the domain is never asked
NEW_COURSE = "https://example.invalid/course/new"
DETECTED_AGAIN = "2026-12-06T17:05:00+00:00"  # the instant of the shapes, as a model writes it


def _file_of_the_run_before(tmp_path: Path, name: str, *rows: dict) -> None:
    """The file of the run before: each course ETL keeps its courses in ``data/courses/<name>.json``."""
    path = tmp_path / "data" / "courses" / f"{name}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(list(rows)), encoding="utf-8")


def _by_url(records: list[dict]) -> dict:
    return {record["url"]: record for record in records}


def _a_course_read_again(url: str) -> dict:
    """A course as the AWS listing hands it over (``parse_listing``)."""
    return {"url": url, "title": "One course", "level": "Beginner", "duration": "1 hour", "subject": "Cloud", "rating": 4.5, "rating_count": 7, "is_free": True, "language": "en", "no_longer_offered": False}


@pytest.mark.parametrize("text", SHAPES)
def test_aws_keeps_the_instant_a_course_was_detected_however_the_file_wrote_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """A course read again keeps the instant the previous file names, with Z, with an offset or without a zone (T-460)."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))  # BaseETL resolves every path from the cached settings
    row = AwsSkillBuilderModel(title="One course", url=COURSE, language="en", rating=4.5, rating_count=7).model_dump(mode="json")
    _file_of_the_run_before(tmp_path, "aws_skill_builder", {**row, "first_detected_at": text})
    etl = aws.AwsSkillBuilderETL(name="aws_test")

    records = _by_url(etl.transform([_a_course_read_again(COURSE), _a_course_read_again(NEW_COURSE)]))

    assert records[COURSE]["first_detected_at"] == DETECTED_AGAIN
    assert records[NEW_COURSE]["first_detected_at"].endswith("+00:00")  # the clock of the run, with its zone


@pytest.mark.parametrize("text", SHAPES)
def test_gcp_keeps_the_instant_a_course_was_detected_however_the_file_wrote_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """A course read again keeps the instant the previous file names, with Z, with an offset or without a zone (T-460)."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    known, new = f"{gcp.BASE_URL}/focuses/1", f"{gcp.BASE_URL}/focuses/2"
    _file_of_the_run_before(tmp_path, "gcp_skills_boost", {"url": known, "first_detected_at": text})
    etl = gcp.GcpSkillsBoostETL(name="gcp_test")

    records = _by_url(etl.transform([{"type": "lab", "title": "One lab", "path": "/focuses/1"}, {"type": "lab", "title": "New lab", "path": "/focuses/2"}]))

    assert records[known]["first_detected_at"] == DETECTED_AGAIN
    assert records[new]["first_detected_at"].endswith("+00:00")  # the clock of the run, with its zone


@pytest.mark.parametrize("text", SHAPES)
def test_ms_applied_skills_keeps_the_instant_a_credential_was_detected_however_the_file_wrote_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """A credential read again keeps the instant the previous file names, with Z, with an offset or without a zone (T-460)."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    _file_of_the_run_before(tmp_path, "ms_applied_skills", {"url": COURSE, "first_detected_at": text})
    etl = MsAppliedSkillsETL()  # built after the file of the run before: it reads it as it is built

    credentials = {item.url: item for item in etl.transform([{"title": "One", "url": COURSE}, {"title": "New", "url": NEW_COURSE}])}

    assert credentials[COURSE].first_detected_at == NAIVE
    assert credentials[NEW_COURSE].first_detected_at is not None  # the clock of the run


# --- Videos: when a theme of channels was last fetched, kept in the state file -------------------------------------


@pytest.mark.parametrize("text", SHAPES)
def test_youtube_posts_reads_the_last_fetch_at_its_instant(text: str) -> None:
    """``_utc_moment`` answers an aware moment in UTC, whichever way the state file says it (T-460)."""
    assert youtube._utc_moment(text) == INSTANT


@pytest.mark.parametrize("text", BEFORE_MIDNIGHT)
def test_youtube_posts_counts_the_day_of_a_fetch_in_utc(text: str) -> None:
    """A theme fetched before midnight of Madrid is fetched again by the first run after it: its day was the one before in UTC."""
    assert youtube.theme_is_due("zz-chill", {"zz-chill": text}, AFTER_MIDNIGHT) is True
    assert youtube.theme_is_due("zz-chill", {"zz-chill": text}, SAME_UTC_DAY) is False  # the same UTC day: not due


def test_youtube_posts_orders_the_themes_by_their_last_fetch_however_the_state_wrote_them() -> None:
    """The stamps of a state are sorted side by side: three themes fetched at one instant come after one fetched the day before."""
    state = {"a": ZONED, "b": OFFSET, "c": BARE, "old": "2026-12-05T17:05:00Z"}

    assert youtube.run_order(["a", "b", "c", "old"], state) == ["old", "a", "b", "c"]


# --- Valencia events: when an event was first detected and last seen, kept in the state file ---------------------------
# The state file is written with the offset of Madrid; the same instant with the offset of its summer is a fourth shape here.
SUMMER_OFFSET = "2026-12-06T19:05:00+02:00"
STATE_SHAPES = [*SHAPES, pytest.param(SUMMER_OFFSET, id="with +02:00")]
EVENT = {"title": "Taller de paella", "source": "test.example", "url": "https://example.invalid/paella", "start_date": "2026-12-10"}  # a test address: nothing is asked
DETECTED = "2026-12-06T18:05:00+01:00"  # the instant of the shapes on the clock of Valencia, as a record writes it
RUN = datetime(2026, 12, 7, 8, 0, tzinfo=events.MADRID)  # the clock of the package, the day after


@pytest.mark.parametrize("text", STATE_SHAPES)
def test_valencia_events_keeps_when_an_event_was_first_detected_however_the_state_wrote_it(text: str) -> None:
    """A stamp is taken to the clock of Valencia at its instant, with Z, with another offset or without its zone, and the record writes it there (T-460, T-485)."""
    identifier = normalise.event_id(EVENT["source"], EVENT["url"], EVENT["title"], EVENT["start_date"])
    stamps = {identifier: {"first_detected_at": text, "last_seen_at": text}}

    assert normalise.normalise_record(EVENT, now=RUN, stamps=stamps)["first_detected_at"] == DETECTED


@pytest.mark.parametrize("text", STATE_SHAPES)
def test_valencia_events_keeps_the_sightings_of_a_state_however_it_wrote_them(text: str) -> None:
    """An entry not seen in this run is kept as it was written when it was seen the day before, with Z, with another offset or without its zone (T-485)."""
    stamps = {"a": {"first_detected_at": text, "last_seen_at": text}}

    assert detections.update_stamps(stamps, [], RUN) == stamps


def test_valencia_events_reads_its_own_stamps_and_refuses_to_read_a_source_without_its_zone() -> None:
    """``parse_stamp`` is the reader of the stamps of the package; ``parse_moment`` reads a source and answers None for a timestamp without its zone, by its contract: no clock is read into a date (T-193)."""
    assert events.parse_stamp(BARE) == INSTANT
    assert events.parse_moment(BARE) is None
