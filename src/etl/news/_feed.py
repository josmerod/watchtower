"""What the news feeds share: the date of an entry, how a feed is asked for and read, and what a run keeps of a feed that gave nothing.

Internal to ``src.etl.news``: a module imports from here instead of keeping a copy of the helper.
"""

import json
import logging
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT

# ---- The date of an entry ----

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


RFC_2822 = "%a, %d %b %Y %H:%M:%S %z"
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def published_date(published_raw: str) -> str:
    """The publication date of an entry as an ISO stamp: the one date block of TechCrunch and VentureBeat (T-392).

    Three ways, in order: ISO 8601 with an offset; an RFC 2822 date, as RSS writes it; then any other ISO 8601 date and a
    Unix time. A date that names UTC (``GMT``, ``UT``) keeps its ``+00:00``; one written without a zone stays as it is, and
    every reader takes it as UTC; a Unix time is the instant it names, in UTC, and not the clock of the machine.

    Args:
        published_raw: The date as the feed wrote it.

    Returns:
        The date in ISO 8601.

    Raises:
        ValueError: The date is written in no way known here. The caller keeps the raw value and says so.
        TypeError: The date is not text.
        OverflowError, OSError: A Unix time no date can hold.
    """
    # 1. ISO 8601 format (used by modern feeds)
    # The "T" sits at index 10, after YYYY-MM-DD: "T" in the string was true for "Tue" and "Thu" too
    if published_raw[10:11] == "T" and ("+" in published_raw or "-" in published_raw[-6:]):
        try:
            # Handle ISO 8601 with timezone offset
            return datetime.fromisoformat(published_raw).isoformat()
        except ValueError:
            raise ValueError(f"Could not parse ISO format: {published_raw}") from None

    # 2. RFC 2822 format (traditional RSS format). A date that names UTC ("GMT", "UT") keeps its +00:00 (T-390)
    if any(day in published_raw for day in _WEEKDAYS):
        try:
            return datetime.strptime(utc_name_as_offset(published_raw), RFC_2822).isoformat()
        except ValueError:
            return datetime.strptime(published_raw, "%a, %d %b %Y %H:%M:%S %Z").isoformat()

    # 3. Other common formats: a simple ISO format without timezone (a date ending in "Z" takes this branch too: it carries
    # no offset, and fromisoformat reads the "Z" itself on Python 3.11+), then a timestamp
    try:
        return datetime.fromisoformat(published_raw).isoformat()
    except ValueError:
        try:
            return datetime.fromtimestamp(float(published_raw), UTC).isoformat()
        except (ValueError, TypeError):
            raise ValueError(f"Unknown date format: {published_raw}") from None


# ---- Asking for a feed, and reading the answer ----

# The request: the headers feedparser sent while it fetched the feed itself (``Accept`` is its own), under the name Watchtower asks
# in (T-396). Every reader of the family was run once under it on 2026-12-06 and read what it read under the agent it had.
HEADERS = {"User-Agent": WATCHTOWER_USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
# The same request under the user agent feedparser sent while it fetched the feeds itself. Only Good Devs asks under it: one of its
# addresses is the user's to answer for (T-384), so it is never asked to try another agent, and it stays as it has always been read.
# KDnuggets and The New Stack refused the agent of the scrapers on 2026-12-06 (403 from its nginx with an HTML page; 403 from
# Cloudflare with a challenge) and answered to the name of Watchtower as they had answered to this one.
FEEDPARSER_HEADERS = HEADERS | {"User-Agent": feedparser.USER_AGENT}
REQUEST_TIMEOUT = 30  # seconds for one request: a feed that hangs no longer holds the script until the orchestrator's limit
# Worth another attempt: the connection fails, the answer does not come in time, or it is cut while it is read.
TRANSIENT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError)
# Cloudflare's interstitial, named by its own header on an error status. A plain client never passes it, so such an answer is never tried again.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"


def host(url: str) -> str:
    """The name of the server of ``url``: what a failed request names, never the address."""
    return urlsplit(url).hostname or "?"


def refusal(response: requests.Response) -> tuple[str, bool] | None:
    """Why an answer is not the feed asked for, and whether another attempt may get it; ``None`` when it may be the feed.

    The retry policy of the family: a 429 and a 5xx are tried again; any other 4xx is not, nor is a challenge page.

    A challenge page is known by the status and the headers of the answer, and by no title of its body (T-392): Cloudflare's
    header on a 4xx or a 5xx, or a 2xx whose content type says it is an HTML page and that holds no entry. The feed then
    answered nothing, and no attempt gets it. What the parser reads as a feed is one, whatever a server wrote in its content
    type; and an error status without the header keeps the policy of its status, since an error page is the usual shape
    of a 5xx.

    Args:
        response: The answer to the request of a feed.

    Returns:
        The cause, for the log, and whether another attempt is worth it; ``None`` when the answer may be the feed.
    """
    status = response.status_code
    headers = {name.lower(): value for name, value in response.headers.items()}
    if status >= 400 and headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE:
        return f"HTTP {status}, Cloudflare challenge", False
    if status == 429:
        return "HTTP 429, rate limited", True
    if status >= 500:
        return f"HTTP {status}", True
    if status >= 400:
        return f"HTTP {status}", False
    if 200 <= status < 300 and headers.get("content-type", "").split(";", 1)[0].strip().lower() == "text/html" and not parse(response).entries:
        return f"HTTP {status}, Cloudflare challenge", False
    return None


def parse(response: requests.Response) -> feedparser.FeedParserDict:
    """The document of ``response`` as a feed, with what feedparser keeps when it makes the request itself.

    The headers of the answer settle the character set, and where the document came from completes a relative link.
    Given the bytes alone, feedparser leaves a relative link as it is and may read the document in another encoding.

    Args:
        response: The answer to the request of a feed.

    Returns:
        The feed, parsed.
    """
    headers = {name.lower(): value for name, value in response.headers.items()}
    return feedparser.parse(response.content, response_headers=headers | {"content-location": urljoin(response.url, headers.get("content-location", ""))})


# ---- What a run keeps of a feed that gave nothing ----


def kept_of_missing_feeds(
    missing: Mapping[str, str],
    previous_file: str | os.PathLike[str],
    *,
    by: str,
    record: str,
    records: str,
    could_not_read: str,
    logger: logging.Logger,
) -> dict[str, list[dict[str, Any]]]:
    """For each feed that gave nothing in a run, the records the previous file holds of it, and one warning that says what was kept (T-413, T-438).

    A feed that was down, or that answered with nothing, took its records out of the file until it gave some again, and the
    run ended well. Each feed of ``missing`` gets back the records it has in ``previous_file``, as they are there, dates and
    all. One warning per feed names it by its name, never by its address, and says one of two things: how many were kept and
    why the feed gave nothing; or that nothing was kept, why the feed gave nothing, and that the previous file held none of it.

    A previous file that cannot be read gives nothing, and a warning says so by its cause: a run that could read a feed does
    not fail for it. The file is not read while ``missing`` is empty.

    Args:
        missing: Each feed that gave nothing in the run, by the name that names it in the log, with the words that end its
            warning.
        previous_file: The file of the previous run.
        by: The field of a record that names its feed.
        record: What the file holds, in the singular: ``"entry"`` or ``"episode"``, the word of the line when one was kept.
        records: The same in the plural, ``"entries"`` or ``"episodes"``: the word of the other lines.
        could_not_read: How the warning of a previous file that cannot be read begins, as the ETL writes it, up to the
            colon.
        logger: The logger of the ETL: the warnings go out under its name.

    Returns:
        The records kept, by feed, in the order of ``missing``; each feed of ``missing`` has its key.
    """
    if not missing:
        return {}
    previous: Any = []
    try:
        with open(previous_file, encoding="utf-8") as handle:
            previous = json.load(handle)
    except FileNotFoundError:
        pass  # the first run: nothing to keep
    except (OSError, ValueError) as exc:
        # The type of the error alone (T-397).
        logger.warning(f"{could_not_read}: {type(exc).__name__}")
    if not isinstance(previous, list):
        logger.warning(f"{could_not_read}: the file holds no list of {records}")
        previous = []
    kept: dict[str, list[dict[str, Any]]] = {}
    for feed, why in missing.items():
        kept[feed] = [item for item in previous if isinstance(item, dict) and item.get(by) == feed]
        count = len(kept[feed])
        if count:
            logger.warning(f"Kept {count} {record if count == 1 else records} of {feed} from the previous file: {why}")
        else:
            logger.warning(f"Kept nothing of {feed} from the previous file: {why}, and the file held none of its {records}")
    return kept
