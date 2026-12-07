"""Product Hunt radar ETL — keyless front-page launch feed.

Fetches Product Hunt's classic Atom feed (``/feed``, no API token needed)
and caps it at 25 launches. Feeds the Tech Radar tab's Products column
(T-082), the public ``/api/v1/radar`` endpoint and the Product Hunt subtab of
Shopping + Scavenging (T-132).

It is the only Product Hunt ETL since 2026-11-30: the token-based
``news_get_producthunt.py`` was removed (T-132) after months of answering
"No products fetched" and leaving mock data in its file. The article-shaped
``title``/``link``/``published`` contract stays: the radar reads it, and the
source stays keyless.

Usage:
    uv run python -m src.etl.news.news_get_producthunt_radar

Output:
    data/news/producthunt_radar_latest.json (+ timestamped snapshot)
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

logger = get_logger("src.etl.news.news_get_producthunt_radar")

ATOM_FEED = "https://www.producthunt.com/feed"

# Keep the persisted file lean — the radar column shows at most 25 per source.
MAX_ITEMS = 25


@with_retry
def fetch_producthunt() -> list[dict[str, Any]]:
    """Fetch and parse the Product Hunt front-page Atom feed."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching Product Hunt feed from {ATOM_FEED}")
    try:
        response = requests.get(ATOM_FEED, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Feed parse warning: {error_text(feed.bozo_exception)}")
    except requests.RequestException as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Could not fetch the Product Hunt feed: {type(exc).__name__}")
        raise

    for entry in feed.entries[:MAX_ITEMS]:
        published = _parse_date(entry.get("published", "") or entry.get("updated", ""))
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = _clean_summary(entry.summary)
        author = ""
        if hasattr(entry, "author") and entry.author:
            author = entry.author
        entries.append(
            {
                "source": "producthunt",
                "source_category": "products",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": published,
                "summary": summary[:500],
                "author": author,
                "categories": [t.get("term", "") for t in getattr(entry, "tags", [])],
                "guid": entry.get("id", ""),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "product_hunt",
                "content_type": "product_launch",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from the Product Hunt feed")
    return entries


def _clean_summary(raw_html: str) -> str:
    """Strip the feed's HTML and drop the trailing promo links.

    Launch summaries end with a footer the feed renders as links — observed
    variants: ``Check it out`` and ``Discussion | Link``.
    """
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = re.sub(r"\s+", " ", text).strip()
    for promo in (" Check it out", " Discussion | Link"):
        if promo in text:
            text = text.split(promo)[0].strip()
    return text


def _parse_date(published_raw: str) -> str:
    """Parse an Atom/RSS date string to ISO format, falling back to the raw value.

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


def save_producthunt_entries(entries: list[dict[str, Any]]) -> None:
    """Persist the Product Hunt entries under ``data/news/``."""
    if not entries:
        logger.info("No Product Hunt entries to save. Skipping.")
        return
    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, "producthunt_radar_latest.json")
    snapshot = os.path.join(output_dir, f"producthunt_radar_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, entries)
    logger.info(f"Saved {len(entries)} Product Hunt entries to {latest}")


def main() -> None:
    """Run the Product Hunt radar ETL."""
    logger.info("Starting Product Hunt radar ETL")
    try:
        entries = fetch_producthunt()
        if not entries:
            raise RuntimeError("Product Hunt radar ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_producthunt_entries(entries)
        logger.info(f"Product Hunt radar ETL complete: {len(entries)} launches.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Product Hunt radar ETL failed: {type(exc).__name__}")
        raise


if __name__ == "__main__":
    main()
