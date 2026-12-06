"""Fetches the bundles active now on GG.deals through its API (``GGDEALS_API_KEY``).

GG.deals documents the API of its site on its own pages. ``GET https://api.gg.deals/v1/bundles/active/`` answers
"all currently active bundles, paginated": each with its title, the news article that presents it (``url``, null
when none was published), when it starts (``dateFrom``, UTC) and when it ends (``dateTo``, null when no end is
known), and its tiers, each with a price, a currency and the games it holds. Nothing else the API offers fits this
repository without identifiers from elsewhere, so this is what is read, for Spain (``region=es``).

The key is the ``key`` query parameter: the API takes it in no header, so it travels in the address of every
request, and the ``next`` and ``previous`` addresses of every answer repeat it. Both are handled as the secret
they are:

- the log names the address without its query, a status, a count or the class of an exception: never the address
  of a request, never ``next`` nor ``previous``, and never a message of the API (a number says what went wrong);
- an exception of the HTTP library quotes the address, so it is handled where it is raised and never leaves
  ``fetch_page``;
- of the address of the next page only the values of ``cursor`` and ``offset`` are taken, to ask the same address
  again: it is never requested as it came and never kept;
- urllib3 writes the request line, key included, at DEBUG: its logger is kept at INFO for the run.

Without ``GGDEALS_API_KEY`` the run skips: one line in the log, the exit code 0, nothing written; the line is a
warning when ``ggdeals_bundles.json`` is still there from a run that had the key, because that file has outlived
its key and nothing renews it. With a key the API refuses (429 included), does not answer, or answers no page of
bundles, the run fails: the exit code tells the scheduler so, and the previous file stays. A page that lists
bundles and not one can be recorded fails the run the same way (the rule of T-394 for the key-shop trackers). A
page that lists no bundle over a count of 0 is an answer: an empty list is written, as the ABTorrents ETL writes
one, because the file is the list of the bundles active now.

At most ``MAX_PAGES`` pages are read a run (each request counts as one record of the quota, whatever it holds:
100 a minute and 1,000 an hour), which is five requests every two hours. When the API counts more bundles than
were read, a WARNING names the two numbers.

What is written is ``data/games/ggdeals_bundles.json``: a list with one record per bundle, in the order of the
API, with the columns the Packs subtab of Games reads (``load_bundles_data``) and the tiers as they came. The link
is kept exactly as the API gives it, whatever it carries: its terms forbid altering, replacing or removing its
referral and affiliate links. They also ask for the credit, which the subtab gives. Nothing republishes the file:
the dashboard shows the bundles and links back to GG.deals.

Usage:
    uv run python src/etl/games/games_get_ggdeals_bundles.py
"""

import hashlib
import logging
import os
import sys
import traceback
from types import TracebackType
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

import requests

from src.etl.games.games_tracker_common import (
    HEADERS,
    REQUEST_TIMEOUT,
    SourceError,
    note_run_without_key,
    previous_records,
    to_amount,
    tracker_paths,
    utc_now_iso,
)
from src.utils.file_system import ensure_directories, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.games.games_get_ggdeals_bundles")

ENV_KEY = "GGDEALS_API_KEY"
API_URL = "https://api.gg.deals/v1/bundles/active/"
SHOP = "GG.deals"
OUTPUT_NAME = "ggdeals_bundles"
REGION = "es"
MAX_PAGES = 5  # pages a run reads: five requests of the quota every two hours
MAX_GAMES_LISTED = 60  # the titles a record lists; ``items_count`` holds the true number
ID_LENGTH = 16  # hex characters of the id of a bundle
QUOTA_HEADER = "x-ratelimit-remaining"


class Page(NamedTuple):
    """What one page of the answer holds, without its addresses: ``next`` and ``previous`` carry the key."""

    bundles: list[dict[str, Any]]
    total: int | None  # ``totalCount``: None when the API states no number
    remaining: int | None  # the requests left, when the quota header states a number
    following: tuple[str | None, str | None] | None  # the cursor and the offset of the next page; None on the last page


def page_url() -> str:
    """The address asked, without the key: the one line a log may hold."""
    return f"{API_URL}?region={REGION}"


def _integer(value: Any) -> int | None:
    """An int as the API states it; None for anything else, a bool included."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _next_page(address: Any) -> tuple[str | None, str | None] | None:
    """The cursor and the offset the address of the next page names; None when there is no next page.

    Only those two values are taken out of the address. The address itself is neither requested nor kept: it
    carries the key, and whatever else the API adds to it is its own business.
    """
    if address is None:
        return None
    if not isinstance(address, str):
        raise SourceError(f"{page_url()}: the address of the next page is not a string ({type(address).__name__})")
    try:
        query = parse_qs(urlsplit(address).query)
    except ValueError:
        raise SourceError(f"{page_url()}: the address of the next page cannot be read") from None
    cursor = query["cursor"][0] if "cursor" in query else None
    offset = query["offset"][0] if "offset" in query else None
    if cursor is None and offset is None:
        # The list goes on and the address says how to ask for the rest in no way read here: ``cursor`` and
        # ``offset`` are never built on this side, so the run stops and says so
        raise SourceError(f"{page_url()}: the address of the next page names neither a cursor nor an offset")
    return cursor, offset


def fetch_page(api_key: str, cursor: str | None = None, offset: str | None = None) -> Page:
    """Ask the API for one page of the active bundles; SourceError when it refused, did not answer, or answered no list of bundles.

    The key travels in the query string, as the API documents. No message here repeats the address of a failed
    request or the exception it raised: both would carry the key into the logs.
    """
    params: dict[str, str] = {"key": api_key, "region": REGION}
    if cursor is not None:
        params["cursor"] = cursor
    if offset is not None:
        params["offset"] = offset
    try:
        response = requests.get(API_URL, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise SourceError(f"{page_url()}: no answer ({type(exc).__name__})") from None
    if response.status_code != 200:
        hints = {401: ", the key was not accepted", 403: ", the key was not accepted", 429: ", the API is limiting this key"}
        raise SourceError(f"{page_url()}: HTTP {response.status_code}{hints.get(response.status_code, '')}")
    try:
        payload = response.json()
    except ValueError:
        raise SourceError(f"{page_url()}: the answer is not JSON") from None
    if not isinstance(payload, dict):
        raise SourceError(f"{page_url()}: the answer is not an object ({type(payload).__name__})")
    data = payload.get("data")
    if payload.get("success") is not True:
        # The words of the API are not repeated (``message`` may quote the request); its code is a number
        code = _integer(data.get("code")) if isinstance(data, dict) else None
        raise SourceError(f"{page_url()}: the API answered success false (code {code if code is not None else 'unknown'})")
    if not isinstance(data, dict):
        raise SourceError(f"{page_url()}: the answer holds no data object ({type(data).__name__})")
    listed = data.get("bundles")
    if not isinstance(listed, list):
        raise SourceError(f"{page_url()}: the answer holds no list of bundles ({type(listed).__name__})")
    bundles = [bundle for bundle in listed if isinstance(bundle, dict)]
    if listed and not bundles:
        # The list holds entries and not one is a bundle: nothing was read (an empty list is an answer)
        raise SourceError(f"{page_url()}: the list holds {len(listed)} entries and none is an object")
    remaining = response.headers.get(QUOTA_HEADER, "")
    return Page(bundles, _integer(data.get("totalCount")), int(remaining) if remaining.isdecimal() else None, _next_page(data.get("next")))


def bundle_id(title: str, date_from: str | None) -> str:
    """A stable id for a bundle: the API gives none, so it is the sha 256 of its title and its start, in hex."""
    return hashlib.sha256(f"{title}{date_from or ''}".encode()).hexdigest()[:ID_LENGTH]


def _text(bundle: dict[str, Any], field: str) -> str | None:
    """A field of the bundle that should be a string; None when it is empty or of another type."""
    value = bundle.get(field)
    return value if isinstance(value, str) and value else None


def build_record(bundle: dict[str, Any]) -> dict[str, Any] | None:
    """One bundle as the Packs subtab reads it; None, with a line, when it has no title or no tier.

    The price is the lowest of the tiers, taken among the tiers of the first priced one's currency so that no
    amount is compared with one in another currency. ``items_count`` is the number of distinct games across the
    tiers and ``games`` the first ``MAX_GAMES_LISTED`` of their titles.
    """
    title = bundle.get("title")
    if not isinstance(title, str) or not title.strip():
        logger.warning("GG.deals: a bundle is not recorded: it has no title")
        return None
    raw_tiers = bundle.get("tiers")
    tiers = [tier for tier in raw_tiers if isinstance(tier, dict)] if isinstance(raw_tiers, list) else []
    if not tiers:
        logger.warning(f"GG.deals: {title} is not recorded: it has no tiers")
        return None

    kept: list[dict[str, Any]] = []
    titles: list[str] = []
    seen: set[str] = set()
    nameless = 0
    priced: list[tuple[float, str | None]] = []
    for tier in tiers:
        raw_games = tier.get("games")
        games = [game for game in raw_games if isinstance(game, dict)] if isinstance(raw_games, list) else []
        for game in games:
            name = game.get("title")
            if isinstance(name, str) and name.strip():
                if name not in seen:
                    seen.add(name)
                    titles.append(name)
            else:
                nameless += 1
        amount = to_amount(tier.get("price"))
        if amount is not None:
            priced.append((amount, _text(tier, "currency")))
        kept.append({"price": tier.get("price"), "currency": tier.get("currency"), "games_count": tier.get("gamesCount"), "games": [{"title": game.get("title"), "url": game.get("url")} for game in games]})
    if nameless:
        logger.warning(f"GG.deals: {title}: {nameless} of its games have no title and are not counted")

    price = currency = None
    if priced:
        currency = priced[0][1]
        price = f"{min(amount for amount, in_currency in priced if in_currency == currency):.2f}"
    started = _text(bundle, "dateFrom")
    record: dict[str, Any] = {
        "title": title,
        "link": _text(bundle, "url"),
        "store": SHOP,
        "price": price,
        "currency": currency,
        "items_count": len(titles),
        "games": titles[:MAX_GAMES_LISTED],
        "published": started,
        "bundle_id": bundle_id(title, started),
        "start_date": started,
        "tiers": kept,
    }
    if _text(bundle, "dateTo") is not None:
        record["end_date"] = bundle["dateTo"]  # as it came
    return record


def stamp(records: list[dict[str, Any]], previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Add ``first_seen_at`` (kept from *previous* for a bundle already seen) and ``last_seen_at``, as the trackers stamp theirs."""
    first_seen = {str(row["bundle_id"]): row["first_seen_at"] for row in previous if row.get("bundle_id") is not None and row.get("first_seen_at")}
    for row in records:
        row["first_seen_at"] = first_seen.get(str(row["bundle_id"]), now_iso)
        row["last_seen_at"] = now_iso
    return records


def collect(api_key: str, previous: list[dict[str, Any]], now_iso: str) -> list[dict[str, Any]]:
    """Read the active bundles, page by page, and build the records; the key goes into the requests and into nothing else.

    At most ``MAX_PAGES`` pages: the cursor of a page comes from the address of the page before, and a run stops
    at the page that names none. SourceError when bundles are listed and not one could be recorded: nothing was
    read then, and ``save`` would write an empty list over the previous file with the exit code 0 (T-394).
    """
    records: list[dict[str, Any]] = []
    listed = 0
    pages = 0
    total: int | None = None
    remaining: int | None = None
    following: tuple[str | None, str | None] | None = None
    for _ in range(MAX_PAGES):
        pages += 1
        page = fetch_page(api_key, *(following or (None, None)))
        listed += len(page.bundles)
        total = page.total if page.total is not None else total
        remaining = page.remaining if page.remaining is not None else remaining
        for bundle in page.bundles:
            record = build_record(bundle)
            if record is not None and record["bundle_id"] not in {row["bundle_id"] for row in records}:
                records.append(record)
        following = page.following
        if following is None:
            break
    if listed and not records:
        raise SourceError(f"{page_url()}: {listed} bundles are listed and none could be recorded")
    if not listed and (total or 0) > 0:
        raise SourceError(f"{page_url()}: the API counts {total} active bundles and its page lists none")
    count = f"{len(records)} bundle{'s' if len(records) != 1 else ''} in {pages} page{'s' if pages != 1 else ''}"
    if total is not None and total > len(records):
        logger.warning(f"GG.deals: the API counts {total} active bundles and this run read {len(records)}: {listed} listed in {pages} page{'s' if pages != 1 else ''} (a run reads at most {MAX_PAGES} pages)")
    if following is not None:
        logger.warning(f"GG.deals: the list goes on past the {MAX_PAGES} pages a run reads")
    logger.info(f"GG.deals: {count}" + (f", the API counts {total}" if total is not None else "") + (f", {remaining} requests left in the hour" if remaining is not None else ""))
    if not records:
        logger.info("GG.deals: no bundle is active now; an empty list is written")
    return stamp(records, previous, now_iso)


def save(records: list[dict[str, Any]], name: str) -> None:
    """Write the records to data/games/<name>.json, whole or not at all; OSError when the file could not be written."""
    json_path, _ = tracker_paths(name)
    ensure_directories(["data/games"])
    write_json_whole(json_path, records)
    logger.info(f"{name}.json: {len(records)} records")


def _traceback_of(error: BaseException, api_key: str) -> tuple[type[BaseException], BaseException, TracebackType | None] | None:
    """What ``exc_info`` takes for an exception: its own traceback, or None when the text of it, causes included, names the key.

    A traceback prints that text again, as the exception was raised.
    """
    if api_key in "".join(traceback.format_exception(error)):
        return None
    return (type(error), error, error.__traceback__)


def main() -> None:
    """Read the active bundles and write the file; the exit code tells the scheduler whether the file is fresh."""
    api_key = os.getenv(ENV_KEY)
    if not api_key:
        note_run_without_key("GG.deals bundles", ENV_KEY, OUTPUT_NAME)
        return  # one line and the exit code 0: a user who has not opted in has no failed run to look at
    logger.info("Starting GG.deals bundles ETL")
    logging.getLogger("urllib3").setLevel(logging.INFO)  # its DEBUG lines repeat the request line, and the key is in it
    try:
        records = collect(api_key, previous_records(OUTPUT_NAME), utc_now_iso())
    except SourceError as e:
        # A source that refused (a key it does not take included) or did not answer: a failed run, not a quiet one
        logger.error(f"GG.deals bundles ETL failed: {e}")
        sys.exit(1)
    except Exception as e:  # broad by design: whole-pipeline wrapper (fetch + parse)
        # The message with the key replaced. A traceback prints the message again as the exception raised it, so it
        # goes in only when nothing of the exception, its causes included, names the key
        logger.error(f"GG.deals bundles ETL failed: {type(e).__name__}: {str(e).replace(api_key, '<key>')}", exc_info=_traceback_of(e, api_key))
        sys.exit(1)
    try:
        save(records, OUTPUT_NAME)
    except OSError as e:
        logger.error(f"GG.deals bundles ETL failed: {OUTPUT_NAME}.json could not be written: {e}")
        sys.exit(1)
    logger.info("GG.deals bundles ETL completed")


if __name__ == "__main__":
    main()
