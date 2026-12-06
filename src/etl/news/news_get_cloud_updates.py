"""Cloud Provider Updates RSS ETL.

Fetches new service announcements and updates from major cloud providers.
Outputs to data/cloud_updates/ for a new cloud-updates category.

Sources: AWS What's New, CNCF Blog, GitHub Blog
"""

import json
import os
import re
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news._feed import utc_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, replace_file
from src.utils.logging import get_logger

logger = get_logger("CloudUpdatesETL")

FEEDS: dict[str, str] = {
    "aws_whats_new": "https://aws.amazon.com/about-aws/whats-new/recent/feed/",
    # google_cloud_blog removed: blog is JS-rendered and the RSS path serves
    # HTML (probe negative, T-082) — the slot stayed dead for weeks.
    # "cncc_blog" is a typo (the feed is the CNCF blog) and it stays: the key is the ``source`` of every entry the
    # feed gives (``cloud_cncc_blog``), and readers take that value as it is. The News tab shows it in the Source
    # column of its table and of its global search, and that search matches the term against it; the CSV export of
    # the tab writes it; the search service (src/services/content_search.py) indexes it, ranks a term found in it
    # and returns it. A rename would change what they show and what a search for "cncc" finds (T-381).
    "cncc_blog": "https://www.cncf.io/feed/",
    "github_blog": "https://github.blog/feed/",
}

HEADERS = {"User-Agent": WATCHTOWER_USER_AGENT}


def _parse_date(date_str: str) -> str:
    """The date in ISO 8601, or ``""`` when the feed gives none.

    An entry without a date is not stamped with the time of the run, an instant at which nothing was published. It carries none:
    every reader that shows or sorts the entry takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News
    tab and the API through it; the search service; the public radar; the Tech Radar tab; the weekly digest), so the entry sorts
    and shows as before. The freshness watcher is the exception (PR 121): it never takes ``fetched_at`` for a date, and this
    file it judges by its age alone.

    A date that names UTC (``GMT``, ``UTC``, ``UT``, ``Z``) is saved as the offset it is. Until T-390 it went through ``%Z``, which
    drops the zone (and does not know ``UT``, which stayed raw): the stamp came out without one.
    """
    if not date_str:
        return ""
    # The zone name as the offset it is ("Sat, 05 Dec 2026 10:00:00 GMT" becomes "... +00:00"): strptime reads that with %z, and with its zone
    text = utc_name_as_offset(date_str)
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        pass
    for fmt in [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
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
                summary = _strip_html(str(entry.get("summary", "") or entry.get("description", "")))
                categories = []
                if hasattr(entry, "tags"):
                    categories = [t.term for t in entry.tags if hasattr(t, "term")]

                entries.append(
                    {
                        "source": f"cloud_{source}",
                        "title": entry.get("title", ""),
                        "link": entry.get("link", ""),
                        "published": published,
                        "summary": summary,
                        "categories": categories,
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "language": "en",
                        "content_type": "cloud_update",
                    }
                )

        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Failed to fetch {source}: {type(e).__name__}")
            continue

    logger.info(f"Retrieved {len(entries)} items from cloud feeds")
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

    output_dir = os.path.join(get_project_root(), "data", "cloud_updates")
    ensure_directories([output_dir])

    latest = os.path.join(output_dir, "cloud_updates_latest.json")
    _write_json(latest, entries)

    # Timestamped snapshot for history/trend analyses (spec 13 M5)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot = os.path.join(output_dir, f"cloud_updates_{timestamp}.json")
    _write_json(snapshot, entries)

    logger.info(f"Saved {len(entries)} entries to {latest}")


def main():
    logger.info("Starting Cloud Updates RSS ETL")
    try:
        entries = fetch_feeds()
        if not entries:
            raise RuntimeError("Cloud Updates ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        save_entries(entries)
        logger.info(f"Done. {len(entries)} items.")
    except Exception as e:  # broad by design: whole-pipeline wrapper (feeds fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Cloud Updates ETL failed: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
