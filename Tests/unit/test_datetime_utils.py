"""The one reader of a date (T-390).

Four copies of the sort key of the search index, the public API, the radar tab and the weekly digest read a date without a
zone as the local time of the process: in the container (``Europe/Madrid``) the entry dated ten was the one dated nine. One
function reads it in UTC, as the loader and the freshness watcher do.
"""

from datetime import UTC, datetime

import pytest

from src.utils import datetime_utils
from src.utils.datetime_utils import first_of_year_or_month, in_utc, sortable_date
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
