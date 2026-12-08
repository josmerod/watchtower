"""Ars Technica RSS ETL

Parses Ars Technica RSS to collect deep technical analysis articles.
Outputs canonical latest JSON/CSV under data/news/.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, and nothing held a timeout on the socket. A failed
request is logged with its cause (the HTTP status, or the class of the exception:
never the address) and ends the run; the previous file is kept. The fetch had no
retry loop; it has the one of the family now, because a connection error, a
timeout, a 429 and a 5xx are worth another attempt (three attempts, five seconds
apart). Any other 4xx, and an answer that carries a challenge, are not.
"""

from __future__ import annotations

import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.etl.news._feed import HEADERS, REQUEST_TIMEOUT, TRANSIENT_ERRORS, host, parse, refusal
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.news.news_get_arstechnica")

FEED_URL = "https://feeds.arstechnica.com/arstechnica/index"
NOTHING_READ_MESSAGE = "Ars Technica ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept"


class ArsTechnicaFeedUnavailable(RuntimeError):
    """The feed could not be read. The message names the host and the cause: never the address."""


def _fetch_feed(url: str, label: str, max_retries: int, retry_delay: int) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``retry_delay`` seconds between two, ``max_retries`` attempts at most.

    Args:
        url: The address of the feed. It is asked for and never logged.
        label: What names the feed in the log: its host.
        max_retries: Attempts at most.
        retry_delay: Seconds between two attempts.

    Returns:
        The feed, parsed.

    Raises:
        ArsTechnicaFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
            status, or the class of the exception.
    """
    cause = ""
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except TRANSIENT_ERRORS as exc:
            cause, again = type(exc).__name__, True
        except requests.RequestException as exc:
            cause, again = type(exc).__name__, False
        else:
            verdict = refusal(response)
            if verdict is None:
                return parse(response)
            cause, again = verdict
        if not again or attempt == max_retries:
            break
        logger.warning(f"Attempt {attempt}/{max_retries} failed for {label}: {cause}; trying again in {retry_delay} seconds")
        time.sleep(retry_delay)
    logger.error(f"Error fetching {label} after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise ArsTechnicaFeedUnavailable(f"{label}: {cause}")


def _parse_date(date_str: str | None) -> str | None:
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %z").isoformat()
    except (ValueError, TypeError, OverflowError):
        try:
            return datetime.fromisoformat(date_str.replace("Z", "+00:00")).isoformat()
        except (ValueError, TypeError, OverflowError):
            return date_str


def fetch_arstechnica(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """The posts of the feed, in its order.

    Args:
        max_retries: Attempts at most when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        The posts.

    Raises:
        ArsTechnicaFeedUnavailable: When no attempt gave the feed. The run ends there, and the previous file is kept.
    """
    logger.info(f"Fetching Ars Technica RSS: {FEED_URL}")
    entries: list[dict[str, Any]] = []
    try:
        feed = _fetch_feed(FEED_URL, host(FEED_URL), max_retries, retry_delay)
    except ArsTechnicaFeedUnavailable as e:  # the message is the host and the cause: never the address
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Failed to fetch Ars Technica RSS: {type(e).__name__}")
        raise

    for entry in getattr(feed, "entries", []) or []:
        summary = getattr(entry, "summary", "")
        summary_text = re.sub(r"<[^>]+>", "", summary).strip() if summary else ""
        tags = [t.term for t in getattr(entry, "tags", []) if hasattr(t, "term")]
        entries.append(
            {
                "source": "arstechnica",
                "source_category": "tech_news",
                "title": getattr(entry, "title", ""),
                "link": getattr(entry, "link", ""),
                "published": _parse_date(getattr(entry, "published", None)),
                "summary": summary_text,
                "author": getattr(entry, "author", ""),
                "categories": tags,
                "guid": getattr(entry, "id", getattr(entry, "guid", "")),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "arstechnica",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )

    logger.info(f"Retrieved {len(entries)} Ars Technica posts")
    return entries


def save_arstechnica(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No Ars Technica entries to save")
        return

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "news")
    ensure_directories([output_dir])

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"arstechnica_{ts}.json")
    csv_file = os.path.join(output_dir, f"arstechnica_{ts}.csv")
    latest_json = os.path.join(output_dir, "arstechnica_latest.json")
    latest_csv = os.path.join(output_dir, "arstechnica_latest.csv")

    for path in (json_file, latest_json):
        write_json_whole(path, entries)

    if entries:
        import csv

        flat: list[dict[str, Any]] = []
        for e in entries:
            r = e.copy()
            if isinstance(r.get("categories"), list):
                r["categories"] = ", ".join(r["categories"])
            flat.append(r)
        fieldnames = list(flat[0].keys())
        for path in (csv_file, latest_csv):
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(flat)

    logger.info("Saved Ars Technica latest and timestamped outputs")


def main():
    logger.info("Starting Ars Technica ETL")
    entries = fetch_arstechnica()
    if not entries:
        logger.error(NOTHING_READ_MESSAGE)
        raise RuntimeError(NOTHING_READ_MESSAGE)
    save_arstechnica(entries)
    logger.info("Ars Technica ETL complete")


if __name__ == "__main__":
    main()
