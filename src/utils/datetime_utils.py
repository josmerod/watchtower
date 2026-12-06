"""Time helpers. One today: the UTC wall clock, naive, as the data files have always carried it; and one way to read a date."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any


def utc_now() -> datetime:
    """The current UTC time as a naive ``datetime``: what ``datetime.utcnow()`` returned.

    ``datetime.utcnow()`` is obsolete since Python 3.12: it warns, and it will go. Its replacement,
    ``datetime.now(timezone.utc)``, is aware, and an aware value is not a drop-in: ``isoformat()`` then writes an
    offset (``+00:00``), an aware value does not compare with a naive one, and the timestamps in ``data/`` are naive.
    So this reads the aware clock and drops the zone. Both functions read the same system clock and convert it the
    same way; two calls differ only by the time between their reads (T-243).

    Use it wherever a value must stay naive. Where a whole path is aware, use ``datetime.now(timezone.utc)`` directly.
    """
    return datetime.now(UTC).replace(tzinfo=None)


# A date that names a year, or a year and a month, and no day.
_YEAR_OR_MONTH = re.compile(r"\d{4}(?:-\d{2})?")
_OTHER_FORMATS = ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S")


def first_of_year_or_month(text: str) -> datetime | None:
    """The first instant of a date that names a year, or a year and a month, and no day; ``None`` for any other text.

    "2026-11" is the first of November and "2026" the first of January, the oldest the record can be. "2026-13" and
    "0000" name nothing (T-398).

    Args:
        text: The date as the record carries it.

    Returns:
        The first instant, in UTC, or ``None`` when the text is not such a date.
    """
    if not _YEAR_OR_MONTH.fullmatch(text):
        return None
    year, _, month = text.partition("-")
    try:
        return datetime(int(year), int(month or 1), 1, tzinfo=UTC)
    except ValueError:  # no such month, no year zero
        return None


def in_utc(moment: datetime) -> datetime:
    """The moment with its zone: one without a zone is UTC, as the loader and the freshness watcher read it (T-390).

    ``timestamp()`` and ``astimezone()`` alone take it as the local time of the process, and the same entry then
    sorted differently in the container (``Europe/Madrid``) and in CI.
    """
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def sortable_date(published: Any) -> float:
    """Best-effort epoch for date-desc sorting; undated entries sort last.

    One reader for the search index, the public API, the radar tab and the weekly digest, where four copies read a
    date without a zone as the local time of the process (T-390): such a date is UTC, a year or a month is its first
    instant, and a date in another format is read by its own rule, without a zone as UTC.

    Args:
        published: The date as the record carries it.

    Returns:
        The epoch of the date, or 0.0 when there is none or it can be read in no way known here.
    """
    raw = str(published or "").strip()
    if not raw:
        return 0.0
    first = first_of_year_or_month(raw)
    if first is not None:
        return first.timestamp()
    try:
        return in_utc(datetime.fromisoformat(raw.replace("Z", "+00:00"))).timestamp()
    except ValueError:
        pass
    for fmt in _OTHER_FORMATS:
        try:
            return in_utc(datetime.strptime(raw, fmt)).timestamp()
        except ValueError:
            continue
    return 0.0
