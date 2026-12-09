"""Self-Hosted News ETL — self-hosting and homelab news aggregator.

Aggregates RSS feeds covering self-hosted applications, homelab tools, and
open-source infrastructure for the Technology Radar tab's Self-Hosting
column:
- selfh.st (curated self-hosted app news)
- LinuxServer.io blog (the docker images that power most homelabs)

Two feeds go into one file. A feed whose request fails, or that answers with
no entry, costs that feed alone: the file of the run keeps the entries that
feed had in the previous ``selfhosted_latest.json``, with their dates as they
are, and a warning says how many were kept and which of the two it was, or
that the previous file held none of it (T-413, T-438). A run where no feed
gave an entry fails and keeps the previous file.

Usage:
    uv run python -m src.etl.news.news_get_selfhosted

Output:
    data/selfhosted/selfhosted_latest.json
"""

import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news._feed import kept_of_missing_feeds
from src.exceptions.base import error_text
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_selfhosted")

RSS_FEEDS: list[dict[str, str]] = [
    {"url": "https://selfh.st/rss/", "platform": "selfh.st", "source": "selfhosted"},
    {"url": "https://www.linuxserver.io/blog.rss", "platform": "linuxserver.io", "source": "linuxserver"},
]
OUTPUT_DIR = os.path.join("data", "selfhosted")
LATEST_FILE = "selfhosted_latest.json"
# How the warning of a feed that gave nothing ends, by the way it gave nothing (T-413).
COULD_NOT_BE_READ = "the feed could not be read in this run"
GAVE_NO_ENTRY = "the feed gave no entry in this run"


def fetch_selfhosted_feed(missing: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Fetch and parse all self-hosting RSS feeds, merged and date-sorted.

    Args:
        missing: A dict the caller owns. Each feed that gave no entry in this run, because its request failed or because
            it answered with nothing, gets an item: its platform, and the words that end its warning, for
            ``keep_missing_feeds`` (T-413). Nothing is written when it is None.

    Returns:
        The entries that were read, newest first.
    """
    all_entries: list[dict[str, Any]] = []
    for feed_info in RSS_FEEDS:
        try:
            entries = _fetch_single_feed(feed_info)
        except requests.RequestException:
            # logged by the feed: one feed down costs that feed alone, and main() fails the run when nothing at all was read
            if missing is not None:
                missing[feed_info["platform"]] = COULD_NOT_BE_READ
            continue
        if not entries and missing is not None:
            missing[feed_info["platform"]] = GAVE_NO_ENTRY  # an answer with no entry gives none either; the line of INFO of the feed says how many it read
        all_entries.extend(entries)

    # Newest first across feeds; entries without a parseable date sort last.
    all_entries.sort(key=lambda e: e.get("published") or "", reverse=True)
    logger.info(f"Retrieved {len(all_entries)} items across {len(RSS_FEEDS)} self-hosting feeds")
    return all_entries


@with_retry
def _fetch_single_feed(feed_info: dict[str, str]) -> list[dict[str, Any]]:
    """Fetch one RSS feed and normalize its entries."""
    url, platform, source = feed_info["url"], feed_info["platform"], feed_info["source"]
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching {platform} RSS feed from {url}")
    try:
        response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"{platform} feed parse warning: {error_text(feed.bozo_exception)}")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch {platform} feed: {type(exc).__name__}")
        raise

    for entry in feed.entries:
        published_raw = entry.get("published", "")
        published = _parse_date(published_raw)
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = re.sub(r"<[^>]+>", "", entry.summary).strip()
        entries.append(
            {
                "source": source,
                "source_category": "self_hosting",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary,
                "author": getattr(entry, "author", ""),
                "categories": [t.term for t in getattr(entry, "tags", []) if hasattr(t, "term")],
                "guid": entry.get("id", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": platform,
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from {platform} RSS feed")
    return entries


def _parse_date(published_raw: str) -> str:
    """Parse an RSS date string to ISO format, falling back to the raw value.

    A date that ends in a zone name of the table (``GMT``, ``UT``, ``CET``) keeps its offset, on every machine (T-390, T-482). One that ends
    in any other zone name stays as it was written, and one line names the zone.
    """
    if not published_raw:
        return ""
    offset_form = zone_name_as_offset(published_raw, logger=logger)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z",):
        try:
            return datetime.strptime(offset_form, fmt).isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(offset_form.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return published_raw


def keep_missing_feeds(entries: list[dict[str, Any]], missing: dict[str, str]) -> list[dict[str, Any]]:
    """The entries of the run with those of the feeds that gave nothing, kept from the previous file (T-413).

    A feed that was down, or that answered with no entry, took its entries out of the file until it gave entries again,
    and the run ended well. Each platform of ``missing`` now gives the entries it has in the previous
    ``selfhosted_latest.json``, as they are there, dates and all. One warning per feed names it and says how many were
    kept, or that the previous file held none of them (T-438): never the address of the feed. A previous file that is
    there and cannot be read whole ends the run with its error before anything is written: the entries it holds of a
    feed that gave nothing are nowhere else (T-496). The previous file is not read while ``missing`` is empty. The
    reading and the warnings are those of the helper of the family.

    Args:
        entries: The entries that were read.
        missing: The platform of each feed that gave nothing in this run, with the words that end its warning.

    Returns:
        ``entries`` with the kept ones, newest first: an entry without a readable date sorts last.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return entries
    previous_file = os.path.join(get_project_root(), OUTPUT_DIR, LATEST_FILE)
    kept = kept_of_missing_feeds(missing, previous_file, by="platform", record="entry", records="entries", logger=logger)
    entries = entries + [entry for its in kept.values() for entry in its]
    # Newest first across feeds; entries without a parseable date sort last.
    entries.sort(key=lambda e: e.get("published") or "", reverse=True)
    return entries


def save_selfhosted_entries(entries: list[dict[str, Any]]) -> None:
    """Persist selfh.st entries to JSON under ``data/selfhosted/``."""
    if not entries:
        logger.info("No selfh.st entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), OUTPUT_DIR)
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"selfhosted_{timestamp}.json")
    latest_json = os.path.join(output_dir, LATEST_FILE)
    for path in (json_file, latest_json):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} selfh.st entries to {latest_json}")


def main() -> None:
    """Run the selfh.st ETL."""
    logger.info("Starting selfh.st RSS ETL")
    try:
        missing: dict[str, str] = {}  # the feeds that gave nothing, and why: their entries of the previous file are kept (T-413)
        entries = fetch_selfhosted_feed(missing)
        if not entries:
            logger.warning("No entries fetched from selfh.st. Exiting.")
            raise RuntimeError("Self-Hosted ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        entries = keep_missing_feeds(entries, missing)  # what was read alone decides whether the run fails: a kept entry never saves it
        save_selfhosted_entries(entries)
        logger.info(f"Selfh.st ETL complete: {len(entries)} articles.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Selfh.st ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
