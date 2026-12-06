"""The stamps the ADHD-friendly locations ETL writes into its records name their zone (T-409).

The ETL invents its records (made-up places of València: three places, two reviews and a daily report), and nine of
their fields are stamps of ours: ``extracted_at``, ``date_reviewed`` and ``timestamp``. They were ``utc_now()`` written
as it is, without its zone, and a reader that gives them one takes the hour of the machine.

Nothing here builds the ETL: its base class reads the settings. The three builders read no attribute of it, and are
called with nothing as ``self``.
"""

import re
from datetime import UTC, datetime

import pytest

from src.etl.neurodivergent import adhd_friendly_locations_etl as etl
from Tests.etl.clocks import madrid_clock, utc_clock

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
STAMPED = ("extracted_at", "date_reviewed", "timestamp")
BUILDERS = (etl.ADHDFriendlyLocationsETL._extract_locations, etl.ADHDFriendlyLocationsETL._extract_neurodivergent_reviews, etl.ADHDFriendlyLocationsETL._generate_location_intelligence)


def _stamps() -> list[str]:
    return [value for builder in BUILDERS for record in builder(None) for key, value in record.items() if key in STAMPED]


@pytest.mark.parametrize("clock", [madrid_clock(NOW), utc_clock(NOW)], ids=["a machine in Madrid", "a machine in UTC"])
def test_every_stamp_of_the_records_names_utc_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock):
    """The module has one clock, ``utc_now()``; under either clock of the machine every stamp is the same aware instant in UTC."""
    monkeypatch.setattr(etl, "utc_now", lambda: NOW.replace(tzinfo=None))
    monkeypatch.setattr(etl, "datetime", clock)

    stamps = _stamps()

    assert len(stamps) == 9  # three places, two reviews (each with two stamps) and the daily report
    assert set(stamps) == {"2026-12-06T12:00:00+00:00"}


def test_every_value_that_looks_like_a_stamp_is_one_of_the_nine_and_names_its_zone(monkeypatch):
    """A builder that adds a moment under another name is caught here: every string that looks like a stamp is one of the nine, with its zone."""
    monkeypatch.setattr(etl, "utc_now", lambda: NOW.replace(tzinfo=None))
    found = {(key, value) for builder in BUILDERS for record in builder(None) for key, value in record.items() if isinstance(value, str) and re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", value)}

    assert found == {(key, "2026-12-06T12:00:00+00:00") for key in STAMPED}
