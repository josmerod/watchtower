"""The one reader of a date (T-390), and the stamp of Watchtower's own (T-409).

Four copies of the sort key of the search index, the public API, the radar tab and the weekly digest read a date without a
zone as the local time of the process: in the container (``Europe/Madrid``) the entry dated ten was the one dated nine. One
function reads it in UTC, as the loader and the freshness watcher do.

A stamp Watchtower writes into ``data/`` names its zone, and reads the same whichever way the file says it.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.utils import datetime_utils
from src.utils.datetime_utils import first_of_year_or_month, in_utc, naive_utc, read_stamp, sortable_date, utc_stamp
from Tests.etl.clocks import madrid_clock, utc_clock

# A moment after every date below: the clock is fixed so that the class behaves.
AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
TEN = "2026-12-05T10:00:00+00:00"
CLOCKS = [madrid_clock(AFTER), utc_clock(AFTER)]


@pytest.mark.parametrize("clock", CLOCKS, ids=["a machine in Madrid", "a machine in UTC"])
@pytest.mark.parametrize(
    "text",
    ["2026-12-05T10:00:00", "2026-12-05 10:00:00", "Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 10:00:00 UTC"],
    ids=["ISO", "ISO with a space", "GMT", "UTC"],
)
def test_a_date_without_a_zone_is_utc_whatever_the_zone_of_the_machine(monkeypatch: pytest.MonkeyPatch, clock, text: str):
    """The same instant as the same date written with its offset."""
    monkeypatch.setattr(datetime_utils, "datetime", clock)

    assert sortable_date(text) == sortable_date(TEN) == datetime(2026, 12, 5, 10, 0, tzinfo=UTC).timestamp()


@pytest.mark.parametrize("clock", CLOCKS, ids=["a machine in Madrid", "a machine in UTC"])
@pytest.mark.parametrize("text", ["2026-12-05T11:00:00+01:00", "Sat, 05 Dec 2026 11:00:00 +0100", "2026-12-05T10:00:00Z"], ids=["ISO with an offset", "RSS with an offset", "Z"])
def test_a_date_with_its_zone_is_that_instant(monkeypatch: pytest.MonkeyPatch, clock, text: str):
    monkeypatch.setattr(datetime_utils, "datetime", clock)

    assert sortable_date(text) == sortable_date(TEN)


def test_a_month_or_a_year_alone_is_its_first_instant():
    """The oldest the record can be (T-398)."""
    assert sortable_date("2026-11") == datetime(2026, 11, 1, tzinfo=UTC).timestamp()
    assert sortable_date("2026") == datetime(2026, 1, 1, tzinfo=UTC).timestamp()
    assert sortable_date(" 2026-11 ") == datetime(2026, 11, 1, tzinfo=UTC).timestamp()


@pytest.mark.parametrize("text", [None, "", "  ", "undated", "yesterday", "2026-13", "0000", "2026-13-01", "1735689600"], ids=["none", "empty", "blank", "a word", "yesterday", "no such month", "no year zero", "a day of no such month", "an epoch as text"])
def test_what_names_no_instant_sorts_last(text):
    assert sortable_date(text) == 0.0


def test_in_utc_names_the_zone_of_a_moment_that_has_none():
    """One without a zone is UTC; one with a zone is given back as it is."""
    naked = datetime(2026, 12, 5, 10, 0)
    aware = datetime(2026, 12, 5, 11, 0, tzinfo=UTC)

    assert in_utc(naked) == datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    assert in_utc(aware) is aware


def test_first_of_year_or_month_tells_such_a_date_from_any_other_text():
    assert first_of_year_or_month("2026-11") == datetime(2026, 11, 1, tzinfo=UTC)
    assert first_of_year_or_month("2026") == datetime(2026, 1, 1, tzinfo=UTC)
    for other in ("2026-11-01", " 2026-11", "2026-1", "26-11", "2026-13", "0000", "0000-11", ""):
        assert first_of_year_or_month(other) is None


# A stamp of Watchtower's own names its zone (T-409). The files under ``data/`` hold the stamps a run wrote before the
# zone was added next to those of today, and the dashboard and the API read both in the same page.
NOON = datetime(2026, 12, 6, 12, 0)
NOON_IN_UTC = NOON.replace(tzinfo=UTC)
ONE_MOMENT = [
    ("2026-12-06T12:00:00+00:00", NOON),
    ("2026-12-06T12:00:00Z", NOON),
    ("2026-12-06T13:00:00+01:00", NOON),
    ("2026-12-06T06:00:00-06:00", NOON),
    ("2026-12-06T12:00:00", NOON),  # without a zone: UTC, as the files carried it before
    ("2026-12-06 12:00:00", NOON),  # as ``str()`` wrote it through ``json.dump(default=str)``
    ("2026-12-06T12:00:00.123456+00:00", datetime(2026, 12, 6, 12, 0, 0, 123456)),
    (" 2026-12-06T12:00:00+00:00 ", NOON),
]
HOW_IT_IS_WRITTEN = ["with its offset", "with Z", "an hour ahead of UTC", "six hours behind UTC", "without a zone", "as str() wrote it", "with its microseconds", "inside blanks"]


@pytest.mark.parametrize("clock", CLOCKS, ids=["a machine in Madrid", "a machine in UTC"])
@pytest.mark.parametrize(("text", "moment"), ONE_MOMENT, ids=HOW_IT_IS_WRITTEN)
def test_a_stamp_reads_the_same_whichever_way_the_file_names_its_zone(monkeypatch: pytest.MonkeyPatch, clock, text: str, moment: datetime):
    """The naive UTC clock of the models, and never the zone of the machine: a stamp without a zone is UTC."""
    monkeypatch.setattr(datetime_utils, "datetime", clock)

    read = read_stamp(text)

    assert read == moment and read.tzinfo is None


@pytest.mark.parametrize("text", ["", "  ", "undated", "yesterday", "2026-13-01T12:00:00", "1735689600", "Sat, 05 Dec 2026 10:00:00 GMT"], ids=["empty", "blank", "a word", "yesterday", "no such month", "an epoch as text", "an RSS date"])
def test_a_stamp_that_names_no_moment_is_refused(text: str):
    """``ValueError``, as ``fromisoformat`` raises it: a reader decides what an undated record is worth."""
    with pytest.raises(ValueError):
        read_stamp(text)


def test_naive_utc_drops_the_zone_after_converting():
    """The inverse of ``in_utc()``: a moment given in another zone keeps its instant."""
    naked = datetime(2026, 12, 6, 12, 0)

    assert naive_utc(naked) is naked
    assert naive_utc(NOON_IN_UTC) == NOON
    assert naive_utc(datetime(2026, 12, 6, 13, 0, tzinfo=timezone(timedelta(hours=1)))) == NOON
    assert naive_utc(datetime(2026, 12, 6, 6, 0, tzinfo=timezone(timedelta(hours=-6)))) == NOON
    assert naive_utc(NOON_IN_UTC).tzinfo is None


@pytest.mark.parametrize("clock", CLOCKS, ids=["a machine in Madrid", "a machine in UTC"])
@pytest.mark.parametrize(
    ("moment", "written"),
    [
        (NOON, "2026-12-06T12:00:00+00:00"),
        (NOON_IN_UTC, "2026-12-06T12:00:00+00:00"),
        (datetime(2026, 12, 6, 13, 0, tzinfo=timezone(timedelta(hours=1))), "2026-12-06T12:00:00+00:00"),
        (datetime(2026, 12, 6, 6, 0, tzinfo=timezone(timedelta(hours=-6))), "2026-12-06T12:00:00+00:00"),
        (datetime(2026, 12, 6, 12, 0, 0, 123456), "2026-12-06T12:00:00.123456+00:00"),
    ],
    ids=["without a zone", "in UTC", "an hour ahead of UTC", "six hours behind UTC", "with its microseconds"],
)
def test_a_stamp_is_written_in_utc_naming_its_zone(monkeypatch: pytest.MonkeyPatch, clock, moment: datetime, written: str):
    """Every stamp of a file says UTC the same way, whatever clock the module keeps."""
    monkeypatch.setattr(datetime_utils, "datetime", clock)

    assert utc_stamp(moment) == written


def test_a_written_stamp_reads_back_as_it_was_written():
    moment = datetime(2026, 12, 6, 12, 0, 0, 123456)

    assert read_stamp(utc_stamp(NOON_IN_UTC)) == NOON
    assert read_stamp(utc_stamp(moment)) == naive_utc(moment) == moment
