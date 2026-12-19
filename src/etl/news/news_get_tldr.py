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
previous files are kept. A feed that stays unread, or that answers with no
entry, keeps in the file the articles it had in the previous one, with their
dates as they are and in its place among the editions, and a warning says how
many were kept (T-519). A feed that came back without entries, whatever the
matter, was asked for again at once, three times: now only an attempt worth
making is followed by another, ``retry_delay`` seconds later, and a feed that
answered, with entries or without, is not asked for again.

Usage:
    uv run python src/etl/news/news_get_tldr.py

Output:
    - JSON file: data/tldr/tldr_news.json
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests

from src.etl.news._feed import HEADERS, REQUEST_TIMEOUT, TRANSIENT_ERRORS, each_feed_in_its_place, kept_of_missing_feeds, parse, refusal
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.news.news_get_tldr")

FEEDS: dict[str, str] = {
    "tldr.tech/tech": "https://tldr.tech/api/rss/tech",
    "tldr.tech/ai": "https://tldr.tech/api/rss/ai",
    "tldr.tech/data": "https://tldr.tech/api/rss/data",
}
LATEST_FILE = "tldr_news.json"
# How the warning of an edition that gave nothing ends, by the way it gave nothing (T-519).
COULD_NOT_BE_READ = "the feed could not be read in this run"
GAVE_NO_ARTICLE = "the feed gave no article in this run"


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


def get_tldr_articles(max_retries: int = 3, retry_delay: int = 5, missing: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Fetch and merge the TLDR newsletter feeds.

    Args:
        max_retries: Attempts at most per feed when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.
        missing: A dict the caller owns. Each edition that gave no article in this run, because no attempt read its feed or
            because it answered with nothing, gets an item: its key in ``FEEDS``, and the words that end its warning, for
            ``keep_missing_feeds`` (T-519). Nothing is written when it is None.

    Returns:
        List of article dictionaries tagged with their edition source.
    """
    articles: list[dict[str, Any]] = []
    for source_name, url in FEEDS.items():
        logger.info(f"Fetching {url}")
        try:
            feed = _fetch_feed(url, source_name, max_retries, retry_delay)
        except TldrFeedUnavailable:
            if missing is not None:
                missing[source_name] = COULD_NOT_BE_READ  # logged with its cause by ``_fetch_feed``: one dead edition is not a dead source
            continue
        if not feed.entries:
            logger.warning(f"No entries in {source_name}")  # the edition, as the lines of a failed request name it: never the address (T-446)
            if missing is not None:
                missing[source_name] = GAVE_NO_ARTICLE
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


def keep_missing_feeds(articles: list[dict[str, Any]], missing: dict[str, str]) -> list[dict[str, Any]]:
    """The articles of the run with those of the editions that gave nothing, kept from the previous file (T-519).

    An edition that was down, or that answered with no entry, took its articles out of the file until it gave some again,
    and the run ended well. Each edition of ``missing`` now gives the articles it has in the previous ``tldr_news.json``, as
    they are there, dates and all, in its place: the file goes by edition, in the order of ``FEEDS``, as every run. A kept
    article whose URL, or title when it carries none, an edition of the run gives again is left out, and is not counted: a
    story that runs in several editions is kept once, as in every run. One warning per edition names it and says how many
    were kept, or that the previous file held none of them (T-438): never the address of its feed. A previous file that is
    there and cannot be read whole ends the run with its error before anything is written (T-496). The previous file is not
    read while ``missing`` is empty. The reading and the warnings are those of the helper of the family.

    Args:
        articles: The articles that were read.
        missing: The key in ``FEEDS`` of each edition that gave nothing in this run, with the words that end its warning.

    Returns:
        ``articles`` with the kept ones, each edition in its place.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return articles
    previous_file = os.path.join(get_project_root(), "data", "tldr", LATEST_FILE)
    given = {article.get("url") or article.get("title", "") for article in articles}
    kept = kept_of_missing_feeds(missing, previous_file, by="source", record="article", records="articles", logger=logger, drop=lambda article: (article.get("url") or article.get("title", "")) in given)
    return each_feed_in_its_place(articles, kept, FEEDS, "source")


def main():
    """Main function to fetch and save TLDR articles."""
    logger.info("Starting tldr.tech ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data", "tldr")
        ensure_directories(["data/tldr"])

        missing: dict[str, str] = {}  # the editions that gave nothing, and why: their articles of the previous file are kept (T-519)
        articles = get_tldr_articles(missing=missing)
        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError("TLDR ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")
        articles = keep_missing_feeds(articles, missing)  # what was read alone decides whether the run fails: a kept article never saves it

        output_file = os.path.join(output_dir, LATEST_FILE)
        write_json_whole(output_file, articles)
        logger.info(f"Saved {len(articles)} articles to {output_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in tldr.tech ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
