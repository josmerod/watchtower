"""The dates the Stack Exchange ETL writes are UTC (T-307).

Until 2026-12-02 the Unix timestamps of the API were read in the local time of the machine, naive: CET in the
container, while every reader takes a date without a zone for UTC. No network here: only the parser.
"""

from datetime import UTC, datetime, timedelta

from src.etl.expanded.stackexchange_etl import StackExchangeETL


def test_a_unix_timestamp_is_read_in_utc_whatever_the_local_time_is(monkeypatch) -> None:
    # A zone far from both UTC and CET: the reading must not depend on it.
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    stamp = 1793524018  # 2026-11-01T09:06:58Z

    parsed = StackExchangeETL._parse_date(stamp)

    assert parsed == datetime(2026, 11, 1, 9, 6, 58, tzinfo=UTC)
    assert parsed.utcoffset() == timedelta(0)


def test_a_timestamp_that_comes_as_text_is_read_the_same_way() -> None:
    assert StackExchangeETL._parse_date("1793524018") == StackExchangeETL._parse_date(1793524018)


def test_an_iso_date_keeps_its_zone_and_an_empty_value_is_none() -> None:
    iso = StackExchangeETL._parse_date("2026-11-01T09:06:58Z")

    assert iso == datetime(2026, 11, 1, 9, 6, 58, tzinfo=UTC)
    assert StackExchangeETL._parse_date(None) is None
    assert StackExchangeETL._parse_date("") is None
    assert StackExchangeETL._parse_date("not a date") is None


def test_the_written_form_carries_the_zone() -> None:
    # What model_dump(mode="json") writes: the readers see the offset and do not guess.
    assert StackExchangeETL._parse_date(1793524018).isoformat() == "2026-11-01T09:06:58+00:00"
