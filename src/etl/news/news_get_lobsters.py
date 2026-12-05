"""Lobsters RSS ETL

Parses the Lobsters technical community RSS feed.
Outputs canonical latest JSON/CSV under data/news/. Also feeds the Tech
Radar tab's Engineering column (T-070).
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("LobstersETL")


FEED_URL = "https://lobste.rs/rss"
NOTHING_READ_MESSAGE = "Lobsters ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept"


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


@with_retry
def fetch_lobsters() -> list[dict[str, Any]]:
    """Fetch and parse the Lobsters RSS feed (Wired-pattern hardened fetch)."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching Lobsters RSS: {FEED_URL}")
    try:
        response = requests.get(FEED_URL, headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, timeout=30)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        if feed.bozo:
            logger.warning(f"Lobsters feed parse warning: {feed.bozo_exception}")
    except requests.RequestException as e:
        logger.error(f"Failed to fetch Lobsters RSS: {e}")
        raise

    for entry in getattr(feed, "entries", []) or []:
        summary = getattr(entry, "summary", "")
        summary_text = re.sub(r"<[^>]+>", "", summary).strip() if summary else ""
        tags = [t.term for t in getattr(entry, "tags", []) if hasattr(t, "term")]
        entries.append(
            {
                "source": "lobsters",
                "source_category": "developer_community",
                "title": getattr(entry, "title", ""),
                "link": getattr(entry, "link", ""),
                "published": _parse_date(getattr(entry, "published", None)),
                "summary": summary_text,
                "author": getattr(entry, "author", ""),
                "categories": tags,
                "guid": getattr(entry, "id", getattr(entry, "guid", "")),
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "lobsters",
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )

    logger.info(f"Retrieved {len(entries)} Lobsters posts")
    return entries


def save_lobsters(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No Lobsters entries to save")
        return

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "news")
    ensure_directories([output_dir])

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"lobsters_{ts}.json")
    csv_file = os.path.join(output_dir, f"lobsters_{ts}.csv")
    latest_json = os.path.join(output_dir, "lobsters_latest.json")
    latest_csv = os.path.join(output_dir, "lobsters_latest.csv")

    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)
    with open(latest_json, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)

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

    logger.info("Saved Lobsters latest and timestamped outputs")


def main():
    logger.info("Starting Lobsters ETL")
    entries = fetch_lobsters()
    if not entries:
        logger.error(NOTHING_READ_MESSAGE)
        raise RuntimeError(NOTHING_READ_MESSAGE)
    save_lobsters(entries)
    logger.info("Lobsters ETL complete")


if __name__ == "__main__":
    main()
