"""tldr.tech ETL Module

Fetches the TLDR newsletter RSS feeds (Tech, AI, Data) and merges them into a
single file so the News tab renders one "tldr.tech" subtab with per-edition
source tags. No API key required.

The feeds are asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, which the loop asked for again at once, and nothing held
a timeout on the socket. A failed request is logged with its cause (the HTTP
status, or the class of the exception: never the address) and is worth another
attempt when it is a connection error, a timeout, a 429 or a 5xx; any other 4xx,
and an answer that carries a challenge, are not. An empty feed is an answer, not
a failure: it is asked for once. A feed that stays unread costs that feed alone:
the run ends with an error only when no feed gave an article, and then the
previous files are kept. A feed that came back without entries, whatever the
matter, was asked for again at once, three times: now only an attempt worth
making is followed by another, ``retry_delay`` seconds later, and a feed that
answered, with entries or without, is not asked for again.

Usage:
    uv run python src/etl/news/news_get_tldr.py

Output:
    - JSON file: data/tldr/tldr_news.json
    - CSV file: data/tldr/tldr_news.csv
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.etl.news._feed import HEADERS, REQUEST_TIMEOUT, TRANSIENT_ERRORS, parse, refusal
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.news.news_get_tldr")

FEEDS: dict[str, str] = {
    "tldr.tech/tech": "https://tldr.tech/api/rss/tech",
    "tldr.tech/ai": "https://tldr.tech/api/rss/ai",
    "tldr.tech/data": "https://tldr.tech/api/rss/data",
}


class TldrFeedUnavailable(RuntimeError):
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
        TldrFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise TldrFeedUnavailable(f"{label}: {cause}")


def get_tldr_articles(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetch and merge the TLDR newsletter feeds.

    Args:
        max_retries: Attempts at most per feed when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        List of article dictionaries tagged with their edition source.
    """
    articles: list[dict[str, Any]] = []
    for source_name, url in FEEDS.items():
        logger.info(f"Fetching {url}")
        try:
            feed = _fetch_feed(url, source_name, max_retries, retry_delay)
        except TldrFeedUnavailable:
            continue  # logged with its cause by ``_fetch_feed``: one dead edition is not a dead source
        if not feed.entries:
            logger.warning(f"No entries in {source_name}")  # the edition, as the lines of a failed request name it: never the address (T-446)
            continue

        for entry in feed.entries:
            try:
                published = ""
                if hasattr(entry, "published"):
                    published = entry.published
                elif hasattr(entry, "updated"):
                    published = entry.updated
                articles.append(
                    {
                        "title": getattr(entry, "title", ""),
                        "url": getattr(entry, "link", ""),
                        "published_at": published,
                        "source": source_name,
                        "summary": getattr(entry, "summary", ""),
                        "metadata": {
                            "api_source": "tldr_rss",
                            "processed_at": datetime.now(UTC).isoformat(),
                        },
                    }
                )
            except (AttributeError, KeyError, TypeError) as e:
                # The type of the error alone: its message may quote an address (T-397).
                logger.error(f"Error parsing entry from {source_name}: {type(e).__name__}")

    # Deduplicate by URL (same story can appear in several editions)
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for article in articles:
        key = article.get("url") or article.get("title", "")
        if key and key not in seen:
            seen.add(key)
            unique.append(article)

    logger.info(f"Retrieved {len(unique)} unique TLDR articles from {len(FEEDS)} feeds")
    return unique


def main():
    """Main function to fetch and save TLDR articles."""
    logger.info("Starting tldr.tech ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data", "tldr")
        ensure_directories(["data/tldr"])

        articles = get_tldr_articles()
        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError("TLDR ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        output_file = os.path.join(output_dir, "tldr_news.json")
        write_json_whole(output_file, articles)
        logger.info(f"Saved {len(articles)} articles to {output_file}")

        csv_file = os.path.join(output_dir, "tldr_news.csv")
        import pandas as pd

        pd.DataFrame(articles).to_csv(csv_file, index=False)
        logger.info(f"Saved CSV data to {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in tldr.tech ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
