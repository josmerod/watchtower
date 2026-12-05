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

import json
import os
import time
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http  # type: ignore[import-untyped]  # the override in pyproject names feedparser, not its submodules
import requests

from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger

logger = get_logger("TldrETL")

FEEDS: dict[str, str] = {
    "tldr.tech/tech": "https://tldr.tech/api/rss/tech",
    "tldr.tech/ai": "https://tldr.tech/api/rss/ai",
    "tldr.tech/data": "https://tldr.tech/api/rss/data",
}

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


class TldrFeedUnavailable(RuntimeError):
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
            logger.warning(f"No entries in {url}")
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
                            "processed_at": datetime.now().isoformat(),
                        },
                    }
                )
            except (AttributeError, KeyError, TypeError) as e:
                logger.error(f"Error parsing entry from {source_name}: {e!s}")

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
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(articles, f, indent=2, ensure_ascii=False)
        logger.info(f"Saved {len(articles)} articles to {output_file}")

        csv_file = os.path.join(output_dir, "tldr_news.csv")
        import pandas as pd

        pd.DataFrame(articles).to_csv(csv_file, index=False)
        logger.info(f"Saved CSV data to {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        logger.error(f"Error in tldr.tech ETL process: {e!s}", exc_info=True)
        raise


if __name__ == "__main__":
    main()
