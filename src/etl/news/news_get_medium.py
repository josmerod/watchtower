"""ETL module for fetching Medium articles tagged technology or programming.

Medium publishes an RSS feed per tag with the ten latest stories carrying it.
This module reads the feeds of two general tags, ``technology`` and
``programming``, and saves what they hold to JSON and CSV files, as
``news_get_genai_medium.py`` does for the generative-AI tags. No key, no login:
the feeds are public.

What a feed gives (checked on 2026-11-30): per story, its title, its address, a
stable id (``https://medium.com/p/<id>``), the instant it was published, its
author, its tags, and a summary in HTML (the cover image and a snippet). Ten
stories per feed, which the two general tags turn over in minutes.

What it does not give: the text of a story. ``summary`` is the feed's snippet,
cut to 500 characters.

The address of a record is the story's without the ``source`` parameter the feed
adds to count the clicks made from it. A story carrying both tags is in both
feeds, under two such addresses: it is kept once, with the tags of both.

Usage:
    uv run python src/etl/news/news_get_medium.py

Output:
    - data/medium_general/medium_general.json  (read by the dashboard)
    - data/medium_general/medium_general.csv
"""

import os
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry
from src.utils.text import html_to_text, plain_excerpt

logger = get_logger("src.etl.news.news_get_medium")

TAG_FEEDS = ("https://medium.com/feed/tag/technology", "https://medium.com/feed/tag/programming")
PAUSE_BETWEEN_FEEDS_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30

# Cloudflare's interstitial. A plain client never passes it, so such an answer is not retried.
_CHALLENGE_HEADER = "cf-mitigated"
_CHALLENGE_VALUE = "challenge"
_CHALLENGE_TITLE = "<title>Just a moment"

_DOMAIN = re.compile(r"https?://([^/]+)")
# The feed ends every summary with a "Continue reading on …" link of its own.
_CONTINUE_LINK = re.compile(r'<p class="medium-feed-link">.*?</p>', re.S)


class MediumFeedsUnavailable(RuntimeError):
    """A feed could not be read: Medium refused the request, or answered something that is not the feed."""


def _story_link(link: str) -> str:
    """The story's address: the feed's link without its ``source`` parameter; the other parameters stay."""
    parts = urlsplit(link)
    query = urlencode([(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True) if name != "source"])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _label(url: str) -> str:
    """What names a Medium feed in the log: its tag, the last stretch of its address; never the address (T-446)."""
    return f"the Medium feed of tag {url.rsplit('/', 1)[-1]}"


def _published_iso(entry: Any) -> str:
    """The instant the entry was published, ISO 8601 in UTC; empty when the entry carries none that reads.

    The feed writes it as "Mon, 30 Nov 2026 11:20:08 GMT"; ISO is what the
    dashboard and the freshness watch read first, whatever the machine's
    language.
    """
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return ""
    return datetime(*parsed[:6]).replace(tzinfo=UTC).isoformat()  # feedparser hands the instant over in UTC


def parse_tag_feed(feed_body: bytes, feed_url: str) -> list[dict[str, Any]]:
    """The stories of one tag feed, in the feed's order (newest first).

    An entry without a title or a link is left out and counted.

    Args:
        feed_body: The feed as Medium serves it.
        feed_url: Its address, kept on each story as ``feed_source``.

    Returns:
        One raw article per story.

    Raises:
        MediumFeedsUnavailable: When the answer is not a feed that holds a story.
    """
    feed = feedparser.parse(feed_body)
    if feed.get("bozo"):
        # The class of the error, and its message when it quotes no address (T-410)
        logger.warning(f"Feed parse warning for {_label(feed_url)}: {error_text(feed.get('bozo_exception'))}")
    articles: list[dict[str, Any]] = []
    left_out = 0
    for entry in feed.entries:
        title = html_to_text(entry.get("title", ""))
        link = entry.get("link", "")
        if not title or not link:
            left_out += 1
            continue
        domain = _DOMAIN.search(link)
        articles.append(
            {
                "title": title,
                "url": _story_link(link),
                "published_at": _published_iso(entry),
                "source": domain.group(1) if domain else "medium.com",
                "author": entry.get("author", ""),
                "summary": entry.get("summary", ""),
                "medium_id": entry.get("id", ""),
                "feed_source": feed_url,
                "tags": [tag.get("term", "") for tag in entry.get("tags", []) if tag.get("term")],
            }
        )
    if not articles:
        raise MediumFeedsUnavailable(f"{feed_url} holds no story ({len(feed_body)} characters read, {left_out} entries without a title and a link): the feed changed or is empty")
    if left_out:
        logger.warning(f"Entries without a title and a link, left out: {left_out}")
    return articles


def merge_tag_feeds(feeds: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The stories of every feed, each once by address and newest first; a story in two feeds keeps the tags of both."""
    merged: dict[str, dict[str, Any]] = {}
    for articles in feeds:
        for article in articles:
            known = merged.get(article["url"])
            if known is None:
                merged[article["url"]] = article
                continue
            for tag in article["tags"]:
                if tag not in known["tags"]:
                    known["tags"].append(tag)
    return sorted(merged.values(), key=lambda article: article["published_at"], reverse=True)


@with_retry
def _get(url: str) -> requests.Response:
    """One GET. Network and server errors are retried with a backoff; a refusal is returned as it is."""
    response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 500:
        response.raise_for_status()
    return response


def refused_reason(response: requests.Response) -> str | None:
    """Why an answer is not the feed asked for, or ``None`` when it may be."""
    status = response.status_code
    head = response.content[:4000].decode("utf-8", errors="replace")
    if response.headers.get(_CHALLENGE_HEADER, "").lower() == _CHALLENGE_VALUE or _CHALLENGE_TITLE in head:
        return f"HTTP {status}, Cloudflare challenge"
    if status == 429:
        return "HTTP 429, rate limited"
    if status >= 400:
        return f"HTTP {status}"
    return None


def get_medium_articles() -> list[dict[str, Any]]:
    """Fetch the stories of every tag feed, one request per feed and a pause between two.

    Returns:
        The raw articles, as ``merge_tag_feeds`` orders them.

    Raises:
        MediumFeedsUnavailable: When a feed could not be fetched after the
            retries, was refused, or holds no story. Nothing is returned then:
            a run is whole or fails.
    """
    feeds: list[list[dict[str, Any]]] = []
    for index, feed_url in enumerate(TAG_FEEDS):
        if index:
            time.sleep(PAUSE_BETWEEN_FEEDS_SECONDS)
        logger.info(f"Fetching RSS feed from {feed_url}")
        try:
            response = _get(feed_url)
        except requests.RequestException as exc:
            raise MediumFeedsUnavailable(f"{feed_url} could not be fetched: {exc}") from exc
        reason = refused_reason(response)
        if reason:
            raise MediumFeedsUnavailable(f"{feed_url} did not answer the feed ({reason})")
        articles = parse_tag_feed(response.content, feed_url)
        logger.info(f"Found {len(articles)} entries in RSS feed from {feed_url}")
        feeds.append(articles)
    articles = merge_tag_feeds(feeds)
    logger.info(f"Retrieved {len(articles)} unique articles from the Medium tag feeds")
    return articles


def process_medium_articles(articles: list[dict[str, Any]], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Process raw Medium articles into the standardized format of the Medium sources.

    Args:
        articles: Raw article dictionaries from ``get_medium_articles``.
        now: The time of the run, for ``processed_at``; now (UTC) by default.
            A value without a zone is taken as UTC.

    Returns:
        Processed article dictionaries.
    """
    logger.info(f"Processing {len(articles)} Medium articles")
    moment = now or datetime.now(UTC)
    processed_at = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()
    processed_articles = []
    for article in articles:
        # The feed's summary is HTML around the cover image and a "Continue reading" link: the snippet alone, as plain text, cut like the RSS feeds (T-190)
        summary = plain_excerpt(_CONTINUE_LINK.sub("", article.get("summary", "")), 500)
        processed_articles.append(
            {
                "title": article.get("title", ""),
                "url": article.get("url", ""),
                "source": article.get("source", "medium.com"),
                "published_at": article.get("published_at", ""),
                # The News tab reads the text at the top level; under metadata nothing did
                "summary": summary,
                "metadata": {
                    "api_source": "medium_rss",
                    "processed_at": processed_at,
                    "medium_id": article.get("medium_id", ""),
                    "author": article.get("author", ""),
                    "tags": article.get("tags", []),
                    "summary": summary,
                    "feed_source": article.get("feed_source", ""),
                },
            }
        )
    logger.info(f"Successfully processed {len(processed_articles)} articles")
    return processed_articles


def save_medium_articles(articles: list[dict[str, Any]]) -> str:
    """Save processed articles to ``data/medium_general/medium_general.json`` and the CSV next to it.

    Returns:
        The path of the JSON file.
    """
    if not articles:
        raise ValueError("Nothing to save: the articles are empty")

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "medium_general")
    ensure_directories(["data/medium_general"])

    output_file = os.path.join(output_dir, "medium_general.json")
    write_json_whole(output_file, articles)
    logger.info(f"Saved {len(articles)} Medium articles to {output_file}")

    # Also save as CSV for easier viewing
    import pandas as pd

    pd.DataFrame(articles).to_csv(os.path.join(output_dir, "medium_general.csv"), index=False, encoding="utf-8")
    return output_file


def main() -> int:
    """Fetch, process and save the Medium articles.

    Returns:
        0 when the files were written; 1 when a feed could not be read, in
        which case nothing is written and the previous files are left as they
        were.
    """
    logger.info("Starting Medium ETL process")
    try:
        articles = get_medium_articles()
        save_medium_articles(process_medium_articles(articles))
    except MediumFeedsUnavailable as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Medium ETL failed: {type(exc).__name__}. medium_general.json is left as it was")
        return 1
    logger.info("Medium ETL process completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
