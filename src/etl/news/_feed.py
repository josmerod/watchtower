"""What the news feeds share about the date of an entry.

Internal to ``src.etl.news``: a module imports from here instead of keeping a copy of the helper.
"""

import re

# The zone names that mean UTC at the end of a date, as a feed writes them: "Sat, 05 Dec 2026 10:00:00 GMT", "... UT".
# In ISO 8601 the name is "Z" ("2026-12-05T10:00:00Z"), with no space before it; a letter before it is another word.
_UTC_ZONE_NAME = re.compile(r"(?<![A-Za-z])(?:UT|UTC|GMT|Z)\s*$", re.IGNORECASE)


def utc_name_as_offset(date_text: str) -> str:
    """The date with a zone name that means UTC (``GMT``, ``UT``, ``UTC`` or ``Z``) written as the offset it is.

    ``strptime`` reads ``GMT`` and ``UTC`` only through ``%Z``, which drops the zone, and does not know ``UT``. Read
    through ``%z`` instead, the date keeps its ``+00:00``: every reader takes a stamp without a zone as UTC, and two
    entries then sort by their instants and not by the way each was written (T-390).

    Args:
        date_text: The date as the feed wrote it.

    Returns:
        The same date with the zone name replaced by ``+00:00``, or unchanged when it names no such zone.
    """
    return _UTC_ZONE_NAME.sub("+00:00", date_text)
