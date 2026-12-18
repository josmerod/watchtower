"""Valencia Local Feeds ETL.

Fetches local news and transport updates for Valencia/Burjassot area.
Outputs to data/valencia_local/; the News tab's "Valencia Local" subtab reads it.

Sources: 20minutos Comunidad Valenciana, Metro Valencia service alerts

Two feeds go into one file. A feed whose request fails, or that answers with
no entry, costs that feed alone: the file of the run keeps the entries that
feed had in the previous ``valencia_local_latest.json``, with their dates as
they are and in its place among the feeds, and a warning says how many were
kept and which feed it was, or that the previous file held none of it (T-519).
A run where no feed gave an entry fails and keeps the previous file.
"""

import os
import re
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news._feed import each_feed_in_its_place, kept_of_missing_feeds
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.news.news_get_valencia_local")

FEEDS: dict[str, str] = {
    "20minutos_cv": "https://www.20minutos.es/rss/comunidad-valenciana/",
    "metro_valencia": "https://www.metrovalencia.es/feed/",
}

HEADERS = {"User-Agent": WATCHTOWER_USER_AGENT}
LATEST_FILE = "valencia_local_latest.json"
# How the warning of a feed that gave nothing ends, by the way it gave nothing (T-519).
COULD_NOT_BE_READ = "the feed could not be read in this run"
GAVE_NO_ENTRY = "the feed gave no entry in this run"


def _parse_date(date_str: str) -> str:
    """The date in ISO 8601, or ``""`` when the feed gives none.

    An entry without a date is not stamped with the time of the run, an instant at which nothing was published. It carries none:
    every reader that shows or sorts the entry takes ``fetched_at`` for an entry without a ``published`` (the loader, and the News
    tab and the API through it; the search service; the public radar; the Tech Radar tab; the weekly digest), so the entry sorts
    and shows as before. The freshness watcher is the exception (PR 121): it never takes ``fetched_at`` for a date, so an entry
    without one dates nothing for it. The dated entries of the file decide, and a file whose entries carry no date is judged by
    the age of the file alone.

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


def fetch_feeds(missing: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Fetch and parse every Valencia local feed, merged in the order of ``FEEDS``.

    Args:
        missing: A dict the caller owns. Each feed that gave no entry in this run, because its request failed or because
            it answered with nothing, gets an item: the ``source`` of its entries, and the words that end its warning, for
            ``keep_missing_feeds`` (T-519). Nothing is written when it is None.

    Returns:
        The entries that were read.
    """
    entries: list[dict[str, Any]] = []

    for source, url in FEEDS.items():
        logger.info(f"Fetching {source} from {url}")
        before = len(entries)  # a feed that adds no entry gave nothing in this run: its request failed, or it answered with nothing (T-519)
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
            if missing is not None and len(entries) == before:
                missing[f"valencia_{source}"] = COULD_NOT_BE_READ
            continue
        if len(entries) == before and missing is not None:
            missing[f"valencia_{source}"] = GAVE_NO_ENTRY  # an answer with no entry gives none either: until T-519 no line said so

    logger.info(f"Retrieved {len(entries)} items from Valencia local feeds")
    return entries


def keep_missing_feeds(entries: list[dict[str, Any]], missing: dict[str, str]) -> list[dict[str, Any]]:
    """The entries of the run with those of the feeds that gave nothing, kept from the previous file (T-519).

    A feed that was down, or that answered with no entry, took its entries out of the file until it gave entries again,
    and the run ended well. Each feed of ``missing`` now gives the entries it has in the previous ``valencia_local_latest.json``,
    as they are there, dates and all, in its place: the file goes by feed, in the order of ``FEEDS``, as every run. One
    warning per feed names it and says how many were kept, or that the previous file held none of them (T-438): never the
    address of the feed. A previous file that is there and cannot be read whole ends the run with its error before anything
    is written (T-496). The previous file is not read while ``missing`` is empty. The reading and the warnings are those of
    the helper of the family.

    Args:
        entries: The entries that were read.
        missing: The ``source`` of each feed that gave nothing in this run, with the words that end its warning.

    Returns:
        ``entries`` with the kept ones, each feed in its place.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return entries
    previous_file = os.path.join(get_project_root(), "data", "valencia_local", LATEST_FILE)
    # named as its line of failure names it
    kept = kept_of_missing_feeds(missing, previous_file, by="source", record="entry", records="entries", logger=logger, named={f"valencia_{source}": source for source in FEEDS})
    return each_feed_in_its_place(entries, kept, (f"valencia_{source}" for source in FEEDS), "source")


def save_entries(entries: list[dict[str, Any]]) -> None:
    if not entries:
        logger.info("No entries to save.")
        return

    output_dir = os.path.join(get_project_root(), "data", "valencia_local")
    ensure_directories([output_dir])

    latest = os.path.join(output_dir, LATEST_FILE)
    write_json_whole(latest, entries)

    logger.info(f"Saved {len(entries)} entries to {latest}")


def main():
    logger.info("Starting Valencia Local Feeds ETL")
    try:
        missing: dict[str, str] = {}  # the feeds that gave nothing, and why: their entries of the previous file are kept (T-519)
        entries = fetch_feeds(missing)
        if not entries:
            raise RuntimeError("Valencia Local ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        entries = keep_missing_feeds(entries, missing)  # what was read alone decides whether the run fails: a kept entry never saves it
        save_entries(entries)
        logger.info(f"Done. {len(entries)} items.")
    except Exception as e:  # broad by design: whole-pipeline wrapper (feeds fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Valencia Local ETL failed: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
