"""The stamp of a JSON log line names its zone.

``StructuredFormatter`` writes each record as one line of JSON when ``WATCHTOWER_LOGGING__STRUCTURED`` is on; in production
it is not. Its ``timestamp`` was ``datetime.fromtimestamp(record.created).isoformat()``: the wall clock of the process, with
no zone in it, so a reader could not tell the hour of Madrid from the hour of UTC, nor place the line on a timeline without
knowing where the process ran. The stamp ends with the offset of its zone now: the same wall clock, the same instant.

The module is given a clock in place of ``datetime``, as the tests of the ETLs' stamps give it Madrid's (``Tests/etl/clocks``).
Those clocks answer plain values without a zone, and ``astimezone()`` reads such a value in the zone of the machine (Windows
has no ``time.tzset``), which is the call added here. So this file has its own: a ``datetime`` whose ``fromtimestamp()``
answers one of its instances, and whose ``astimezone()`` on one of them names the zone of the clock, as CPython names the
zone of the process.

``MADRID`` is the real zone (T-466), not a fixed hour ahead of UTC: its offset belongs to the date, so the test asks for
it at the moment of the record. ``utcoffset(None)`` answers nothing for a zone with changes of hour.
"""

import json
import logging
from datetime import UTC, datetime, tzinfo

import pytest

from src.utils import logging as logging_module
from Tests.etl.clocks import MADRID

# Two moments with their zone, so that the epoch is one number wherever the test runs: one on each side of the changes of hour.
WINTER = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
SUMMER = datetime(2026, 7, 28, 6, 0, tzinfo=UTC)


def _clock_of(zone: tzinfo) -> type[datetime]:
    """``datetime`` for a process whose zone is ``zone``: a timestamp read without a zone is the wall clock of the zone, an instance of the class, and ``astimezone()`` on it names the zone."""

    class Clock(datetime):
        @classmethod
        def fromtimestamp(cls, timestamp, tz=None):
            if tz is not None:
                return datetime.fromtimestamp(timestamp, tz)
            wall = datetime.fromtimestamp(timestamp, zone).replace(tzinfo=None)
            return cls(wall.year, wall.month, wall.day, wall.hour, wall.minute, wall.second, wall.microsecond)

        def astimezone(self, tz=None):
            if self.tzinfo is None:  # read in the hour of the zone, as CPython reads the zone of the process
                return self.replace(tzinfo=zone).astimezone(zone if tz is None else tz)
            return super().astimezone(zone if tz is None else tz)

    return Clock


def _record(moment: datetime) -> logging.LogRecord:
    """A record created at ``moment``."""
    record = logging.LogRecord("etl.example", logging.INFO, __file__, 1, "a line", None, None)
    record.created = moment.timestamp()
    return record


def _stamp(record: logging.LogRecord) -> str:
    return json.loads(logging_module.StructuredFormatter().format(record))["timestamp"]


# The zone, the moment of the record and its stamp: an hour ahead of UTC in a Madrid winter and two in its summer (T-466).
CASES = [(MADRID, WINTER, "2026-11-28T07:00:00+01:00"), (MADRID, SUMMER, "2026-07-28T08:00:00+02:00"), (UTC, WINTER, "2026-11-28T06:00:00+00:00")]


@pytest.mark.parametrize(("zone", "moment", "stamp"), CASES, ids=["in Madrid in winter", "in Madrid in summer", "in UTC"])
def test_the_stamp_is_the_wall_clock_of_the_zone_and_ends_with_its_offset(monkeypatch: pytest.MonkeyPatch, zone: tzinfo, moment: datetime, stamp: str) -> None:
    """The production container runs in Madrid and the runner of CI in UTC: in each, the hour is the one of the zone and the offset follows it.

    Until now the stamp was ``2026-11-28T07:00:00`` in one process and ``2026-11-28T06:00:00`` in the other, and nothing said which was which.
    """
    monkeypatch.setattr(logging_module, "datetime", _clock_of(zone))

    written = _stamp(_record(moment))

    assert written == stamp
    read = datetime.fromisoformat(written)  # the real datetime: the stamp alone places the record on the timeline
    assert read.timestamp() == moment.timestamp()  # the same instant
    assert read.utcoffset() == zone.utcoffset(moment)  # the offset of the zone on the date of the record


def test_with_the_real_clock_the_stamp_names_the_zone_of_the_machine() -> None:
    """No clock is replaced: the stamp of a record created now is the wall clock of this machine as before, and it ends with the offset of its zone."""
    record = logging.LogRecord("etl.example", logging.INFO, __file__, 1, "a line", None, None)

    written = _stamp(record)

    read = datetime.fromisoformat(written)
    assert read.tzinfo is not None, written
    assert read.replace(tzinfo=None) == datetime.fromtimestamp(record.created)  # the wall clock of before, to the microsecond
    assert abs(read.timestamp() - record.created) < 1e-5  # the same instant, to the microsecond the stamp keeps
