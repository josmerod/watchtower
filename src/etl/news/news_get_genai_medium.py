"""ETL module for fetching Generative AI articles from Medium.

This module retrieves articles related to Generative AI, LLMs, and related
topics from various Medium RSS feeds. The fetched data is then
processed and saved into JSON and CSV files.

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
"""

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
from src.utils.text import html_to_text, plain_excerpt

# Initialize logger for this module
logger = get_logger("MediumGenAIETL")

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
    "https://medium.com/feed/tag/generative-ai",
    "https://medium.com/feed/tag/llm",
    "https://medium.com/feed/tag/genai",
    "https://medium.com/feed/tag/agents",
    "https://medium.com/feed/tag/ai",
    "https://medium.com/feed/tag/prompt-engineering",
    "https://medium.com/feed/tag/data-science",
    "https://medium.com/feed/tag/machine-learning",
    "https://medium.com/feed/tag/deep-learning",
    "https://medium.com/feed/tag/natural-language-processing",
    "https://medium.com/feed/tag/computer-vision",
    "https://medium.com/feed/tag/nlp",
]


class MediumGenaiFeedUnavailable(RuntimeError):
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
        MediumGenaiFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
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
    raise MediumGenaiFeedUnavailable(f"{label}: {cause}")


def _label(url: str) -> str:
    """What names a Medium feed in the log: its host and its tag, never the address."""
    return f"{_host(url)}, tag {url.rsplit('/', 1)[-1]}"


def get_medium_genai_data(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetches generative AI articles from Medium by parsing multiple RSS feeds.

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
            feed = _fetch_feed(rss_url, _label(rss_url), max_retries, retry_delay)
        except MediumGenaiFeedUnavailable:
            continue  # logged with its cause by ``_fetch_feed``: one dead feed is not a dead source
        if not feed.entries:
            logger.warning(f"No entries found in RSS feed from {rss_url}")
            continue

        logger.debug(f"Found {len(feed.entries)} entries in RSS feed from {rss_url}")

        for entry in feed.entries:
            try:
                # Extract article data from the entry
                article = {
                    "title": entry.title if hasattr(entry, "title") else "",
                    "url": entry.link if hasattr(entry, "link") else "",
                    "published_at": (entry.published if hasattr(entry, "published") else ""),
                    "source": "medium.com",
                    "author": entry.author if hasattr(entry, "author") else "",
                    "summary": (entry.summary if hasattr(entry, "summary") else ""),
                    "medium_id": entry.id if hasattr(entry, "id") else "",
                    "feed_source": rss_url,
                }

                # Extract tags/categories if available
                if hasattr(entry, "tags"):
                    article["tags"] = [tag.term for tag in entry.tags if hasattr(tag, "term")]

                # Extract source domain from entry
                if hasattr(entry, "link"):
                    source_match = re.search(r"https?://([^/]+)", entry.link)
                    if source_match:
                        article["source"] = source_match.group(1)

                articles.append(article)
                logger.debug(f"Extracted article: {article['title']}")
            except (AttributeError, KeyError, TypeError) as e:
                logger.error(f"Error parsing RSS entry: {e!s}")
                continue

    # Remove duplicates based on medium_id and title
    unique_articles = {}
    unique_titles = set()

    for article in articles:
        # First check if we've seen this title before
        title = article.get("title", "").strip()
        medium_id = article.get("medium_id", "")

        if title and title not in unique_titles and medium_id not in unique_articles:
            unique_titles.add(title)
            unique_articles[medium_id] = article

    articles = list(unique_articles.values())
    logger.info(f"Retrieved {len(articles)} unique articles from Medium RSS feeds")
    return articles


def process_medium_articles(
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform Medium articles into a standardized format.

    Args:
        articles: List of raw article dictionaries from Medium

    Returns:
        List of processed article dictionaries
    """
    logger.info(f"Processing {len(articles)} Medium Generative AI articles")
    processed_articles = []

    for article in articles:
        try:
            # The feed's summary is HTML around the cover image: plain text, cut like the RSS feeds (T-190)
            summary = plain_excerpt(article.get("summary", ""), 500)
            processed_article = {
                "title": html_to_text(article.get("title", "")),
                "url": article.get("url", ""),
                "source": article.get("source", "medium.com"),
                "published_at": article.get("published_at", ""),
                # The News tab reads the text at the top level; under metadata nothing did
                "summary": summary,
                "metadata": {
                    "api_source": "medium_rss",
                    "processed_at": datetime.now().isoformat(),
                    "medium_id": article.get("medium_id", ""),
                    "author": article.get("author", ""),
                    "tags": article.get("tags", []),
                    "summary": summary,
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
    """Main function to fetch and process Medium Generative AI articles."""
    logger.info("Starting Medium Generative AI ETL process")
    try:
        # Ensure output directory exists
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/medium_genai")
        ensure_directories(["data/medium_genai"])

        # Get articles from the RSS feeds
        articles = get_medium_genai_data()

        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError(f"Medium Generative AI ETL read nothing: no entries from any of its {len(RSS_URLS)} feeds; nothing was saved and the previous files are kept")

        # Process the articles
        processed_articles = process_medium_articles(articles)

        # Save to JSON file
        output_file = os.path.join(output_dir, "medium_genai.json")
        with open(output_file, "w") as f:
            json.dump(processed_articles, f, indent=2)
        logger.debug(f"Saved JSON data to {output_file}")

        # Also save as CSV for easier viewing
        csv_file = os.path.join(output_dir, "medium_genai.csv")
        import pandas as pd

        pd.DataFrame(processed_articles).to_csv(csv_file, index=False)
        logger.debug(f"Saved CSV data to {csv_file}")

        logger.info(f"Saved {len(processed_articles)} processed articles to {output_file} and {csv_file}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        logger.error(f"Error in Medium Generative AI ETL process: {e!s}", exc_info=True)
        raise


if __name__ == "__main__":
    logger.info("Medium Generative AI ETL script started")
    # Run the main function
    main()
    logger.info("Medium Generative AI ETL script completed")
