"""Google AI Blog RSS ETL Module

Fetches AI research and product updates from the Google AI Blog Atom feed.

Outputs canonical latest JSON and CSV files under data/news/.

Each feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, and nothing held a timeout on the socket. A failed
request is logged with its cause (the HTTP status, or the class of the exception:
never the address). Neither fetch had a retry loop; each has the one of the family
now, because a connection error, a timeout, a 429 and a 5xx are worth another
attempt (three attempts, five seconds apart). Any other 4xx, and an answer that
carries a challenge, are not. One address failing is still not a failed run: the
other is read, as before; the run ends with an error only when neither gives an
entry, and then the previous file is kept.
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

logger = get_logger("GoogleAIBlogETL")


# Use RSS variant to avoid occasional Atom bozo parse errors
FEED_URL = "https://ai.googleblog.com/feeds/posts/default?alt=rss"
FALLBACK_FEED_URL = "https://blog.google/technology/ai/rss/"
NOTHING_READ_MESSAGE = "Google AI Blog ETL read nothing: no entries from the feed or from its fallback; nothing was saved and the previous file is kept"


def _parse_date(date_str: str | None) -> str | None:
    if not date_str:
        return None
    try:
        # Atom often provides updated/published in ISO-like format
        if "T" in date_str:
            # Normalize Z suffix if present
            if date_str.endswith("Z"):
                date_str = date_str[:-1] + "+00:00"
            return datetime.fromisoformat(date_str).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    # Fallbacks for RSS-like strings
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return datetime.strptime(date_str, fmt).isoformat()
        except (ValueError, TypeError, OverflowError):
            continue
    # Give up, return raw
    return date_str


def fetch_google_ai_blog(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """The posts of the primary feed, or those of the fallback when the primary one gives nothing.

    Args:
        max_retries: Attempts at most per address when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        The posts, in the order of the feed; none when neither address gave an entry. The run ends then, and the
        previous file is kept.
    """
    entries: list[dict[str, Any]] = []
    for url in (FEED_URL, FALLBACK_FEED_URL):
        logger.info(f"Fetching Google AI Blog feed: {url}")
        try:
            feed = _fetch_feed(url, host(url), max_retries, retry_delay)
            if getattr(feed, "bozo", False):
                logger.warning(f"Feed parse error: {getattr(feed, 'bozo_exception', 'unknown')}")
        except GoogleAIBlogFeedUnavailable as e:  # the message is the host and the cause: never the address
            logger.error(f"Failed to fetch Google AI Blog feed: {e}")
            continue

        if getattr(feed, "entries", []) and len(feed.entries) > 0:
            selected_feed = feed
            break
    else:
        selected_feed = None

    if not selected_feed:
        return entries

    for entry in getattr(selected_feed, "entries", []) or []:
        # Extract summary/content
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = entry.summary
        elif hasattr(entry, "content") and entry.content:
            if isinstance(entry.content, list) and entry.content:
                summary = entry.content[0].get("value", "")
            else:
                summary = str(entry.content)
        # Strip HTML
        if summary:
            summary = re.sub(r"<[^>]+>", "", summary).strip()

        entry_data = {
            "source": "google_ai_blog",
            "source_category": "ai_research",
            "title": getattr(entry, "title", ""),
            "link": getattr(entry, "link", ""),
            # The date the post went out; the date of its last change only when the feed carries no other (T-397)
            "published": _parse_date(getattr(entry, "published", None) or getattr(entry, "updated", None)),
            "summary": summary,
            "author": getattr(entry, "author", ""),
            "categories": [t.term for t in getattr(entry, "tags", []) if hasattr(t, "term")],
            "guid": getattr(entry, "id", getattr(entry, "guid", "")),
            "fetched_at": datetime.now(UTC).isoformat(),
            "platform": "google_ai_blog",
            "content_type": "ai_blog_post",
            "language": "en",
            "region": "global",
        }
        entries.append(entry_data)

    logger.info(f"Retrieved {len(entries)} Google AI Blog posts")
    return entries


class GoogleAIBlogFeedUnavailable(RuntimeError):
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
        GoogleAIBlogFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise GoogleAIBlogFeedUnavailable(f"{label}: {cause}")


def save_google_ai_blog(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No Google AI Blog entries to save")
        return

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "news")
    ensure_directories([output_dir])

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"google_ai_blog_{ts}.json")
    csv_file = os.path.join(output_dir, f"google_ai_blog_{ts}.csv")
    latest_json = os.path.join(output_dir, "google_ai_blog_latest.json")
    latest_csv = os.path.join(output_dir, "google_ai_blog_latest.csv")

    write_json_whole(json_file, entries)
    write_json_whole(latest_json, entries)

    # Save CSV (flatten lists)
    if entries:
        import csv

        flat_entries: list[dict[str, Any]] = []
        for e in entries:
            row = e.copy()
            for field in ("categories",):
                if isinstance(row.get(field), list):
                    row[field] = ", ".join(row[field])
            flat_entries.append(row)

        fieldnames = list(flat_entries[0].keys())
        for path in (csv_file, latest_csv):
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(flat_entries)

    logger.info(f"Saved Google AI Blog to {json_file} and {csv_file}; latest updated")


def main():
    logger.info("Starting Google AI Blog ETL")
    entries = fetch_google_ai_blog()
    if not entries:
        logger.error(NOTHING_READ_MESSAGE)
        raise RuntimeError(NOTHING_READ_MESSAGE)
    save_google_ai_blog(entries)
    logger.info("Google AI Blog ETL complete")


if __name__ == "__main__":
    main()
