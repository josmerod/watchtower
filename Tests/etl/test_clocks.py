"""The double of Madrid of ``Tests/etl/clocks.py``: the zone of Madrid, with its change of hour (T-466).

The production container runs with ``TZ=Europe/Madrid``: an hour ahead of UTC in winter and two in summer. The double
used to be an hour ahead all year. It read a clock and an epoch without a zone with the same fixed hour, so a reader
that made up for the zone of the machine with one hour passed under it, and read an hour early in the container each
summer. Here the double is read against the real zone on both sides of the two changes of hour, and a reader of that
kind is read under it: the proof that the double catches what the fixed hour let pass.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from Tests.etl.clocks import madrid_clock, utc_clock

MADRID = ZoneInfo("Europe/Madrid")  # the real zone, as the ``TZ`` of the container names it: the reference of every line below
ONE_HOUR = timedelta(hours=1)

# The clocks of Madrid go back at three in the morning of the last Sunday of October and forward at two in the morning
# of the last Sunday of March. A moment on each side of the two changes, noon by the clock of UTC.
ACROSS_THE_CHANGES = [
    pytest.param(datetime(2026, 10, 24, 10, 0, tzinfo=UTC), id="2026-10-24, in summer time"),
    pytest.param(datetime(2026, 10, 25, 11, 0, tzinfo=UTC), id="2026-10-25, the clocks went back that morning"),
    pytest.param(datetime(2027, 3, 27, 11, 0, tzinfo=UTC), id="2027-03-27, in winter time"),
    pytest.param(datetime(2027, 3, 28, 10, 0, tzinfo=UTC), id="2027-03-28, the clocks went forward that morning"),
]


def _wall_clock_of_madrid(moment: datetime) -> datetime:
    """The clock of Madrid at ``moment`` by the real zone, without its zone: what a wall clock there shows."""
    return moment.astimezone(MADRID).replace(tzinfo=None)


@pytest.mark.parametrize("moment", ACROSS_THE_CHANGES)
def test_now_without_a_zone_is_the_wall_clock_of_madrid_at_that_date(moment: datetime) -> None:
    """What ``datetime.now()`` answers in the container: noon of UTC is two in the afternoon in summer and one in winter."""
    assert madrid_clock(moment).now() == _wall_clock_of_madrid(moment)


@pytest.mark.parametrize("moment", ACROSS_THE_CHANGES)
def test_an_epoch_read_without_a_zone_is_the_wall_clock_of_madrid_at_that_date(moment: datetime) -> None:
    """What ``datetime.fromtimestamp(epoch)`` answers there, without a zone."""
    assert madrid_clock(moment).fromtimestamp(moment.timestamp()) == _wall_clock_of_madrid(moment)


@pytest.mark.parametrize("moment", ACROSS_THE_CHANGES)
def test_a_date_without_a_zone_takes_the_epoch_cpython_takes_in_madrid(moment: datetime) -> None:
    """The other way round, for a reader: a date the module parses is dated as CPython dates it there, in the hour of Madrid.

    The two naive instances of the double that show the wall clock of Madrid at ``moment``: the one it reads from the
    epoch, and the one a module builds from a date it parsed. Both name that instant.
    """
    clock = madrid_clock(moment)
    wall = _wall_clock_of_madrid(moment)
    built = clock.combine(wall.date(), wall.time())

    assert clock.fromtimestamp(moment.timestamp()).timestamp() == moment.timestamp()
    assert built.timestamp() == moment.timestamp()


@pytest.mark.parametrize(
    ("moment", "fold"),
    [
        pytest.param(datetime(2026, 10, 25, 0, 30, tzinfo=UTC), 0, id="02:30 in summer time, the first pass"),
        pytest.param(datetime(2026, 10, 25, 1, 30, tzinfo=UTC), 1, id="02:30 in winter time, an hour later: the second pass"),
    ],
)
def test_the_hour_that_comes_back_is_read_on_both_passes_and_each_keeps_its_epoch(moment: datetime, fold: int) -> None:
    """On the 25th of October of 2026 the clocks went back at three: half past two came twice. The fold says which pass it is."""
    clock = madrid_clock(moment)
    read = clock.fromtimestamp(moment.timestamp())

    assert (read, read.fold) == (datetime(2026, 10, 25, 2, 30), fold)
    assert read.timestamp() == moment.timestamp()
    assert (clock.now(), clock.now().fold) == (read, fold)


@pytest.mark.parametrize("clock_of", [madrid_clock, utc_clock], ids=["Madrid's clock", "UTC's clock"])
def test_what_a_double_answers_without_a_zone_is_of_the_double(clock_of) -> None:
    """The clock and an epoch read without a zone come back as instances of the double.

    Only then does the epoch taken from them on the next line (``timestamp()``) come from the zone of the double. The first
    double of T-466 answered instances of the plain ``datetime``, whose epoch comes from the zone of the machine: the tests
    above passed on a machine in Madrid and failed on the runner of CI, which is in UTC (PR #159).
    """
    moment = datetime(2026, 10, 24, 10, 0, tzinfo=UTC)
    clock = clock_of(moment)

    assert isinstance(clock.now(), clock) and clock.now().timestamp() == moment.timestamp()
    read = clock.fromtimestamp(moment.timestamp())
    assert isinstance(read, clock) and read.timestamp() == moment.timestamp()
    assert clock.now(UTC) == moment.astimezone(UTC) and clock.fromtimestamp(moment.timestamp(), UTC) == datetime.fromtimestamp(moment.timestamp(), UTC)  # with a zone, the real ones


def _reader_that_makes_up_for_the_zone_with_an_hour(stamp: str, clock: type[datetime]) -> datetime:
    """The instant of a stamp without a zone, by a reader sure that the zone of the machine is one hour ahead of UTC.

    It reads the stamp with the clock of the process and takes its epoch as CPython does, in the zone of the machine;
    then it moves that epoch an hour ahead, to make up for the zone: a stamp without a zone is UTC. That holds in
    winter alone. In summer Madrid is two hours ahead, and the reader lands an hour early.
    """
    return datetime.fromtimestamp(clock.fromisoformat(stamp).timestamp() + ONE_HOUR.total_seconds(), UTC)


@pytest.mark.parametrize(
    ("stamp", "off_by"),
    [
        pytest.param("2026-10-24T12:00:00", ONE_HOUR, id="in summer time: an hour early"),
        pytest.param("2026-10-25T12:00:00", timedelta(0), id="after the clocks went back: right"),
        pytest.param("2027-03-27T12:00:00", timedelta(0), id="in winter time: right"),
        pytest.param("2027-03-28T12:00:00", ONE_HOUR, id="after the clocks went forward: an hour early"),
    ],
)
def test_the_double_shows_a_reader_that_makes_up_for_the_zone_with_an_hour_as_it_is(stamp: str, off_by: timedelta) -> None:
    """Under a double of a fixed hour the reader was right all year, and its test passed in every date. In summer it is an hour early."""
    clock = madrid_clock(datetime(2026, 12, 6, 12, 0, tzinfo=UTC))  # the moment of the clock: nothing here reads ``now()``
    truth = datetime.fromisoformat(stamp).replace(tzinfo=UTC)

    assert _reader_that_makes_up_for_the_zone_with_an_hour(stamp, clock) == truth - off_by
