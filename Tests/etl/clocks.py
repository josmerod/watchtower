"""A ``datetime`` whose clock is Madrid's, for the tests of the stamps an ETL writes (T-390).

The production container runs with ``TZ=Europe/Madrid``; the tests run where the zone is Madrid (a developer's machine)
or UTC (CI). A test that has to fail wherever it runs cannot count on the zone of the machine, and Windows has no
``time.tzset``. So the module under test is given one of these classes in place of ``datetime``: its clocks read a
fixed moment, and a clock or a timestamp read without a zone comes back in the hour of Madrid, as it does in the
container. A read that names its zone is the real one. A stamp the module writes is then read back with the real
``datetime``, and has to name the instant whatever the clock was.

The other way round, for a reader: a date the module parses with this class is one of its instances, so the epoch it
takes from a date without a zone (``timestamp()``) is read in the hour of Madrid as well, as CPython does in the
container.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# The container's zone, the real one (T-466): an hour ahead of UTC in winter and two in summer, and the clocks change
# on the last Sunday of March and of October. A fixed hour ahead let a reader that made up for the zone of the machine
# with one hour pass the suite, and read an hour early in the container each summer. ``tzdata`` comes with ``uv.lock``,
# so the zone resolves on Windows too, where the system has none.
MADRID = ZoneInfo("Europe/Madrid")


def _naive(cls: type[datetime], aware: datetime) -> datetime:
    """The wall clock of ``aware`` as an instance of the double: without its zone, with its ``fold``.

    A double answers with its own class. An instance of the plain ``datetime`` would take the epoch of its own clock from
    the zone of the machine on the next line (``timestamp()``): the hour of Madrid on a developer's machine and the hour of
    UTC on the runner of CI. The tests that read an epoch back through ``madrid_clock`` passed on the first and failed on
    the second until this was so.

    The instance is built here argument by argument, and not with ``combine(date, time)``: on Python 3.11, the floor that
    the second job of CI runs, ``combine`` called on a subclass drops the ``fold`` of the time (the second pass of the hour
    that comes back read as the first), and on 3.13, which the container and the main job run, it keeps it.
    """
    return cls(aware.year, aware.month, aware.day, aware.hour, aware.minute, aware.second, aware.microsecond, fold=aware.fold)


def madrid_clock(moment: datetime) -> type[datetime]:
    """``datetime`` for a module whose clocks read ``moment``, in a process whose zone is Madrid.

    Args:
        moment: What ``now()`` answers, with or without a zone.

    Returns:
        A subclass of ``datetime`` to set on the module under test as its ``datetime``. ``now()`` without a zone and
        ``fromtimestamp()`` without a zone answer the wall clock of Madrid, naive, as CPython does under
        ``TZ=Europe/Madrid``, with the offset of the date: an hour ahead of UTC in winter and two in summer (T-466);
        they are instances of the double, whose epoch is read in the hour of Madrid wherever the test runs. With a zone
        they answer as the real ``datetime`` does. The epoch of one of its instances without a zone (``timestamp()``) is
        the one CPython takes there: the hour of Madrid read as local time. In the hour that comes back on the last
        Sunday of October the ``fold`` of an instance read from an epoch says which of the two passes it is.
    """

    class MadridClock(datetime):
        """``datetime`` in a process whose zone is Madrid, whose clock reads one moment."""

        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else _naive(cls, moment.astimezone(MADRID))

        @classmethod
        def fromtimestamp(cls, timestamp, tz=None):
            if tz is not None:
                return datetime.fromtimestamp(timestamp, tz)
            return _naive(cls, datetime.fromtimestamp(timestamp, MADRID))

        def timestamp(self):
            if self.tzinfo is None:
                return self.replace(tzinfo=MADRID).timestamp()
            return datetime.timestamp(self)

    return MadridClock


def utc_clock(moment: datetime) -> type[datetime]:
    """The same for a process whose zone is UTC, as the runner of CI is (T-390).

    A reader that takes the zone of the machine for the zone of a date is right on a machine in Madrid only by chance:
    under this clock it reads the date as the runner does, and the test fails wherever it runs. A read that names its
    zone is the real one.

    Args:
        moment: What ``now()`` answers, with or without a zone.

    Returns:
        A subclass of ``datetime`` to set on the module under test as its ``datetime``.
    """

    class UtcClock(datetime):
        """``datetime`` in a process whose zone is UTC, whose clock reads one moment."""

        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else _naive(cls, moment.astimezone(timezone.utc))

        @classmethod
        def fromtimestamp(cls, timestamp, tz=None):
            if tz is not None:
                return datetime.fromtimestamp(timestamp, tz)
            return _naive(cls, datetime.fromtimestamp(timestamp, timezone.utc))

        def timestamp(self):
            if self.tzinfo is None:
                return self.replace(tzinfo=timezone.utc).timestamp()
            return datetime.timestamp(self)

    return UtcClock
