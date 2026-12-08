"""The Verge AI ETL — AI news from The Verge's dedicated AI feed.

Fetches The Verge's artificial-intelligence RSS feed — coverage of AI
products, model releases, policy, and the companies driving them. Feeds the
Tech Radar tab's AI column.

Usage:
    uv run python -m src.etl.news.news_get_verge_ai

Output:
    data/news/verge_ai_latest.json (+ timestamped snapshot)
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

logger = get_logger("src.etl.news.news_get_verge_ai")

RSS_FEED = "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"


@with_retry
def fetch_verge_ai() -> list[dict[str, Any]]:
    """Fetch and parse The Verge AI RSS feed."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching The Verge AI RSS feed from {RSS_FEED}")
    try:
        response = requests.get(RSS_FEED, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Feed parse warning: {error_text(feed.bozo_exception)}")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch The Verge AI feed: {type(exc).__name__}")
        raise

    for entry in feed.entries:
        published_raw = entry.get("published", "")
        published = _parse_date(published_raw)
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = re.sub(r"<[^>]+>", "", entry.summary).strip()
        authors = ""
        if hasattr(entry, "authors") and entry.authors:
            authors = ", ".join(a.get("name", "") for a in entry.authors if isinstance(a, dict))
        elif hasattr(entry, "author") and entry.author:
            authors = entry.author
        entries.append(
            {
                "source": "verge_ai",
                "source_category": "ai_news",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary[:500],
                "author": authors,
                "categories": [t.get("term", "") for t in getattr(entry, "tags", [])],
                "guid": entry.get("id", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "theverge",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from The Verge AI feed")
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


def save_verge_ai_entries(entries: list[dict[str, Any]]) -> None:
    """Persist The Verge AI entries under ``data/news/``."""
    if not entries:
        logger.info("No Verge AI entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "verge_ai_latest.json")
    snapshot = os.path.join(output_dir, f"verge_ai_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Verge AI entries to {latest}")


def main() -> None:
    """Run The Verge AI ETL."""
    logger.info("Starting The Verge AI RSS ETL")
    try:
        entries = fetch_verge_ai()
        if not entries:
            logger.warning("No entries fetched from The Verge AI. Exiting.")
            raise RuntimeError("The Verge AI ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_verge_ai_entries(entries)
        logger.info(f"The Verge AI ETL complete: {len(entries)} articles.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"The Verge AI ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
