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
logger = get_logger("MeneameETL")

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


class MeneameFeedUnavailable(RuntimeError):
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
        MeneameFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise MeneameFeedUnavailable(f"{label}: {cause}")


def get_meneame_articles(max_retries: int = 3, retry_delay: int = 5) -> dict[str, list[dict[str, Any]]]:
    """Fetches articles from Meneame RSS feeds for general and tecnologia sections.

    The feeds are asked for with ``requests`` and handed to ``feedparser`` as bytes
    (T-374). Until then ``feedparser.parse`` made the request itself, and it raises
    for neither an HTTP error nor a connection never made: a dead feed came back as
    a feed without entries, and nothing held a timeout on the socket. A failed
    request is logged with its cause (the HTTP status, or the class of the exception:
    never the address) and is worth another attempt when it is a connection error, a
    timeout, a 429 or a 5xx; any other 4xx, and an answer that carries a challenge,
    are not. An empty feed is an answer, not a failure: it is asked for once. A feed
    that stays unread costs that feed alone: the run ends with an error only when no
    feed gave an article, and then the previous files are kept.

    Args:
        max_retries: Attempts at most per feed when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        Dictionary mapping feed type ('general' or 'tecnologia') to lists of article dictionaries
    """
    rss_feeds = {
        "general": "https://www.meneame.net/rss",
        "tecnologia": "https://www.meneame.net/m/tecnologia/rss",
    }

    articles_by_feed: dict[str, list[dict[str, Any]]] = {key: [] for key in rss_feeds}

    for feed_type, rss_url in rss_feeds.items():
        logger.info(f"Processing Meneame {feed_type} RSS feed: {rss_url}")
        feed_articles: list[dict[str, Any]] = []

        logger.info(f"Fetching RSS feed from {rss_url}")
        try:
            feed: feedparser.FeedParserDict | None = _fetch_feed(rss_url, f"Meneame {feed_type}", max_retries, retry_delay)
        except MeneameFeedUnavailable:
            feed = None  # logged with its cause by ``_fetch_feed``: one dead feed is not a dead source
        if feed is not None:
            if not feed.entries:
                logger.warning(f"No entries found in RSS feed from {rss_url}")
            else:
                for entry in feed.entries:
                    try:
                        article: dict[str, Any] = {
                            "title": getattr(entry, "title", ""),
                            "url": getattr(entry, "link", ""),
                            "published_at": getattr(entry, "published", "") or "",
                            "source": feed_type,
                            "article_id": getattr(entry, "id", "") or "",
                            "feed_source": rss_url,
                        }

                        # Handle author if available
                        if hasattr(entry, "author"):
                            article["author"] = entry.author
                        else:
                            article["author"] = feed_type

                        # Handle tags/categories if available
                        if hasattr(entry, "tags"):
                            article["tags"] = [tag.term for tag in entry.tags if hasattr(tag, "term")]
                        else:
                            article["tags"] = []

                        feed_articles.append(article)
                    except (AttributeError, KeyError, TypeError) as e:
                        logger.error(f"Error parsing RSS entry: {e}")
                        continue

        # Remove duplicates based on article_id and title
        unique_articles: dict[str, dict[str, Any]] = {}
        unique_titles: set = set()
        for art in feed_articles:
            title = art.get("title", "").strip()
            identifier = art.get("article_id") if art.get("article_id") else art.get("url", "")
            if title and title not in unique_titles and identifier not in unique_articles:
                unique_titles.add(title)
                unique_articles[identifier] = art  # type: ignore[index]  # identifier is Any|None to mypy; plain dicts accept it and the fallback "" keeps it str in practice

        articles_by_feed[feed_type] = list(unique_articles.values())

    return articles_by_feed


def process_meneame_articles(
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform Meneame articles into a standardized format.

    Args:
        articles: List of raw article dictionaries

    Returns:
        List of processed article dictionaries
    """
    logger.info(f"Processing {len(articles)} Meneame articles")
    processed_articles: list[dict[str, Any]] = []

    for article in articles:
        try:
            processed_article: dict[str, Any] = {
                "title": article.get("title", ""),
                "url": article.get("url", ""),
                "source": article.get("source", ""),
                "published_at": article.get("published_at", ""),
                "metadata": {
                    "api_source": "rss",
                    "processed_at": datetime.now().isoformat(),
                    "article_id": article.get("article_id", ""),
                    "author": article.get("author", ""),
                    "tags": article.get("tags", []),
                    "feed_source": article.get("feed_source", ""),
                },
            }
            processed_articles.append(processed_article)
            logger.debug(f"Processed article: {processed_article['title']}")
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            logger.error(f"Error processing article: {e}")
            continue

    logger.info(f"Successfully processed {len(processed_articles)} Meneame articles")
    return processed_articles


def main():
    """Main function to fetch and process Meneame RSS feeds."""
    logger.info("Starting Meneame RSS ETL process")
    try:
        # Ensure output directory exists
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/meneame")
        ensure_directories(["data/meneame"])

        # Get articles for each feed type
        articles_by_feed = get_meneame_articles()

        # Neither feed gave an article: nothing is saved, the previous files are kept and the run ends with an error
        if not any(articles_by_feed.values()):
            raise RuntimeError("Meneame ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        for feed_type, articles in articles_by_feed.items():
            if not articles:
                logger.warning(f"No articles retrieved for Meneame {feed_type}, skipping ETL for this feed")
                continue

            # Process articles
            processed_articles = process_meneame_articles(articles)

            # Save processed data as JSON and CSV
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            json_file = os.path.join(output_dir, f"meneame_{feed_type}_{timestamp}.json")
            with open(json_file, "w", encoding="utf-8") as f:
                json.dump(processed_articles, f, indent=2)
            latest_json = os.path.join(output_dir, f"meneame_{feed_type}_latest.json")
            with open(latest_json, "w", encoding="utf-8") as f:
                json.dump(processed_articles, f, indent=2)

            # Also save CSV for easier viewing
            csv_file = os.path.join(output_dir, f"meneame_{feed_type}_{timestamp}.csv")
            import pandas as pd

            pd.DataFrame(processed_articles).to_csv(csv_file, index=False)
            latest_csv = os.path.join(output_dir, f"meneame_{feed_type}_latest.csv")
            pd.DataFrame(processed_articles).to_csv(latest_csv, index=False)

            logger.info(f"Saved {len(processed_articles)} processed articles for {feed_type} to {json_file} and {csv_file}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        logger.error(f"Error in Meneame ETL process: {e}", exc_info=True)
        raise


if __name__ == "__main__":
    logger.info("Meneame RSS ETL script started")
    main()
    logger.info("Meneame RSS ETL script completed")
