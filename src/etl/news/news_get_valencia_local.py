"""Valencia Local Feeds ETL.

Fetches local news and transport updates for Valencia/Burjassot area.
Outputs to data/valencia_local/; the News tab's "Valencia Local" subtab reads it.

Sources: 20minutos Comunidad Valenciana, Metro Valencia service alerts
"""

import json
import os
import re
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, replace_file
from src.utils.logging import get_logger

logger = get_logger("ValenciaLocalETL")

FEEDS: dict[str, str] = {
    "20minutos_cv": "https://www.20minutos.es/rss/comunidad-valenciana/",
    "metro_valencia": "https://www.metrovalencia.es/feed/",
}

HEADERS = {"User-Agent": SCRAPER_BRANDED_USER_AGENT}


def _parse_date(date_str: str) -> str:
    """The date in ISO 8601, or ``""`` when the feed gives none.

    An entry without a date is not stamped with the time of the run, an instant at which nothing was published. It carries none:
    every reader that shows or sorts the entry takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News
    tab and the API through it; the search service; the public radar; the Tech Radar tab; the weekly digest), so the entry sorts
    and shows as before. The freshness watcher is the exception (PR 121): it never takes ``fetched_at`` for a date, so an entry
    without one dates nothing for it. The dated entries of the file decide, and a file whose entries carry no date is judged by
    the age of the file alone.
    """
    if not date_str:
        return ""
    try:
        return datetime.fromisoformat(date_str).isoformat()
    except ValueError:
        pass
    for fmt in [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%Y-%m-%dT%H:%M:%S%z",
    ]:
        try:
            return datetime.strptime(date_str, fmt).isoformat()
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
                summary = _strip_html(str(entry.get("summary", "") or entry.get("description", "")))
                categories = []
                if hasattr(entry, "tags"):
                    categories = [t.term for t in entry.tags if hasattr(t, "term")]

                entries.append(
                    {
                        "source": f"valencia_{source}",
                        "title": entry.get("title", ""),
                        "link": entry.get("link", ""),
                        "published": published,
                        "summary": summary,
                        "categories": categories,
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "language": "es",
                        "region": "valencia",
                        "content_type": "local_news",
                    }
                )

        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Failed to fetch {source}: {type(e).__name__}")
            continue

    logger.info(f"Retrieved {len(entries)} items from Valencia local feeds")
    return entries


def _write_json(path: str, entries: list[dict[str, Any]]) -> None:
    """Write ``entries`` to ``path`` whole: the text goes to a temporary file next to it that then replaces it.

    ``open(path, "w")`` empties the file before the first byte of the new text is there, so a run that dies mid-write
    (a full disk) leaves the start of the new text in place of the previous file, and a reader can read it half written.
    The temporary file goes when the write fails.

    Raises:
        OSError: The file or its directory cannot be written.
    """
    temporary = f"{path}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2, ensure_ascii=False)
        replace_file(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.remove(temporary)
        raise


def save_entries(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No entries to save.")
        return

    output_dir = os.path.join(get_project_root(), "data", "valencia_local")
    ensure_directories([output_dir])

    latest = os.path.join(output_dir, "valencia_local_latest.json")
    _write_json(latest, entries)

    logger.info(f"Saved {len(entries)} entries to {latest}")


def main():
    logger.info("Starting Valencia Local Feeds ETL")
    try:
        entries = fetch_feeds()
        if not entries:
            raise RuntimeError("Valencia Local ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_entries(entries)
        logger.info(f"Done. {len(entries)} items.")
    except Exception as e:  # broad by design: whole-pipeline wrapper (feeds fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Valencia Local ETL failed: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
