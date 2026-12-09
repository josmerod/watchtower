import json
import os
import re
from datetime import UTC
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pandas as pd
from dateutil import parser as date_parser

from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.utils.feed_fetch import FeedUnavailable, fetch_feed
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole

# Local utilities
from src.utils.logging import get_logger

logger = get_logger("src.etl.goldigging.goldigging_scavenging_etl")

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
        logger.error(f"Invalid JSON in {CONFIG_FILE}: {error_text(e)}")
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


def fetch_rss_entries(url: str) -> list[dict[str, Any]]:
    """Fetch entries from an RSS/Atom feed URL, through ``fetch_feed`` like the feeds of Substack and RSS Feeds (T-392).

    ``requests`` makes the request, with 30 s on the socket: a connection error, a timeout, a 429 and a 5xx are asked three
    times, any other 4xx and a challenge (a 4xx or a 5xx with Cloudflare's header; no title is read) once. Until T-392
    ``feedparser.parse`` made the request itself, with neither. It follows a redirect itself too, so the listing is read
    from where its document came.

    Raises:
        FeedUnavailable: the feed could not be read: every attempt of its request failed, or reading its document raised.
            ONE ERROR line names the listing by its host and path and says the cause, the status or the class of the
            error. Never the address, which is the account; nothing is chained to the error for the same reason.
    """
    items: list[dict[str, Any]] = []
    try:
        feed = fetch_feed(url, _public_url(url), logger)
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
    except FeedUnavailable as exc:
        # The helper logged each attempt worth another, without the address. This is the line of the failure
        logger.error(f"Failed fetching {_public_url(url)}: {exc.cause}")
        raise
    except Exception as e:  # broad by design: the parse of an external feed, outside the request
        # The class only: the message of a network error quotes the address it was given.
        logger.error(f"Failed fetching {_public_url(url)}: {type(e).__name__}")
        # Chained to nothing for the same reason: the traceback of the run would print that message.
        raise FeedUnavailable(type(e).__name__, 1) from None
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
        except FeedUnavailable:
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
    """Helper to write JSON and CSV output.

    Raises:
        ETLError: The JSON file cannot be written (T-506). The error comes out of the helper and of its callers, and the run
            ends with nothing saved and the previous files as they were.
    """
    try:
        write_json_whole(json_path, entries)
    except (TypeError, ValueError) as e:
        # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410)
        logger.error(f"Error writing JSON to {json_path}: {error_text(e)}")
    except OSError as e:
        # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410).
        # A write that cannot be finished fails the run (T-506): the error comes out of the helper, of ``process_category`` and of
        # ``main()``, and the previous files stay as they were.
        logger.error(f"Error writing JSON to {json_path}: {error_text(e)}")
        raise ETLError(f"The JSON file of this run could not be written ({error_text(e)}): nothing was saved and the previous file is kept") from e

    try:
        df = pd.DataFrame(entries)
        df.to_csv(csv_path, index=False, encoding="utf-8")
    except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
        logger.error(f"Error writing CSV to {csv_path}: {error_text(e)}")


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
