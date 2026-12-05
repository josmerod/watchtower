"""The helpers the news feeds share (``src/etl/news/_feed.py``). No test reaches the network."""

from datetime import datetime

from src.etl.news._feed import utc_name_as_offset

RFC = "%a, %d %b %Y %H:%M:%S %z"


def test_a_date_that_names_utc_is_written_with_its_offset():
    """``GMT``, ``UT``, ``UTC`` and ``Z`` at the end of a date are the offset ``+00:00``, in any case and with or without a space before.

    Only the name is replaced: the rest of the date stays as the feed wrote it, space included.
    """
    for text in ("Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 10:00:00 UT", "Sat, 05 Dec 2026 10:00:00 UTC ", "Sat, 05 Dec 2026 10:00:00 gmt"):
        assert utc_name_as_offset(text) == "Sat, 05 Dec 2026 10:00:00 +00:00", text
    assert utc_name_as_offset("Sat, 05 Dec 2026 10:00:00Z") == "Sat, 05 Dec 2026 10:00:00+00:00"
    assert utc_name_as_offset("2026-12-05T10:00:00Z") == "2026-12-05T10:00:00+00:00"


def test_the_offset_is_one_strptime_reads_with_the_zone_it_names():
    """The point of it: ``%z`` reads the date and keeps its zone, where ``%Z`` read ``GMT`` without it and ``UT`` not at all."""
    for text in ("Sat, 05 Dec 2026 10:00:00 GMT", "Sat, 05 Dec 2026 10:00:00 UT"):
        assert datetime.strptime(utc_name_as_offset(text), RFC).isoformat() == "2026-12-05T10:00:00+00:00", text


def test_a_date_that_names_no_zone_of_utc_is_untouched():
    """The offset of another zone, a zone that is not UTC and a word that only ends like one stay as they are."""
    for text in ("Sat, 05 Dec 2026 10:00:00 -0500", "2026-12-05T10:00:00+00:00", "2026-12-05T10:00:00-05:00", "Sat, 05 Dec 2026 10:00:00 CET", "Sat, 05 Dec 2026 10:00:00 XX", "Sat, 05 Dec 2026 10:00:00 CUT", "2026-12-05T10:00:00", "", "GMT+1"):
        assert utc_name_as_offset(text) == text, text
