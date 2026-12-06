"""Why the Security tab keeps its own date parser, held against the shared one.

``security_tab._parse_date`` refuses everything but an ISO stamp, and its docstring says why it does not use
``utils.parse_date_universal``. The first reason it gave went stale on 2026-11-30 (T-215): the shared parser takes a date
without a zone as UTC too, so KEV's date-only ``dateAdded`` lands on the same day in either. What is left is the reason the
strict one is still kept, and these tests hold that against the code: both read an ISO stamp alike, the shared one reads what
this feed's contract does not allow, and every stamp the docstring names in that list is read by the one and refused by the
other. Should the shared parser change again, the reason in the docstring changes with it.
"""

import re
from datetime import UTC, datetime, timedelta

import pytest

from src.web.dashboard.components import security_tab
from src.web.dashboard.utils import parse_date_universal

ISO = ["2026-12-01", "2026-12-01T10:20:30", "2026-12-01T10:20:30.123456", "2026-12-01T10:20:30Z", "2026-12-01T10:20:30+02:00", "2026-12-01 10:20:30"]
NOT_ISO = ["30/11/2026", "Nov 30, 2026", "Mon, 30 Nov 2026 10:20:30 GMT", "2026-11", "2026", "1761943200"]


@pytest.mark.parametrize("raw", ISO)
def test_an_iso_stamp_reads_the_same_in_both_parsers(raw):
    """A date without a zone is UTC in both (T-215); a date that names its zone is the same instant in both."""
    assert security_tab._parse_date(raw) == parse_date_universal(raw)


def test_the_shared_parser_takes_a_date_without_a_zone_as_utc():
    """The reason the docstring used to give, refuted: KEV's date-only stamp is the first of the month at midnight UTC there too.

    When this stops holding, the sentence in ``_parse_date`` that says both parsers agree is stale again.
    """
    assert parse_date_universal("2026-12-01") == datetime(2026, 12, 1, tzinfo=UTC)
    assert security_tab._parse_date("2026-12-01") == datetime(2026, 12, 1, tzinfo=UTC)


def test_the_zone_a_stamp_names_is_kept():
    """Aware is kept as-is: not moved to UTC, and still the same instant for the "recent" count."""
    parsed = security_tab._parse_date("2026-12-01T10:20:30+02:00")

    assert parsed is not None and parsed.utcoffset() == timedelta(hours=2)
    assert parsed == datetime(2026, 12, 1, 8, 20, 30, tzinfo=UTC)


@pytest.mark.parametrize("raw", NOT_ISO)
def test_the_strict_parser_refuses_what_the_shared_one_reads(raw):
    """The reason that is left: other formats, a month or a year alone, a Unix time. None is an ISO stamp, none reaches the "recent" count."""
    assert parse_date_universal(raw) is not None
    assert security_tab._parse_date(raw) is None


@pytest.mark.parametrize("raw", ["", "yesterday", "not a date"])
def test_what_neither_reads_is_none(raw):
    assert security_tab._parse_date(raw) is None
    assert parse_date_universal(raw) is None


def test_each_stamp_the_docstring_names_is_read_by_the_shared_parser_and_refused_here():
    """Every stamp the docstring of ``_parse_date`` names in double backquotes is read by the shared parser and refused by the strict one.

    The text backs its reason with stamps. One that the strict parser reads, or that the shared one no longer reads, fails here.
    """
    named = [example for example in re.findall(r"``([^`]+)``", security_tab._parse_date.__doc__) if example[:1].isdigit()]

    assert named, "the docstring names no stamp"
    for raw in named:
        assert parse_date_universal(raw) is not None, f"{raw}: the shared parser does not read it"
        assert security_tab._parse_date(raw) is None, f"{raw}: the strict parser reads it"
