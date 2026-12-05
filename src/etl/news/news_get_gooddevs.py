import json
import os
import re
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
logger = get_logger("GoodDevsETL")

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

RSS_URLS: list[str] = [
    "https://krebsonsecurity.com/feed/",
    "https://jvns.ca/atom.xml",
    "https://danluu.com/atom.xml",
    "https://simonwillison.net/atom/everything/",
    "https://stratechery.passport.online/feed/rss/CMaAXahiDxTEaGaQ9KeTh",
    "https://www.schneier.com/feed/atom/",
    "https://jacquesmattheij.com/rss.xml",
    "https://shkspr.mobi/blog/feed/atom",
    "http://blog.samaltman.com/posts.atom",
    "https://blog.codinghorror.com/rss",
    "https://drewdevault.com/blog/index.xml",
    "https://antirez.com/rss",
    "https://www.jeffgeerling.com/blog.xml",
    "https://fabiensanglard.net/rss.xml",
    "https://blog.jgc.org/feeds/posts/default",
    "https://www.reddit.com/domain/gwern.net/.rss",
    "https://martinfowler.com/feed.atom",
    "https://pluralistic.net/feed/",
    "https://dynomight.net/feed.xml",
    "https://mtlynch.io/index.xml",
    "https://blog.pragmaticengineer.com/feed/",
    "https://xeiaso.net/blog.rss",
    "https://www.astralcodexten.com/feed",
    "https://eli.thegreenplace.net/feeds/all.atom.xml",
    "https://xkcd.com/rss.xml",
    "https://longform.asmartbear.com/index.xml",
    "https://austinhenley.com/blog/feed.rss",
    "https://robertheaton.com/feed.xml",
    "https://cdn.jwz.org/blog/feed/",
    "https://www.marginalia.nu/log/index.xml",
    "https://calnewport.com/feed",
    "https://velvetshark.com/rss.xml",
    "https://tldr.tech/api/rss/tech",
]


class GoodDevsFeedUnavailable(RuntimeError):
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
        GoodDevsFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise GoodDevsFeedUnavailable(f"{label}: {cause}")


def get_gooddevs_articles(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetches articles from a curated list of tech authors and bloggers.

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
        List of news article dictionaries
    """

    articles = []

    for rss_url in RSS_URLS:
        logger.info(f"Processing RSS feed: {rss_url}")

        logger.info(f"Fetching RSS feed from {rss_url}")
        try:
            feed = _fetch_feed(rss_url, _host(rss_url), max_retries, retry_delay)
        except GoodDevsFeedUnavailable:
            continue  # logged with its cause by ``_fetch_feed``: one dead feed is not a dead source
        if not feed.entries:
            logger.warning(f"No entries found in RSS feed from {rss_url}")
            continue

        logger.debug(f"Found {len(feed.entries)} entries in RSS feed from {rss_url}")

        # Extract domain from the URL to use as a source identifier
        source_domain = re.search(r"https?://(?:www\.)?([^/]+)", rss_url)
        source = source_domain.group(1) if source_domain else "unknown"

        for entry in feed.entries:
            try:
                # Extract article data from the entry
                article = {
                    "title": entry.title if hasattr(entry, "title") else "",
                    "url": entry.link if hasattr(entry, "link") else "",
                    "published_at": "",  # Will handle different date formats below
                    "source": source,
                    "author": "",  # Will try to extract below
                    "article_id": entry.id if hasattr(entry, "id") else "",
                    "feed_source": rss_url,
                }

                # Handle different date formats
                if hasattr(entry, "published"):
                    article["published_at"] = entry.published
                elif hasattr(entry, "updated"):
                    article["published_at"] = entry.updated

                # Removed summary extraction to reduce noise

                # Handle different author formats
                if hasattr(entry, "author"):
                    article["author"] = entry.author
                elif hasattr(entry, "author_detail") and hasattr(entry.author_detail, "name"):
                    article["author"] = entry.author_detail.name
                else:
                    # Use domain as fallback for author
                    article["author"] = source

                # Extract tags/categories if available
                if hasattr(entry, "tags"):
                    article["tags"] = [tag.term for tag in entry.tags if hasattr(tag, "term")]
                elif hasattr(entry, "categories"):
                    article["tags"] = entry.categories
                else:
                    article["tags"] = []

                articles.append(article)
                logger.debug(f"Extracted article: {article['title']}")
            except (AttributeError, KeyError, TypeError) as e:
                logger.error(f"Error parsing RSS entry: {e!s}")
                continue

    # Remove duplicates based on article_id and title
    unique_articles = {}
    unique_titles = set()

    for article in articles:
        # First check if we've seen this title before
        title = article.get("title", "").strip()
        article_id = article.get("article_id", "")
        url = article.get("url", "")

        # Use URL as a fallback ID if article_id is empty
        identifier = article_id if article_id else url

        if title and title not in unique_titles and identifier not in unique_articles:
            unique_titles.add(title)
            unique_articles[identifier] = article

    articles = list(unique_articles.values())
    logger.info(f"Retrieved {len(articles)} unique articles from author RSS feeds")
    return articles


def process_gooddevs_articles(
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform articles into a standardized format.

    Args:
        articles: List of raw article dictionaries

    Returns:
        List of processed article dictionaries
    """
    logger.info(f"Processing {len(articles)} articles from tech authors")
    processed_articles = []

    for article in articles:
        try:
            processed_article = {
                "title": article.get("title", ""),
                "url": article.get("url", ""),
                "source": article.get("source", "unknown"),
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
            logger.error(f"Error processing article: {e!s}")
            continue

    logger.info(f"Successfully processed {len(processed_articles)} articles")
    return processed_articles


def main():
    """Main function to fetch and process articles from top tech authors."""
    logger.info("Starting Good Devs RSS ETL process")
    try:
        # Ensure output directory exists
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/gooddevs")
        ensure_directories(["data/gooddevs"])

        # Get articles from the RSS feeds
        articles = get_gooddevs_articles()

        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError(f"Good Devs ETL read nothing: no entries from any of its {len(RSS_URLS)} feeds; nothing was saved and the previous files are kept")

        # Process the articles
        processed_articles = process_gooddevs_articles(articles)

        # Save to JSON file
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_file = os.path.join(output_dir, f"gooddevs_{timestamp}.json")
        with open(output_file, "w") as f:
            json.dump(processed_articles, f, indent=2)
        logger.debug(f"Saved JSON data to {output_file}")

        # Also save latest version
        latest_file = os.path.join(output_dir, "gooddevs_latest.json")
        with open(latest_file, "w") as f:
            json.dump(processed_articles, f, indent=2)

        # Also save as CSV for easier viewing
        csv_file = os.path.join(output_dir, f"gooddevs_{timestamp}.csv")
        import pandas as pd

        pd.DataFrame(processed_articles).to_csv(csv_file, index=False)
        logger.debug(f"Saved CSV data to {csv_file}")

        # Save latest CSV version
        latest_csv = os.path.join(output_dir, "gooddevs_latest.csv")
        pd.DataFrame(processed_articles).to_csv(latest_csv, index=False)

        logger.info(f"Saved {len(processed_articles)} processed articles to {output_file} and {csv_file}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        logger.error(f"Error in Good Devs ETL process: {e!s}", exc_info=True)
        raise


if __name__ == "__main__":
    logger.info("Good Devs RSS ETL script started")
    # Run the main function
    main()
    logger.info("Good Devs RSS ETL script completed")
