"""Generic RSS/Atom Feed ETL Pipeline.

Parses RSS and Atom feeds from a configurable list of URLs, transforms
into a unified format, and loads to JSON for Knowledge Garden consumption.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes (T-374). Until then ``feedparser.parse``
made the request itself, and it raises for neither an HTTP error nor a connection never made, and nothing held a timeout
on the socket. A feed that cannot be read is ONE ERROR line with its cause (the HTTP status, or the class of the
exception: never the address): the run goes on with the others, and fails when none could be read. A connection error, a
timeout, a 429 and a 5xx are tried again, three attempts in all; any other 4xx, and an answer that carries a challenge,
are not.
"""

import json
import logging
import os
import time
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import feedparser
import feedparser.http  # type: ignore[import-untyped]  # the override in pyproject names feedparser, not its submodules
import requests

from src.etl.base import BaseETL
from src.utils.text import html_to_text, plain_excerpt

# Default feeds — add more as needed
DEFAULT_FEEDS: list[dict[str, str]] = [
    {
        "url": "https://tom-doerr.github.io/repo_posts/feed.xml",
        "name": "Tom Doerr Repo Posts",
    },
    {
        "url": "https://research.google/blog/rss/",
        "name": "Google Research Blog",
    },
    {
        "url": "https://netflixtechblog.com/feed",
        "name": "Netflix TechBlog",
    },
    {
        "url": "https://engineering.fb.com/feed/",
        "name": "Meta Engineering",
    },
]


# The request as feedparser makes it: the user agent and the headers it sent while it fetched the feeds itself, so
# that the answer does not change (``Accept`` is its own).
HEADERS = {"User-Agent": feedparser.USER_AGENT, "Accept": feedparser.http.ACCEPT_HEADER, "Accept-Encoding": "gzip, deflate", "A-IM": "feed"}
REQUEST_TIMEOUT = 30  # seconds for one request: a feed that hangs no longer holds the script until the orchestrator's limit
MAX_ATTEMPTS = 3  # a connection error, a timeout, a 429 and a 5xx are worth another attempt: three at most
RETRY_DELAY = 5  # seconds between two attempts
# Worth another attempt: the connection fails, the answer does not come in time, or it is cut while it is read.
TRANSIENT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError)
# Cloudflare's interstitial. A plain client never passes it, so such an answer is never tried again.
CHALLENGE_HEADER = "cf-mitigated"
CHALLENGE_VALUE = "challenge"
CHALLENGE_TITLE = "<title>Just a moment"


class FeedUnavailable(RuntimeError):
    """A feed could not be read. The message names the feed and the cause: never the address."""


def _refusal(response: requests.Response) -> tuple[str, bool] | None:
    """Why an answer is not the feed asked for, and whether another attempt may get it; ``None`` when it may be the feed.

    The retry policy of the family (T-375): a 429 and a 5xx are tried again; any other 4xx is not, nor is a challenge.
    The status is the one of the final answer: ``requests`` follows a redirect itself, where feedparser kept the status of
    the first hop. A 3xx that is still the final answer therefore led nowhere, and is a failed request like a 4xx.
    """
    status = response.status_code
    head = response.content[:4000].decode("utf-8", errors="replace")
    if response.headers.get(CHALLENGE_HEADER, "").lower() == CHALLENGE_VALUE or CHALLENGE_TITLE in head:
        return f"HTTP {status}, Cloudflare challenge", False
    if status == 429:
        return "HTTP 429, rate limited", True
    if status >= 500:
        return f"HTTP {status}", True
    if status >= 300:
        return f"HTTP {status}", False
    return None


def _parse(response: requests.Response) -> feedparser.FeedParserDict:
    """The document of ``response`` as a feed, with what feedparser keeps when it makes the request itself.

    The headers of the answer settle the character set, and where the document came from completes a relative link.
    Given the bytes alone, feedparser leaves a relative link as it is and may read the document in another encoding.
    """
    headers = {name.lower(): value for name, value in response.headers.items()}
    return feedparser.parse(response.content, response_headers=headers | {"content-location": urljoin(response.url, headers.get("content-location", ""))})


def _host(url: str) -> str:
    """The host of ``url``: what names a feed configured without a name, where its address used to."""
    return urlsplit(url).hostname or "?"


def _fetch_feed(url: str, label: str, logger: logging.Logger) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``RETRY_DELAY`` seconds between two, ``MAX_ATTEMPTS`` at most.

    Args:
        url: The address of the feed. It is asked for, and never named in the lines this helper logs.
        label: What names the feed in the log: its name, or its host when it is configured without one.
        logger: Where the attempts worth another and the failure are logged.

    Returns:
        The feed, parsed.

    Raises:
        FeedUnavailable: When no attempt gave the feed. The failure is logged first, as one ERROR line that names the
            feed and the cause: an HTTP status, or the class of the exception.
    """
    cause, again = "", False
    for attempt in range(1, MAX_ATTEMPTS + 1):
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
        if not again:
            break
        if attempt < MAX_ATTEMPTS:
            logger.warning(f"  → Attempt {attempt}/{MAX_ATTEMPTS} for '{label}' failed: {cause}; trying again in {RETRY_DELAY} seconds")
            time.sleep(RETRY_DELAY)
    logger.error(f"  → Error parsing feed '{label}' after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise FeedUnavailable(f"{label}: {cause} after {attempt} attempt{'s' if attempt > 1 else ''}")


class RSSFeedETL(BaseETL):
    """ETL pipeline for RSS/Atom feeds.

    Uses feedparser to extract entries from one or more feed URLs, read from
    the bytes ``requests`` fetches, normalises them, and outputs JSON for
    Knowledge Garden.
    """

    def __init__(
        self,
        name: str = "rss_feeds",
        feeds: list[dict[str, str]] | None = None,
        max_entries_per_feed: int = 50,
        **kwargs,
    ):
        """Initialize RSSFeedETL.

        Args:
            name: ETL pipeline name.
            feeds: List of dicts with 'url' and 'name' keys.
            max_entries_per_feed: Cap entries per feed.
            **kwargs: Additional BaseETL keyword arguments.
        """
        super().__init__(name=name, **kwargs)
        self.feeds = feeds or DEFAULT_FEEDS
        self.max_entries_per_feed = max_entries_per_feed

    def extract(self) -> list[dict]:
        """Fetch and parse all configured RSS/Atom feeds.

        A feed that cannot be read is logged as an error and skipped while the others answer; when every one of them
        failed, the stage raises, so the base class counts a failed run and not an empty one (T-214).
        """
        all_entries: list[dict] = []
        failed = 0

        for feed_cfg in self.feeds:
            feed_url = feed_cfg["url"]
            feed_name = feed_cfg.get("name", feed_url)
            # What names the feed in the line of a failure: its name, or its host when it is configured without one
            label = feed_cfg.get("name") or _host(feed_url)
            self.logger.info(f"Parsing feed: {feed_name} ({feed_url})")

            try:
                parsed = _fetch_feed(feed_url, label, self.logger)

                if parsed.bozo and not parsed.entries:
                    self.logger.warning(f"Feed '{feed_name}' returned errors: {parsed.bozo_exception}")
                    continue

                entries = parsed.entries[: self.max_entries_per_feed]
                for entry in entries:
                    entry["_feed_name"] = feed_name
                    entry["_feed_url"] = feed_url
                all_entries.extend(entries)
                self.logger.info(f"  → Got {len(entries)} entries from '{feed_name}'")

            except FeedUnavailable:
                # A failed request is not a feed without entries: the helper said why, once. Counted, and the run goes on
                failed += 1
            except Exception as e:  # broad by design: what reading an external feed raises outside the request. The class of the exception is the cause, never its message
                self.logger.error(f"  → Error parsing feed '{label}': {type(e).__name__}")
                failed += 1

        # Every feed failed: a failed run for BaseETL.run(), not the empty one an empty list would make of it (T-214)
        if self.feeds and failed == len(self.feeds):
            raise RuntimeError(f"RSS feeds ETL read nothing: none of the {len(self.feeds)} feeds asked could be read; nothing was saved and the previous file is kept")

        self.logger.info(f"Total extracted entries: {len(all_entries)}")
        self.metrics.records_extracted = len(all_entries)
        return all_entries

    def transform(self, data: list[dict]) -> list[dict]:
        """Transform feed entries into Knowledge Garden format.

        Args:
            data: Raw feedparser entry dicts.

        Returns:
            Normalised article dicts.
        """
        transformed: list[dict] = []

        for entry in data:
            try:
                title = html_to_text(entry.get("title")) or "Untitled"
                link = entry.get("link", "")
                # Plain text, cut for a short description
                description = plain_excerpt(entry.get("summary", entry.get("description", "")), 500)

                # Parse date — feedparser gives 'published_parsed' as time.struct_time
                published_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if published_parsed:
                    published_at = datetime(*published_parsed[:6]).isoformat()
                else:
                    published_at = entry.get("published", entry.get("updated", ""))

                feed_name = entry.get("_feed_name", "RSS")

                transformed.append(
                    {
                        "title": title,
                        "url": link,
                        "description": description,
                        "published_at": str(published_at),
                        "source": f"RSS ({feed_name})",
                        "author": entry.get("author", feed_name),
                    }
                )
            except Exception as e:
                self.logger.warning(f"Skipping entry due to transform error: {e}")

        self.logger.info(f"Transformed {len(transformed)} entries")
        self.metrics.records_transformed = len(transformed)
        return transformed

    def load(self, data: list[dict]) -> None:
        """Write feed entries to JSON."""
        if not data:
            self.logger.warning("No data to load.")
            return

        os.makedirs(self.output_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        ts_path = os.path.join(self.output_dir, f"rss_feeds_{timestamp}.json")
        with open(ts_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        latest_path = os.path.join(self.output_dir, "latest.json")
        with open(latest_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        self.logger.info(f"Saved {len(data)} entries → {latest_path}")
        self.metrics.records_loaded = len(data)


if __name__ == "__main__":
    etl = RSSFeedETL()
    etl.run()
