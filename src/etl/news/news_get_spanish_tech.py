"""Spanish Tech News RSS ETL.

Fetches technology news from major Spanish-language tech publications.
Outputs to data/news/ with standard news item format.

Sources: Xataka, Hipertextual, Genbeta, WWWhat's new
"""

import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.news.news_get_spanish_tech")

FEEDS: dict[str, str] = {
    "xataka": "https://www.xataka.com/index.xml",
    "hipertextual": "https://hipertextual.com/feed",
    "genbeta": "https://www.genbeta.com/index.xml",
    "wwwhatsnew": "https://wwwhatsnew.com/feed/",
}

HEADERS = {"User-Agent": WATCHTOWER_USER_AGENT}


def _parse_date(date_str: str) -> str:
    """The date in ISO 8601, or ``""`` when the feed gives none.

    An entry without a date is not stamped with the time of the run, an instant at which nothing was published. It carries none:
    every reader that needs a date takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News tab through it, for
    the sort and the date it shows; the search service), so the entry sorts and shows as before. The freshness watcher takes no date for
    it: until T-390 the invented one made the file look published at every run.

    A date that ends in a zone name of the table (``GMT``, ``UTC``, ``UT``, ``Z``, ``CET``) is saved as the offset it is, on every machine
    (T-390, T-482); one that ends in any other zone name stays as it was written, and one line names the zone.
    """
    if not date_str:
        return ""
    # A zone name at the end is written as the offset it is first ("Sat, 05 Dec 2026 10:00:00 GMT" becomes "... +00:00"), through the table of
    # src/utils/datetime_utils.py: no format reads a name, and the date keeps its zone on every machine (T-390, T-482)
    text = zone_name_as_offset(date_str, logger=logger)
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        pass
    for fmt in [
        "%a, %d %b %Y %H:%M:%S %z",
        "%Y-%m-%dT%H:%M:%S%z",
    ]:
        try:
            return datetime.strptime(text, fmt).isoformat()
        except ValueError:
            continue
    return date_str


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()[:500]


def fetch_feeds() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []

    for source, url in FEEDS.items():
        logger.info(f"Fetching {source} from {url}")
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)

            for entry in feed.entries:
                published = _parse_date(entry.get("published", ""))
                summary = _strip_html(entry.get("summary", "") or entry.get("description", ""))
                categories = []
                if hasattr(entry, "tags"):
                    categories = [t.term for t in entry.tags if hasattr(t, "term")]

                entries.append(
                    {
                        "source": f"spanish_tech_{source}",
                        "title": entry.get("title", ""),
                        "link": entry.get("link", ""),
                        "published": published,
                        "summary": summary,
                        "categories": categories,
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "language": "es",
                    }
                )

        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Failed to fetch {source}: {type(e).__name__}")
            continue

    logger.info(f"Retrieved {len(entries)} items from Spanish tech feeds")
    return entries


def save_entries(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No entries to save.")
        return

    output_dir = os.path.join(get_project_root(), "data", "news")
    ensure_directories([output_dir])

    latest = os.path.join(output_dir, "spanish_tech_latest.json")
    write_json_whole(latest, entries)

    logger.info(f"Saved {len(entries)} entries to {latest}")


def main():
    logger.info("Starting Spanish Tech RSS ETL")
    try:
        entries = fetch_feeds()
        if not entries:
            raise RuntimeError("Spanish Tech ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_entries(entries)
        logger.info(f"Done. {len(entries)} items.")
    except Exception as e:  # broad by design: whole-pipeline wrapper (feeds fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Spanish Tech ETL failed: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
