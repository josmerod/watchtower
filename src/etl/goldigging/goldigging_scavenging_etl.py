import json
import os
import re
from datetime import UTC
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import feedparser
import pandas as pd
from dateutil import parser as date_parser

from src.utils.file_system import ensure_directories, get_project_root

# Local utilities
from src.utils.logging import get_logger

logger = get_logger("ScavengingETL")

# Constants
CONFIG_FILE = Path(__file__).parent / "scavenging.json"
# Canonical output dir for this ETL. The historical data/scavenging/ dir is no
# longer written to; the dashboard reads these files via SCAVENGING_SOURCES.
BASE_OUTPUT_DIR = "data/goldigging_scavenging/output"

# ${VAR} tokens in config URLs are expanded from environment variables at
# runtime. Credentials must never be committed to this file.
_ENV_TOKEN = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env_tokens(url: str) -> tuple[str, list[str]]:
    """Expand ``${VAR}`` tokens in a URL from the environment.

    Returns the expanded URL and the list of environment variable names that
    were missing (empty when the URL is fully expanded).
    """
    missing = [name for name in _ENV_TOKEN.findall(url) if not os.environ.get(name)]
    expanded = _ENV_TOKEN.sub(lambda m: os.environ.get(m.group(1), m.group(0)), url)
    return expanded, missing


def _public_url(url: str) -> str:
    """The URL as a log line may show it: scheme, host, port and path.

    A tracker tells its feed apart by the account in the query (``?u=…&p=…``), so the expanded URL is
    a credential: on 2026-12-01 it was still written whole to the log on every cycle. The user info, the
    query and the fragment are left out; an address that does not parse shows as ``<feed>``.
    """
    try:
        parts = urlsplit(url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname or ''}{port}{parts.path}"
    except ValueError:
        return "<feed>"


def load_config() -> dict[str, Any]:
    """Load scavenging configuration JSON."""
    if not CONFIG_FILE.exists():
        logger.error(f"Configuration file not found: {CONFIG_FILE}")
        return {}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in {CONFIG_FILE}: {e}")
        return {}


def parse_published(date_str: str) -> str:
    """Parse a date string to ISO-8601 in UTC, if possible."""
    if not date_str:
        return ""
    try:
        dt = date_parser.parse(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.isoformat()
    except (ValueError, TypeError, OverflowError):
        return date_str  # Fallback to raw string


class FeedFetchError(Exception):
    """The request behind a feed failed. Its message is the HTTP status or the class of the failure: never the address, which is the account."""


def _request_failure(feed: Any) -> str | None:
    """Why the request behind ``feed`` failed, or ``None`` when it was answered, whatever the body held.

    feedparser keeps two kinds of failed request in the feed it returns instead of raising: an HTTP error comes back
    as the status of the feed (the body is parsed anyway), and a connection that could not be made (refused, unknown
    host, timed out while connecting) as ``bozo`` with the ``URLError`` and no status at all (seen against a local server
    on 2026-12-05). Any other exception of the exchange raises out of ``feedparser.parse``, into the ``except`` of the
    fetch. Until T-362 the two kept ones looked like a malformed feed, and the run exited 0.

    What counts as failed is the rule of the base ETLs (``substack_etl.py``): a status of 400 or more; a 3xx when no
    feed came back, because feedparser keeps the status of the first hop of a redirect and a redirect that ends in a
    feed was answered; no status and ``bozo``, which gives the class of the exception.
    """
    status = feed.get("status")
    if isinstance(status, int):
        if status >= 400:
            return f"HTTP {status}"
        if status >= 300 and not (feed.get("version") or feed.entries):
            return f"HTTP {status} and no feed came back"
        return None
    if feed.get("bozo"):
        return type(feed.bozo_exception).__name__
    return None


def fetch_rss_entries(url: str) -> list[dict[str, Any]]:
    """Fetch entries from an RSS/Atom feed URL.

    Raises:
        FeedFetchError: the request failed. Nothing is logged or chained with the address, which is the account.
    """
    items: list[dict[str, Any]] = []
    try:
        feed = feedparser.parse(url)
        failure = _request_failure(feed)
        if failure:
            logger.error(f"Failed fetching {_public_url(url)}: {failure}")
            raise FeedFetchError(failure)
        if feed.bozo:
            logger.warning(f"Malformed feed at {_public_url(url)}: {feed.bozo_exception}")
        for entry in feed.entries:
            items.append(
                {
                    "title": entry.get("title"),
                    "link": entry.get("link"),
                    "published": parse_published(entry.get("published", entry.get("pubDate", ""))),
                    "summary": entry.get("summary", entry.get("description", "")),
                }
            )
    except FeedFetchError:
        raise
    except Exception as e:  # broad by design: feedparser network fetch + parse of external feed
        # The class only: the message of a network error quotes the address it was given.
        logger.error(f"Failed fetching {_public_url(url)}: {type(e).__name__}")
        # Chained to nothing for the same reason: the traceback of the run would print that message.
        raise FeedFetchError(type(e).__name__) from None
    return items


def process_category(category: str, sources: dict[str, dict[str, str]]) -> tuple[int, int, int]:
    """Process all sources for a single category and save results.

    Returns:
        The listings that had their tokens, those of them that gave an entry, and the requests that failed. A
        listing that cannot be read costs its own files only; the run fails when none could be read (``main``).
    """
    all_entries: list[dict[str, Any]] = []
    asked = read = failed = 0
    for source_name, source_info in sources.items():
        if source_info.get("type") != "rss":
            logger.info(f"Skipping non-RSS source {source_name} of category {category}")
            continue
        url = source_info.get("url")
        if not url:
            logger.warning(f"Missing URL for source {source_name} in category {category}")
            continue
        url, missing_env = _expand_env_tokens(url)
        if missing_env:
            logger.warning(f"Skipping source {source_name} in category {category}: missing env vars {missing_env} (set them in .env, e.g. IPT_USER_ID / IPT_PASSKEY)")
            continue
        logger.info(f"Fetching {category}/{source_name} -> {_public_url(url)}")
        asked += 1
        try:
            entries = fetch_rss_entries(url)
        except FeedFetchError:
            # Its line is logged by the fetch. The previous files of this listing stay, and the others are still read.
            failed += 1
            continue
        read += bool(entries)
        for item in entries:
            item.update(
                {
                    "category": category,
                    "source": source_name,
                }
            )
        all_entries.extend(entries)

        # Save per-source entries as well (optional useful for debugging)
        if entries:
            save_path = Path(get_project_root()) / BASE_OUTPUT_DIR / category
            ensure_directories([str(save_path)])
            json_file = save_path / f"{source_name}_entries.json"
            csv_file = save_path / f"{source_name}_entries.csv"
            _write_output(entries, json_file, csv_file)

    # Save aggregated category entries
    if all_entries:
        save_path = Path(get_project_root()) / BASE_OUTPUT_DIR
        ensure_directories([str(save_path)])
        json_file = save_path / f"{category}_rss_entries.json"
        csv_file = save_path / f"{category}_rss_entries.csv"
        _write_output(all_entries, json_file, csv_file)
        logger.info(f"Saved {len(all_entries)} combined entries for category '{category}'")
    else:
        logger.warning(f"No entries fetched for category '{category}'")
    return asked, read, failed


def _write_output(entries: list[dict[str, Any]], json_path: Path, csv_path: Path) -> None:
    """Helper to write JSON and CSV output."""
    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2, ensure_ascii=False)
    except (OSError, TypeError, ValueError) as e:
        logger.error(f"Error writing JSON to {json_path}: {e}")

    try:
        df = pd.DataFrame(entries)
        df.to_csv(csv_path, index=False, encoding="utf-8")
    except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
        logger.error(f"Error writing CSV to {csv_path}: {e}")


def main() -> None:
    logger.info("Starting Scavenging RSS ETL")
    ensure_directories([str(Path(get_project_root()) / BASE_OUTPUT_DIR)])
    config = load_config()
    if not config:
        logger.error("No configuration loaded. Exiting.")
        return

    asked = read = failed = 0
    for category, sources in config.items():
        if not isinstance(sources, dict):
            logger.warning(f"Skipping malformed category entry: {category}")
            continue
        category_asked, category_read, category_failed = process_category(category, sources)
        asked, read, failed = asked + category_asked, read + category_read, failed + category_failed

    if asked and not read:
        # Every listing failed its request or gave no entry: nothing was written, and the previous files stay.
        raise RuntimeError(f"Scavenging ETL read nothing: none of the {asked} listings gave an entry ({failed} of their requests failed); nothing was saved and the previous file is kept")

    logger.info("Scavenging RSS ETL completed")


if __name__ == "__main__":
    main()
