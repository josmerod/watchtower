"""KDnuggets ETL Module

This module fetches and processes news articles from KDnuggets using RSS feed.
It follows the same output structure as other news ETL scripts in the project.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, the loop stopped at that first empty answer, and no
timeout held the socket. A failed request is logged with its cause (the HTTP
status, or the class of the exception: never the address) and ends the run; the
previous files are kept. A connection error, a timeout, a 429 and a 5xx are
tried again; any other 4xx, and an answer that carries a challenge, are not.

Usage:
    python src/etl/news/news_get_kdnuggets.py

Output:
    - JSON file: data/kdnuggets/kdnuggets.json
    - CSV file: data/kdnuggets/kdnuggets.csv
"""

import json
import os
import time
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http  # type: ignore[import-untyped]  # the override in pyproject names feedparser, not its submodules
import requests

# Add the project root to the path to ensure imports work correctly
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger

# Initialize logger for this module
logger = get_logger("KDnuggetsETL")

# The request as feedparser makes it: the user agent and the headers it sent while it fetched the feed itself, so
# that the answer does not change (``Accept`` is its own).
HEADERS = {"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
REQUEST_TIMEOUT = 30  # seconds for one request: a feed that hangs no longer holds the script until the orchestrator's limit
# Worth another attempt: the connection fails, the answer does not come in time, or it is cut while it is read.
TRANSIENT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError)
# Cloudflare's interstitial. A plain client never passes it, so such an answer is never tried again.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"
CHALLENGE_TITLE = "<title>Just a moment"


def get_kdnuggets_data(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetches news articles from KDnuggets by parsing the RSS feed.

    Args:
        max_retries: Attempts at most when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        List of news article dictionaries

    Raises:
        KDnuggetsFeedUnavailable: When no attempt gave the feed. The run ends there, and the previous files are kept.
    """
    rss_url = "https://www.kdnuggets.com/feed"
    articles: list[dict[str, Any]] = []

    logger.info(f"Fetching RSS feed from {rss_url}")
    feed = _fetch_feed(rss_url, _host(rss_url), max_retries, retry_delay)
    logger.debug(f"Found {len(feed.entries)} entries in RSS feed")

    for entry in feed.entries:
        try:
            title = entry.title if hasattr(entry, "title") else ""
            url = entry.link if hasattr(entry, "link") else ""
            published_at = entry.published if hasattr(entry, "published") else ""
            source = "kdnuggets.com"
            article = {
                "title": title,
                "url": url,
                "published_at": published_at,
                "source": source,
            }

            # Add summary if available
            if hasattr(entry, "summary"):
                article["summary"] = entry.summary

            # Add tags if available
            if hasattr(entry, "tags"):
                article["tags"] = [tag.term for tag in entry.tags if hasattr(tag, "term")]

            # Add unique id if available
            if hasattr(entry, "id"):
                article["kdnuggets_id"] = entry.id

            articles.append(article)
            logger.debug(f"Extracted article: {title}")
        except (AttributeError, KeyError, TypeError) as e:
            logger.error(f"Error parsing RSS entry: {e!s}")

    # Deduplicate articles by id or title
    unique_articles: dict[str, dict[str, Any]] = {}
    unique_titles: set = set()
    for article in articles:
        uid = article.get("kdnuggets_id") or article.get("title", "").strip()
        if uid and uid not in unique_articles and article.get("title", "").strip() not in unique_titles:
            unique_articles[uid] = article
            unique_titles.add(article.get("title", "").strip())

    unique_list = list(unique_articles.values())
    logger.info(f"Retrieved {len(unique_list)} unique articles from KDnuggets RSS feed")
    return unique_list


class KDnuggetsFeedUnavailable(RuntimeError):
    """The feed could not be read. The message names the host and the cause: never the address."""


def _host(url: str) -> str:
    """The name of the server of ``url``: what a failed request names, never the address."""
    return urlsplit(url).hostname or "?"


def _refusal(response: requests.Response) -> tuple[str, bool] | None:
    """Why an answer is not the feed asked for, and whether another attempt may get it; ``None`` when it may be the feed.

    The retry policy of the family: a 429 and a 5xx are tried again; any other 4xx is not, nor is a challenge.
    """
    status = response.status_code
    head = response.content[:4000].decode("utf-8", errors="replace")
    if response.headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE or CHALLENGE_TITLE in head:
        return f"HTTP {status}, Cloudflare challenge", False
    if status == 429:
        return "HTTP 429, rate limited", True
    if status >= 500:
        return f"HTTP {status}", True
    if status >= 400:
        return f"HTTP {status}", False
    return None


def _parse(response: requests.Response) -> feedparser.FeedParserDict:
    """The document of ``response`` as a feed, with what feedparser keeps when it makes the request itself.

    The headers of the answer settle the character set, and where the document came from completes a relative link.
    Given the bytes alone, feedparser leaves a relative link as it is and may read the document in another encoding.
    """
    headers = {name.lower(): value for name, value in response.headers.items()}
    return feedparser.parse(response.content, response_headers=headers | {"content-location": urljoin(response.url, headers.get("content-location", ""))})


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
        KDnuggetsFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
            refusal = _refusal(response)
            if refusal is None:
                return _parse(response)
            cause, again = refusal
        if not again or attempt == max_retries:
            break
        logger.warning(f"Attempt {attempt}/{max_retries} failed for {label}: {cause}; trying again in {retry_delay} seconds")
        time.sleep(retry_delay)
    logger.error(f"Error fetching {label} after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise KDnuggetsFeedUnavailable(f"{label}: {cause}")


def process_kdnuggets_articles(
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform KDnuggets articles into a standardized format.

    Args:
        articles: List of raw article dictionaries from KDnuggets

    Returns:
        List of processed article dictionaries
    """
    logger.info(f"Processing {len(articles)} KDnuggets articles")
    processed_articles: list[dict[str, Any]] = []

    for article in articles:
        try:
            processed_article = {
                "title": article.get("title", ""),
                "url": article.get("url", ""),
                "source": article.get("source", "kdnuggets.com"),
                "published_at": article.get("published_at", ""),
                "metadata": {
                    "api_source": "kdnuggets_rss",
                    "processed_at": datetime.now().isoformat(),
                },
            }

            # Include summary and tags in metadata if present
            if "summary" in article:
                processed_article["metadata"]["summary"] = article["summary"]
            if "tags" in article:
                processed_article["metadata"]["tags"] = article["tags"]

            processed_articles.append(processed_article)
            logger.debug(f"Processed article: {processed_article['title']}")
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            logger.error(f"Error processing article: {e!s}")
            continue

    logger.info(f"Successfully processed {len(processed_articles)} articles")
    return processed_articles


def main():
    """Main function to fetch and process KDnuggets articles."""
    logger.info("Starting KDnuggets ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/kdnuggets")
        ensure_directories(["data/kdnuggets"])

        articles = get_kdnuggets_data()
        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError("KDnuggets ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        processed_articles = process_kdnuggets_articles(articles)

        # Save to JSON file (stable path the dashboard reads + timestamped
        # snapshot so trend analyses have history — spec 13 M5)
        output_file = os.path.join(output_dir, "kdnuggets.json")
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(processed_articles, f, indent=2)
        logger.debug(f"Saved JSON data to {output_file}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_file = os.path.join(output_dir, f"kdnuggets_{timestamp}.json")
        with open(snapshot_file, "w", encoding="utf-8") as f:
            json.dump(processed_articles, f, indent=2)
        logger.debug(f"Saved timestamped snapshot to {snapshot_file}")

        # Also save as CSV for easier viewing
        csv_file = os.path.join(output_dir, "kdnuggets.csv")
        import pandas as pd

        pd.DataFrame(processed_articles).to_csv(csv_file, index=False)
        logger.debug(f"Saved CSV data to {csv_file}")

        logger.info(f"Saved {len(processed_articles)} processed articles to {output_file} and {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        logger.error(f"Error in KDnuggets ETL process: {e!s}", exc_info=True)
        raise


if __name__ == "__main__":
    logger.info("KDnuggets ETL script started")
    main()
    logger.info("KDnuggets ETL script completed")
