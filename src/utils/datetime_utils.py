"""Time helpers: the UTC wall clock, one way to write a stamp and one to read it.

A stamp that Watchtower writes into ``data/`` names its zone (``2026-12-06T12:00:00+00:00``, T-409), whichever clock the module keeps in memory: write it through ``utc_stamp()`` or the ``Stamp`` type of the models, and read it through ``read_stamp()`` or ``in_utc()``. A stamp without a zone is UTC, as the files carried it before. A date that ends in a zone name is read through ``zone_name_as_offset()`` first. And there is one way to read any date: ``sortable_date()``.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any


def utc_now() -> datetime:
    """The current UTC time as a naive ``datetime``: what ``datetime.utcnow()`` returned.

    ``datetime.utcnow()`` is obsolete since Python 3.12: it warns, and it will go. Its replacement,
    ``datetime.now(timezone.utc)``, is aware, and an aware value is not a drop-in: ``isoformat()`` then writes an
    offset (``+00:00``) and an aware value does not compare with a naive one.
    So this reads the aware clock and drops the zone. Both functions read the same system clock and convert it the
    same way; two calls differ only by the time between their reads (T-243).

    Use it wherever a value must stay naive, and give it its zone at the door: a stamp written to a file goes through ``utc_stamp()``, so that the file says UTC and not the wall clock alone. Where a whole path is aware, use ``datetime.now(timezone.utc)`` directly.
    """
    return datetime.now(UTC).replace(tzinfo=None)


# A date that names a year, or a year and a month, and no day.
_YEAR_OR_MONTH = re.compile(r"\d{4}(?:-\d{2})?")
# The other ways a date comes, read through ``%z`` alone: the zone is an offset by then.
_OTHER_FORMATS = ("%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%d %H:%M:%S")

# The zone names a date ends in, as a feed writes it ("Sat, 05 Dec 2026 10:00:00 GMT"), and the offset each one is.
# ``strptime`` reads a name only through ``%Z``, which knows the names of the zone of the machine and no other, gives them the
# offset of the machine and drops the zone: the same date came out one way in Madrid and another in UTC (T-390, T-482). A name
# of this table is written as its offset first and read with ``%z``, and no module under ``src`` reads with ``%Z`` any more
# (``Tests/unit/test_zone_names.py``).
# Each name has one meaning: the four of UTC, and the zones of Europe that no other zone writes the same way. ``EST``, ``CST``,
# ``PST``, ``IST`` and the like are left out on purpose, since other zones write them with other offsets (``CST`` is also the zone
# of China, ``IST`` the hour of India, of Israel and of Ireland): a date that ends in one of them stays as it was written, and
# one line says so.
ZONE_OFFSETS = {"UT": "+00:00", "UTC": "+00:00", "GMT": "+00:00", "Z": "+00:00", "WET": "+00:00", "WEST": "+01:00", "CET": "+01:00", "CEST": "+02:00", "EET": "+02:00", "EEST": "+03:00"}
# In ISO 8601 the name is "Z" ("2026-12-05T10:00:00Z"), with no space before it; a letter before a name is another word.
_ZONE_NAME = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(ZONE_OFFSETS, key=len, reverse=True)) + r")[ \t]*$", re.IGNORECASE)
# A zone name the table does not know: two to five capital letters right after a time, as a zone name in a date always comes.
_UNREAD_ZONE_NAME = re.compile(r"(?<=:\d{2})[ \t]*([A-Z]{2,5})[ \t]*$")
# Each zone name already said, by the name of the logger that said it: a run says one once.
_SAID: set[tuple[str, str]] = set()


def zone_name_as_offset(date_text: str, logger: logging.Logger | None = None) -> str:
    """The date with a zone name of ``ZONE_OFFSETS`` at its end written as the offset it is; any other text comes back as it is.

    The same date then reads the same on every machine, whichever zone it is in, and keeps its offset: two entries sort by
    their instants and not by the way each was written (T-390). ``CET`` and ``CEST`` are in the table because the container
    read them through ``%Z`` as its own zone, with its offset; they keep it, and on any other machine too.

    A date that ends in any other zone name is not read here. Given a logger, one warning says its name, once per run:
    the date stays as it was written, and the reader that called keeps it raw or says so itself.

    Args:
        date_text: The date as the feed wrote it.
        logger: The logger of the reader, for the warning; ``None`` reads in silence.

    Returns:
        The same date with the zone name replaced by its offset, or unchanged when it names no zone of the table.
    """
    offset_form = _ZONE_NAME.sub(lambda match: ZONE_OFFSETS[match.group(1).upper()], date_text)
    if offset_form != date_text or logger is None:
        return offset_form
    if unread := _UNREAD_ZONE_NAME.search(date_text):
        said = (logger.name, unread.group(1))
        if said not in _SAID:
            _SAID.add(said)
            logger.warning(f"A date ends in a zone name that is not read here ({unread.group(1)}): it stays as it was written")
    return date_text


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


def naive_utc(moment: datetime) -> datetime:
    """The moment in UTC without its zone: the clock of ``utc_now()`` and of the models. One without a zone comes back as it is.

    The inverse of ``in_utc()``: it converts first and drops the zone after, so a moment given in another zone keeps its instant. Where a path reads stamps and then subtracts ``utc_now()``, this keeps the two sides of the same kind (T-409).
    """
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def read_stamp(text: object) -> datetime:
    """The moment one of our stamps names, without its zone, in UTC; ``ValueError`` when it names no moment.

    A stamp reads the same whichever way the file says it (T-409): with ``Z``, with an offset (``+00:00``, ``+02:00``) or without a zone, which is UTC. So a file may hold the stamps a run wrote before the zone was added next to those of today, and every reader gets one clock.

    Args:
        text: The stamp as the record carries it.

    Returns:
        The moment in UTC, naive.
    """
    return naive_utc(datetime.fromisoformat(str(text).strip().replace("Z", "+00:00")))


def utc_stamp(moment: datetime) -> str:
    """The moment as a stamp that names its zone, ``2026-12-06T12:00:00+00:00``: what a file of ``data/`` carries.

    One without a zone is UTC, and one in another zone is converted: every stamp of a file says UTC, and two files never write the same moment two ways.
    """
    return in_utc(moment).astimezone(UTC).isoformat()


def sortable_date(published: Any) -> float:
    """Best-effort epoch for date-desc sorting; undated entries sort last.

    One reader for the search index, the public API, the radar tab and the weekly digest, where four copies read a
    date without a zone as the local time of the process (T-390): such a date is UTC, a year or a month is its first
    instant, and a date in another format is read by its own rule, without a zone as UTC. A date that ends in a zone
    name keeps the offset of the name, on every machine (T-482).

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
    offset_form = zone_name_as_offset(raw)
    for fmt in _OTHER_FORMATS:
        try:
            return in_utc(datetime.strptime(offset_form, fmt)).timestamp()
        except ValueError:
            continue
    return 0.0
