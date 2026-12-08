"""Azure blog ETL — Microsoft Azure product and engineering announcements.

Fetches the Azure blog's RSS feed — service announcements, previews and GA
updates. Widens the radar's cloud coverage beyond the AWS-centric
cloud_updates aggregate (which has no Azure feed). Feeds the Tech Radar
tab's Cloud column (T-082).

Usage:
    uv run python -m src.etl.news.news_get_azure_blog

Output:
    data/news/azure_blog_latest.json (+ timestamped snapshot)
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

logger = get_logger("src.etl.news.news_get_azure_blog")

RSS_FEED = "https://azure.microsoft.com/en-us/blog/feed/"

# Keep the persisted file lean — the radar column shows at most 25 per source
# (and the feed itself currently only carries ~10 items).
MAX_ITEMS = 25


@with_retry
def fetch_azure_blog() -> list[dict[str, Any]]:
    """Fetch and parse the Azure blog RSS feed."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching Azure blog RSS feed from {RSS_FEED}")
    try:
        response = requests.get(RSS_FEED, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Feed parse warning: {error_text(feed.bozo_exception)}")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch the Azure blog feed: {type(exc).__name__}")
        raise

    for entry in feed.entries[:MAX_ITEMS]:
        published = _parse_date(entry.get("published", ""))
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = _clean_summary(entry.summary)
        author = ""
        if hasattr(entry, "author") and entry.author:
            author = entry.author
        entries.append(
            {
                "source": "azure_blog",
                "source_category": "cloud",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary[:500],
                "author": author,
                "categories": [t.get("term", "") for t in getattr(entry, "tags", [])],
                "guid": entry.get("id", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "azure.microsoft.com",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from the Azure blog feed")
    return entries


def _clean_summary(raw_html: str) -> str:
    """Strip HTML and drop the blog's trailing ``The post … appeared first in`` footer."""
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = re.sub(r"\s+", " ", text).strip()
    if " The post " in text:
        text = text.split(" The post ")[0].strip()
    return text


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


def save_azure_blog_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the Azure blog entries under ``data/news/``."""
    if not entries:
        logger.info("No Azure blog entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "azure_blog_latest.json")
    snapshot = os.path.join(output_dir, f"azure_blog_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Azure blog entries to {latest}")


def main() -> None:
    """Run the Azure blog ETL."""
    logger.info("Starting Azure blog RSS ETL")
    try:
        entries = fetch_azure_blog()
        if not entries:
            raise RuntimeError("Azure blog ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_azure_blog_entries(entries)
        logger.info(f"Azure blog ETL complete: {len(entries)} articles.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Azure blog ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
