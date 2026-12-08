"""Unraid Forums ETL — official announcements from the Unraid forum.

Fetches the Invision "Announcements Latest Topics" feed exposed by the News &
Announcements forum (id 7, discovered in the T-075 probe via the forum page's
``<link rel="alternate">``). The forum lives at forums.unraid.net and runs
Invision Community, so focused per-forum feeds use the /forum/{id}-{slug}.xml/
pattern — the old /rss/1-all-unraid-topics.xml/ aggregate mixed in every
support thread, which was noise; announcements (releases, betas, RCs) are the
signal for the homelab/Unraid angle the dashboard runs on. If the focused
feed fails or comes back empty, the ETL falls back to the all-topics feed so
the radar column degrades instead of going dark.

Usage:
    uv run python -m src.etl.news.news_get_unraid_forums

Output:
    data/news/unraid_forums_latest.json (+ timestamped snapshot)
"""

import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.exceptions.base import error_text
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_unraid_forums")

# Primary: News & Announcements forum (forum id 7). Fallback: full aggregate.
NEWS_FEED_URL = "https://forums.unraid.net/forum/7-announcements.xml/"
ALL_TOPICS_FEED_URL = "https://forums.unraid.net/rss/1-all-unraid-topics.xml/"

# Keep the persisted file lean — the radar column shows at most 25 per source.
MAX_ITEMS = 25


def _fetch_feed(url: str, feed_name: str) -> list[dict[str, Any]]:
    """Fetch and normalize one Invision RSS feed into raw feedparser entries.

    Args:
        url: The address of the feed. It is asked for, and never named at WARNING or above.
        feed_name: What names the feed in the log: ``announcements`` or ``all-topics``, as the lines of a failed request
            say it (T-446).
    """
    logger.info(f"Fetching Unraid feed {url}")
    response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if feed.bozo:
        # The class of the error, and its message when it quotes no address (T-410)
        logger.warning(f"Feed parse warning for the Unraid {feed_name} feed: {error_text(feed.bozo_exception)}")
    return list(feed.entries)


def _to_entry(entry: Any, feed_name: str) -> dict[str, Any]:
    """Normalize one feedparser entry to the persisted record shape."""
    published = _parse_date(entry.get("published", ""))
    summary = ""
    if hasattr(entry, "summary") and entry.summary:
        summary = re.sub(r"<[^>]+>", "", entry.summary).strip()
    author = ""
    if hasattr(entry, "author") and entry.author:
        author = entry.author
    return {
        "source": "unraid_forums",
        "source_category": "self_hosting",
        "title": entry.get("title", ""),
        "link": entry.get("link", ""),
        "published": published,
        "summary": summary[:500],
        "author": author,
        "categories": [t.get("term", "") for t in getattr(entry, "tags", [])],
        "guid": entry.get("id", ""),
        "fetched_at": datetime.now(UTC).isoformat(),
        "platform": "forums.unraid.net",
        "content_type": "forum_thread",
        "feed": feed_name,
        "language": "en",
        "region": "global",
    }


@with_retry
def fetch_unraid_forums() -> list[dict[str, Any]]:
    """Fetch Unraid forum entries: announcements first, all-topics as fallback."""
    entries: list[dict[str, Any]] = []
    feed_url, feed_name = NEWS_FEED_URL, "announcements"
    try:
        raw_entries = _fetch_feed(feed_url, "announcements")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch the Unraid announcements feed: {type(exc).__name__}")
        raw_entries = []

    if not raw_entries:
        logger.warning("Announcements feed empty or unreachable — falling back to the all-topics feed.")
        feed_url, feed_name = ALL_TOPICS_FEED_URL, "all-topics"  # the name the log gives it, and the one the entries keep in their "feed"
        try:
            raw_entries = _fetch_feed(feed_url, "all-topics")
        except requests.RequestException as exc:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Could not fetch the Unraid all-topics feed either: {type(exc).__name__}")
            raise

    for entry in raw_entries[:MAX_ITEMS]:
        entries.append(_to_entry(entry, feed_name))
    logger.info(f"Retrieved {len(entries)} items from {feed_url}")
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


def save_unraid_forums_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the Unraid forums entries under ``data/news/``."""
    if not entries:
        logger.info("No Unraid forums entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "unraid_forums_latest.json")
    snapshot = os.path.join(output_dir, f"unraid_forums_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Unraid forums entries to {latest}")


def main() -> None:
    """Run the Unraid forums ETL."""
    logger.info("Starting Unraid forums RSS ETL")
    try:
        entries = fetch_unraid_forums()
        if not entries:
            raise RuntimeError("Unraid Forums ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_unraid_forums_entries(entries)
        logger.info(f"Unraid forums ETL complete: {len(entries)} threads.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Unraid forums ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
