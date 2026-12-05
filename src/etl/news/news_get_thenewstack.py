"""The New Stack ETL Module

Fetches The New Stack RSS feed (cloud-native, infrastructure, dev tools) for
the Technology Radar tab. No API key required.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, the loop stopped at that first empty answer, and no
timeout held the socket. A failed request is logged with its cause (the HTTP
status, or the class of the exception: never the address) and ends the run; the
previous files are kept. A connection error, a timeout, a 429 and a 5xx are
tried again; any other 4xx, and an answer that carries a challenge, are not.

Usage:
    uv run python src/etl/news/news_get_thenewstack.py

Output:
    - JSON file: data/thenewstack/thenewstack_news.json
    - CSV file: data/thenewstack/thenewstack_news.csv
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

# This feed answers 403 with a challenge of Cloudflare to the user agent of the scrapers, so it is asked under the one of
# feedparser (T-396).
from src.etl.news._feed import FEEDPARSER_HEADERS as HEADERS
from src.etl.news._feed import REQUEST_TIMEOUT, TRANSIENT_ERRORS, host, parse, refusal
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("TheNewStackETL")

RSS_URL = "https://thenewstack.io/feed/"
SOURCE_NAME = "thenewstack.io"


class TheNewStackFeedUnavailable(RuntimeError):
    """The feed could not be read. The message names the host and the cause: never the address."""


def _fetch_feed(url: str, label: str, max_retries: int, retry_delay: int) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``retry_delay`` seconds between two, ``max_retries`` attempts at most.

    Args:
        url: The address of the feed. It is asked for and never logged.
        label: What names the feed in the log: its host.
        max_retries: Attempts at most.
        retry_delay: Seconds between two attempts.

    Returns:
        The feed, parsed.

    Raises:
        TheNewStackFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
            status, or the class of the exception.
    """
    cause = ""
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except TRANSIENT_ERRORS as exc:
            cause, again = type(exc).__name__, True
        except requests.RequestException as exc:
            cause, again = type(exc).__name__, False
        else:
            verdict = refusal(response)
            if verdict is None:
                return parse(response)
            cause, again = verdict
        if not again or attempt == max_retries:
            break
        logger.warning(f"Attempt {attempt}/{max_retries} failed for {label}: {cause}; trying again in {retry_delay} seconds")
        time.sleep(retry_delay)
    logger.error(f"Error fetching {label} after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise TheNewStackFeedUnavailable(f"{label}: {cause}")


def get_thenewstack_articles(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetch articles from The New Stack RSS feed.

    Args:
        max_retries: Attempts at most when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        The articles, in the order of the feed.

    Raises:
        TheNewStackFeedUnavailable: When no attempt gave the feed. The run ends there, and the previous files are kept.
    """
    logger.info(f"Fetching RSS feed from {RSS_URL}")  # the line the module always wrote
    entries: list[Any] = _fetch_feed(RSS_URL, host(RSS_URL), max_retries, retry_delay).entries or []

    articles: list[dict[str, Any]] = []
    for entry in entries:
        try:
            articles.append(
                {
                    "title": getattr(entry, "title", ""),
                    "url": getattr(entry, "link", ""),
                    "published_at": getattr(entry, "published", getattr(entry, "updated", "")),
                    "source": SOURCE_NAME,
                    "summary": getattr(entry, "summary", ""),
                    "metadata": {"api_source": "thenewstack_rss", "processed_at": datetime.now(UTC).isoformat()},
                }
            )
        except (AttributeError, KeyError, TypeError) as e:
            logger.error(f"Error parsing The New Stack entry: {e!s}")

    logger.info(f"Retrieved {len(articles)} The New Stack articles")
    return articles


def main():
    """Main function to fetch and save The New Stack articles."""
    logger.info("Starting The New Stack ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data", "thenewstack")
        ensure_directories(["data/thenewstack"])

        articles = get_thenewstack_articles()
        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError("The New Stack ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        output_file = os.path.join(output_dir, "thenewstack_news.json")
        write_json_whole(output_file, articles)
        logger.info(f"Saved {len(articles)} articles to {output_file}")

        csv_file = os.path.join(output_dir, "thenewstack_news.csv")
        import pandas as pd

        pd.DataFrame(articles).to_csv(csv_file, index=False)
        logger.info(f"Saved CSV data to {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in The New Stack ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
