"""What the news feeds share: the date of an entry, how a feed is asked for and read, and what a run keeps of a feed that gave nothing.

Internal to ``src.etl.news``: a module imports from here instead of keeping a copy of the helper. The readers of other
packages that merge several feeds into one file keep through :func:`kept_of_missing_feeds` as well (T-519).
"""

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.previous_file import read_previous
from src.utils.datetime_utils import zone_name_as_offset

# ---- The date of an entry ----

# A date that ends in a zone name ("Sat, 05 Dec 2026 10:00:00 GMT") is read with the offset of the name, through the table of
# ``src/utils/datetime_utils.py``: no module reads a name with ``%Z``, which knows the zone of the machine alone (T-390, T-482).

RFC_2822 = "%a, %d %b %Y %H:%M:%S %z"
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def published_date(published_raw: str) -> str:
    """The publication date of an entry as an ISO stamp: the one date block of TechCrunch and VentureBeat (T-392).

    Three ways, in order: ISO 8601 with an offset; an RFC 2822 date, as RSS writes it; then any other ISO 8601 date and a
    Unix time. A date that ends in a zone name of the table (``GMT``, ``UT``, ``CET``) keeps its offset; one written without a
    zone stays as it is, and every reader takes it as UTC; a Unix time is the instant it names, in UTC, and not the clock of
    the machine.

    Args:
        published_raw: The date as the feed wrote it.

    Returns:
        The date in ISO 8601.

    Raises:
        ValueError: The date is written in no way known here, or ends in a zone name that is not read here. The caller keeps
            the raw value and says so.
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

    # 2. RFC 2822 format (traditional RSS format). A date that ends in a zone name of the table keeps its offset (T-390, T-482)
    if any(day in published_raw for day in _WEEKDAYS):
        try:
            return datetime.strptime(zone_name_as_offset(published_raw), RFC_2822).isoformat()
        except ValueError:
            raise ValueError(f"Could not parse RFC 2822 date: {published_raw}") from None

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
    logger: logging.Logger,
    under: str | None = None,
    named: Mapping[str, str] | None = None,
    drop: Callable[[dict[str, Any]], bool] | None = None,
    etl_name: str | None = None,
    phase: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """For each feed that gave nothing in a run, the records the previous file holds of it, and one warning that says what was kept (T-413, T-438).

    A feed that was down, or that answered with nothing, took its records out of the file until it gave some again, and the
    run ended well. Each feed of ``missing`` gets back the records it has in ``previous_file``, as they are there, dates and
    all. One warning per feed names it by its name, never by its address, and says one of three things: how many were kept,
    and why the feed gave nothing; that nothing was kept, why the feed gave nothing, and that the previous file held none of
    it; or that nothing was kept because the run gives again what the file held of it (``drop``). The count is of what stays
    in the file.

    A previous file that is there and cannot be read whole ends the reading with ``ETLError`` before anything is written
    (T-496): the records it holds of a feed that gave nothing are nowhere else, and the next file would go without them. No
    file at all is the first run: nothing is kept, and each feed says so. The file is not read while ``missing`` is empty.

    Args:
        missing: Each feed that gave nothing in the run, by the value its records carry under ``by``, with the words that end
            its warning.
        previous_file: The file of the previous run.
        by: The field of a record that names its feed.
        record: What the file holds, in the singular: ``"entry"`` or ``"episode"``, the word of the line when one was kept.
        records: The same in the plural, ``"entries"`` or ``"episodes"``: the word of the other lines.
        logger: The logger of the ETL: the warnings go out under its name.
        under: The key the file keeps its records under (``{"items": [...]}``, the envelope of the security feed), None for a
            file that is a list (T-519).
        named: For a feed of ``missing``, the name it takes in its warning when its records name it otherwise: a feed
            configured without a name names itself in the file by its address, and no line says one (T-519).
        drop: For a record of the previous file, whether the run gives it again through another feed (a story cross-posted to
            two communities, one that runs in several editions): it is left out and not counted. None keeps every record.
        etl_name: The name the base class gives its ETL, for the context of the error; None for a plain module.
        phase: The stage that reads the file, for the same context.

    Returns:
        The records kept, by feed, in the order of ``missing``; each feed of ``missing`` has its key.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return {}
    previous = read_previous(previous_file, what=f"list of {records}", shape=dict if under else list, each=dict, logger=logger, etl_name=etl_name, phase=phase, under=under)
    held: list[dict[str, Any]] = (previous or {}).get(under, []) if under else previous or []
    kept: dict[str, list[dict[str, Any]]] = {}
    for feed, why in missing.items():
        of_feed = [item for item in held if item.get(by) == feed]
        kept[feed] = [item for item in of_feed if not (drop and drop(item))]
        name = (named or {}).get(feed, feed)
        count, again = len(kept[feed]), len(of_feed) - len(kept[feed])
        if count:
            more = f"; another feed gives again {again} {record if again == 1 else records} of them" if again else ""
            logger.warning(f"Kept {count} {record if count == 1 else records} of {name} from the previous file: {why}{more}")
        elif again:
            logger.warning(f"Kept nothing of {name} from the previous file: {why}, and another feed gives again what the file held of it")
        else:
            logger.warning(f"Kept nothing of {name} from the previous file: {why}, and the file held none of its {records}")
    return kept


def each_feed_in_its_place(records: list[dict[str, Any]], kept: Mapping[str, list[dict[str, Any]]], feeds: Iterable[str], by: str) -> list[dict[str, Any]]:
    """``records`` with those of ``kept``: each feed where it stands in ``feeds``, as in a run where every feed answered (T-519).

    A file that goes by feed, and not by date, keeps its order when a feed gave nothing: the records the previous file holds
    of it take the place its own would. The feeds are those of ``feeds`` that are in the file, in its order, and then any other.
    """
    by_feed: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_feed.setdefault(str(record.get(by)), []).append(record)
    by_feed.update(kept)  # a feed that gave nothing has no record of this run: its kept records are all its place holds
    order = [feed for feed in feeds if feed in by_feed]  # ``feeds`` is walked once: it may be a generator
    return [record for feed in order + [feed for feed in by_feed if feed not in order] for record in by_feed[feed]]
