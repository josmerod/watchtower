"""Xataka ETL — Spain's biggest Spanish-language tech blog.

Fetches Xataka's main RSS feed — consumer tech, robotics/AI and science
coverage in Spanish, the dedicated per-source sibling of the multi-blog
``news_get_spanish_tech`` aggregate that feeds the News tab (that ETL mixes
Xataka with Hipertextual/Genbeta/WWWhat's new; this one gives Xataka its own
Tech Radar column, T-078).

Usage:
    uv run python -m src.etl.news.news_get_xataka

Output:
    data/news/xataka_latest.json (+ timestamped snapshot)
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

logger = get_logger("src.etl.news.news_get_xataka")

RSS_FEED = "https://www.xataka.com/index.xml"

# Keep the persisted file lean — the radar column shows at most 25 per source.
MAX_ITEMS = 25


@with_retry
def fetch_xataka() -> list[dict[str, Any]]:
    """Fetch and parse the Xataka RSS feed."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching Xataka RSS feed from {RSS_FEED}")
    try:
        response = requests.get(RSS_FEED, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Feed parse warning: {error_text(feed.bozo_exception)}")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch the Xataka feed: {type(exc).__name__}")
        raise

    for entry in feed.entries[:MAX_ITEMS]:
        published = _parse_date(entry.get("published", ""))
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            # Xataka summaries open with a leading <img> tag — strip markup,
            # then drop any leading whitespace left behind.
            summary = re.sub(r"<[^>]+>", " ", entry.summary)
            summary = re.sub(r"\s+", " ", summary).strip()
        authors = ""
        if hasattr(entry, "authors") and entry.authors:
            authors = ", ".join(a.get("name", "") for a in entry.authors if isinstance(a, dict))
        elif hasattr(entry, "author") and entry.author:
            authors = entry.author
        entries.append(
            {
                "source": "xataka",
                "source_category": "tech_media_es",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary[:500],
                "author": authors,
                "categories": [t.get("term", "") for t in getattr(entry, "tags", [])],
                "guid": entry.get("id", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "xataka",
                "content_type": "news_article",
                "language": "es",
                "region": "es",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from the Xataka feed")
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


def save_xataka_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the Xataka entries under ``data/news/``."""
    if not entries:
        logger.info("No Xataka entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "xataka_latest.json")
    snapshot = os.path.join(output_dir, f"xataka_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Xataka entries to {latest}")


def main() -> None:
    """Run the Xataka ETL."""
    logger.info("Starting Xataka RSS ETL")
    try:
        entries = fetch_xataka()
        if not entries:
            raise RuntimeError("Xataka ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_xataka_entries(entries)
        logger.info(f"Xataka ETL complete: {len(entries)} articles.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Xataka ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
