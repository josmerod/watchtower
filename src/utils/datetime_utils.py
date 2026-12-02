"""Time helpers. One today: the UTC wall clock, naive, as the data files have always carried it."""

from datetime import datetime, timezone


def utc_now() -> datetime:
    """The current UTC time as a naive ``datetime``: what ``datetime.utcnow()`` returned.

    ``datetime.utcnow()`` is obsolete since Python 3.12: it warns, and it will go. Its replacement,
    ``datetime.now(timezone.utc)``, is aware, and an aware value is not a drop-in: ``isoformat()`` then writes an
    offset (``+00:00``), an aware value does not compare with a naive one, and the timestamps in ``data/`` are naive.
    So this reads the aware clock and drops the zone. Both functions read the same system clock and convert it the
    same way; two calls differ only by the time between their reads (T-243).

    Use it wherever a value must stay naive. Where a whole path is aware, use ``datetime.now(timezone.utc)`` directly.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)
