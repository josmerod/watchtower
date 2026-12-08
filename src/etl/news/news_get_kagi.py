import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

# Add the project root to the path to ensure imports work correctly
from src.etl.news._feed import HEADERS, REQUEST_TIMEOUT, TRANSIENT_ERRORS, parse, refusal
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root, replace_file
from src.utils.logging import get_logger
from src.utils.text import html_to_text, plain_excerpt

# Initialize logger for this module
logger = get_logger("src.etl.news.news_get_kagi")

# Kagi RSS feed URLs by category
KAGI_RSS_FEEDS: dict[str, str] = {
    "business": "https://kite.kagi.com/business.xml",
    "science": "https://kite.kagi.com/science.xml",
    "gaming": "https://kite.kagi.com/gaming.xml",
    "ai": "https://kite.kagi.com/ai.xml",
    "europe": "https://kite.kagi.com/europe.xml",
    "spain": "https://kite.kagi.com/spain.xml",
}


class KagiFeedUnavailable(RuntimeError):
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
        KagiFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise KagiFeedUnavailable(f"{label}: {cause}")


def get_kagi_rss_data(max_retries: int = 3, retry_delay: int = 5) -> dict[str, list[dict[str, Any]]]:
    """Fetches news articles from Kagi RSS feeds by category.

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
        Dictionary mapping category names to lists of article dictionaries
    """
    all_articles = {}

    for category, url in KAGI_RSS_FEEDS.items():
        articles = []

        logger.info(f"Fetching Kagi RSS feed for {category} from {url}")
        try:
            feed: feedparser.FeedParserDict | None = _fetch_feed(url, f"Kagi {category}", max_retries, retry_delay)
        except KagiFeedUnavailable:
            feed = None  # logged with its cause by ``_fetch_feed``: one dead category is not a dead source
        if feed is not None:
            if feed.bozo:
                # The class of the error, and its message when it quotes no address (T-410)
                logger.warning(f"Error parsing feed from Kagi {category}: {error_text(feed.bozo_exception)}")
            elif not feed.entries:
                logger.warning(f"No entries found in Kagi RSS feed for {category}")
            else:
                logger.debug(f"Found {len(feed.entries)} entries in Kagi {category} RSS feed")

                for entry in feed.entries:
                    try:
                        # Extract basic article information
                        title = entry.get("title", "")
                        url_link = entry.get("link", "")

                        # Extract published date
                        published_at = ""
                        if hasattr(entry, "published"):
                            published_at = entry.published
                        elif hasattr(entry, "updated"):
                            published_at = entry.updated

                        # Extract description/summary
                        description = ""
                        if hasattr(entry, "summary"):
                            description = entry.summary
                        elif hasattr(entry, "description"):
                            description = entry.description

                        # Create article object
                        article = {
                            "title": title,
                            "url": url_link,
                            "published_at": published_at,
                            "source": f"kagi_{category}",
                            "category": category,
                            "description": description,
                        }

                        # Add any additional metadata
                        if hasattr(entry, "author"):
                            article["author"] = entry.author

                        if hasattr(entry, "tags") and entry.tags:
                            article["tags"] = [tag.term for tag in entry.tags]

                        articles.append(article)
                        logger.debug(f"Extracted Kagi {category} article: {title}")

                    except (AttributeError, KeyError, TypeError) as e:
                        # The type of the error alone: its message may quote an address (T-397).
                        logger.error(f"Error parsing Kagi {category} RSS entry: {type(e).__name__}")
                        continue

        # Add a small delay between RSS feed requests to be respectful to the server
        time.sleep(1)

        all_articles[category] = articles
        logger.info(f"Retrieved {len(articles)} articles from Kagi {category} RSS feed")

    return all_articles


def process_kagi_articles(
    all_articles: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Process and transform Kagi articles into a standardized format.

    Args:
        all_articles: Dictionary mapping category names to lists of raw article dictionaries

    Returns:
        Dictionary mapping category names to lists of processed article dictionaries
    """
    processed_data = {}

    for category, articles in all_articles.items():
        logger.info(f"Processing {len(articles)} Kagi {category} articles")
        processed_articles = []

        for article in articles:
            try:
                processed_article = {
                    "title": html_to_text(article.get("title", "")),
                    "url": article.get("url", ""),
                    "source": article.get("source", f"kagi_{category}"),
                    "published_at": article.get("published_at", ""),
                    "category": article.get("category", category),
                    # Kite's descriptions are whole articles in HTML: plain text, cut like the RSS feeds (T-190)
                    "description": plain_excerpt(article.get("description", ""), 500),
                    "metadata": {
                        "api_source": "kagi_rss",
                        "processed_at": datetime.now(UTC).isoformat(),  # aware: the zone of the server does not matter
                        "feed_category": category,
                        "author": article.get("author", ""),
                        "tags": article.get("tags", []),
                    },
                }
                processed_articles.append(processed_article)
                logger.debug(f"Processed Kagi {category} article: {processed_article['title']}")

            except (KeyError, TypeError, ValueError, AttributeError) as e:
                # The type of the error alone: its message may quote an address (T-397).
                logger.error(f"Error processing Kagi {category} article: {type(e).__name__}")
                continue

        processed_data[category] = processed_articles
        logger.info(f"Successfully processed {len(processed_articles)} Kagi {category} articles")

    return processed_data


def save_kagi_articles(processed_data: dict[str, list[dict[str, Any]]]) -> None:
    """Save processed Kagi articles to JSON files by category.

    The JSON file is the one every reader opens: it is written beside itself and moved over it, so that no reader sees
    half of it and a write that fails leaves the previous file; the run ends with it. The CSV copy next to it has no
    reader either, but by then its JSON is written: a run that cannot write the copy is half done, so the cause is
    logged and the run ends with it too.

    Args:
        processed_data: Dictionary mapping category names to lists of processed article dictionaries
    """
    project_root = get_project_root()

    for category, articles in processed_data.items():
        if not articles:
            logger.info(f"No articles to save for Kagi {category}, skipping file generation")
            continue

        # Create category-specific output directory
        output_dir = os.path.join(project_root, f"data/kagi_{category}")
        ensure_directories([f"data/kagi_{category}"])

        # Save to JSON: written beside the file and moved over it, so that a write that fails cannot leave it half written. The move is
        # the one of the family (``replace_file``): it tries again while a reader holds the file open (T-397).
        output_file = os.path.join(output_dir, f"kagi_{category}.json")
        temporary_file = f"{output_file}.tmp"
        try:
            with open(temporary_file, "w", encoding="utf-8") as f:
                json.dump(articles, f, indent=2, ensure_ascii=False)
            replace_file(temporary_file, output_file)
            logger.info(f"Saved {len(articles)} Kagi {category} articles to {output_file}")
        except (OSError, TypeError, ValueError) as e:
            if os.path.exists(temporary_file):
                os.remove(temporary_file)
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Error saving Kagi {category} articles to JSON: {type(e).__name__}")
            raise  # nothing reads a Kagi category without this file: the run has failed, and main() re-raises

        # Also save as CSV for easier viewing. No reader opens it, but its JSON is written by then: a copy that stays
        # unwritten is half a save, so the run ends with the cause instead of going on as if nothing happened.
        csv_file = os.path.join(output_dir, f"kagi_{category}.csv")
        try:
            import pandas as pd

            df = pd.DataFrame(articles)
            df.to_csv(csv_file, index=False, encoding="utf-8")
            logger.info(f"Saved Kagi {category} articles to {csv_file}")
        except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data, and its import
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Error saving Kagi {category} articles to CSV: {type(e).__name__}")
            raise  # the JSON is written and this copy is not: the run has failed, and main() re-raises


def main():
    """Main function to fetch and process Kagi RSS articles."""
    logger.info("Starting Kagi RSS ETL process")
    try:
        # Get articles from all Kagi RSS feeds
        all_articles = get_kagi_rss_data()

        if not any(articles for articles in all_articles.values()):
            logger.warning("No articles retrieved from any Kagi RSS feeds, ETL process cannot continue")
            raise RuntimeError("Kagi ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        # Process the articles
        processed_data = process_kagi_articles(all_articles)

        # Save articles by category
        save_kagi_articles(processed_data)

        total_articles = sum(len(articles) for articles in processed_data.values())
        logger.info(f"Kagi RSS ETL process completed successfully. Total articles processed: {total_articles}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in Kagi RSS ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    logger.info("Kagi RSS ETL script started")
    main()
    logger.info("Kagi RSS ETL script completed")
