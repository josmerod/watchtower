"""Substack Newsletter ETL Pipeline.

Extracts post metadata from configured Substack newsletters from their native RSS feeds, transforms it into a unified
format, and loads it to JSON for Knowledge Garden consumption.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes (T-374). Until then ``feedparser.parse``
made the request itself, and it raises for neither an HTTP error nor a connection never made, and nothing held a timeout
on the socket. A newsletter that cannot be read is ONE ERROR line with its cause (the HTTP status, or the class of the
exception: never the address): the run goes on with the others, and fails when none could be read. A connection error, a
timeout, a 429 and a 5xx are tried again, three attempts in all; any other 4xx, and an answer that carries a challenge,
are not.
"""

import json
import logging
import os
import time
from datetime import datetime
from urllib.parse import urljoin

import feedparser
import feedparser.http  # type: ignore[import-untyped]  # the override in pyproject names feedparser, not its submodules
import requests

from src.etl.base import BaseETL
from src.utils.text import html_to_text, plain_excerpt

# Newsletter slugs to scrape — add more as needed
DEFAULT_NEWSLETTERS: list[str] = [
    "aimadesimple0",  # AI Made Simple by Nitin Sharma
    "adhdweasel",  # The ADHD Weasel
    "interconnects",  # Interconnects (AI research) by Nathan Lambert
    "thepragmaticengineer",  # The Pragmatic Engineer (redirects to custom domain)
]

# The request as feedparser makes it: the user agent and the headers it sent while it fetched the feed itself, so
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


def _fetch_feed(url: str, slug: str, logger: logging.Logger) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``RETRY_DELAY`` seconds between two, ``MAX_ATTEMPTS`` at most.

    Args:
        url: The address of the feed. It is asked for, and never named in the lines this helper logs.
        slug: The newsletter the feed belongs to: what names it in the log.
        logger: Where the attempts worth another and the failure are logged.

    Returns:
        The feed, parsed.

    Raises:
        FeedUnavailable: When no attempt gave the feed. The failure is logged first, as one ERROR line that names the
            newsletter and the cause: an HTTP status, or the class of the exception.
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
            logger.warning(f"  → Attempt {attempt}/{MAX_ATTEMPTS} for '{slug}' failed: {cause}; trying again in {RETRY_DELAY} seconds")
            time.sleep(RETRY_DELAY)
    logger.error(f"  → Error fetching '{slug}' after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise FeedUnavailable(f"{slug}: {cause} after {attempt} attempt{'s' if attempt > 1 else ''}")


class SubstackETL(BaseETL):
    """ETL pipeline for Substack newsletters.

    Reads Substack's native RSS feeds ({slug}.substack.com/feed) with feedparser, from the
    bytes ``requests`` fetches, to extract post metadata.
    """

    def __init__(
        self,
        name: str = "substack",
        newsletters: list[str] | None = None,
        max_posts_per_newsletter: int = 30,
        **kwargs,
    ):
        """Initialize SubstackETL.

        Args:
            name: ETL pipeline name (used for output directory).
            newsletters: List of Substack newsletter slugs.
            max_posts_per_newsletter: Max posts to fetch per newsletter.
            **kwargs: Additional BaseETL keyword arguments.
        """
        super().__init__(name=name, **kwargs)
        self.newsletters = newsletters or DEFAULT_NEWSLETTERS
        self.max_posts_per_newsletter = max_posts_per_newsletter

    # ------------------------------------------------------------------ #
    # ETL phases
    # ------------------------------------------------------------------ #

    def extract(self) -> list[dict]:
        """Extract post metadata from Substack RSS feeds.

        A newsletter that cannot be read is logged as an error and skipped while the others answer; when every one of
        them failed, the stage raises, so the base class counts a failed run and not an empty one (PR 113).
        """
        all_entries: list[dict] = []
        failed = 0

        for slug in self.newsletters:
            feed_url = f"https://{slug}.substack.com/feed"
            self.logger.info(f"Fetching RSS feed: {feed_url}")

            try:
                parsed = _fetch_feed(feed_url, slug, self.logger)

                if parsed.bozo and not parsed.entries:
                    self.logger.warning(f"Feed for '{slug}' returned errors: {parsed.bozo_exception}")
                    continue

                entries = parsed.entries[: self.max_posts_per_newsletter]
                for entry in entries:
                    entry["_newsletter_slug"] = slug
                all_entries.extend(entries)
                self.logger.info(f"  → Got {len(entries)} posts from '{slug}'")

            except FeedUnavailable:
                # A failed request is not a feed without posts: the helper said why, once. Counted, and the run goes on
                failed += 1
            except Exception as e:  # broad by design: what reading an external feed raises outside the request. The class of the exception is the cause, never its message
                self.logger.error(f"  → Error fetching '{slug}': {type(e).__name__}")
                failed += 1

        # Every feed failed: a failed run for BaseETL.run(), not the empty one an empty list would make of it (T-214)
        if self.newsletters and failed == len(self.newsletters):
            raise RuntimeError(f"Substack ETL read nothing: none of the {len(self.newsletters)} feeds asked could be read; nothing was saved and the previous file is kept")

        self.logger.info(f"Total extracted posts: {len(all_entries)}")
        self.metrics.records_extracted = len(all_entries)
        return all_entries

    def transform(self, data: list[dict]) -> list[dict]:
        """Transform RSS entries into Knowledge Garden format.

        Args:
            data: Raw feedparser entry dicts from Substack RSS.

        Returns:
            Normalised article dicts.
        """
        transformed: list[dict] = []

        for entry in data:
            try:
                title = html_to_text(entry.get("title")) or "Untitled"
                link = entry.get("link", "")
                # Plain text, cut for a short description
                summary = plain_excerpt(entry.get("summary", entry.get("description", "")), 300)
                newsletter_slug = entry.get("_newsletter_slug", "unknown")

                # Parse date
                published_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if published_parsed:
                    published_at = datetime(*published_parsed[:6]).isoformat()
                else:
                    published_at = entry.get("published", entry.get("updated", ""))

                # Author — Substack feeds often include this
                author = entry.get("author", newsletter_slug)

                transformed.append(
                    {
                        "title": title,
                        "url": link,
                        "description": summary,
                        "published_at": str(published_at),
                        "source": f"Substack ({newsletter_slug})",
                        "author": author,
                        "newsletter": newsletter_slug,
                    }
                )
            except (AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError) as e:
                self.logger.warning(f"Skipping post due to transform error: {e}")

        self.logger.info(f"Transformed {len(transformed)} posts")
        self.metrics.records_transformed = len(transformed)
        return transformed

    def load(self, data: list[dict]) -> None:
        """Write transformed posts to JSON files.

        Args:
            data: Transformed article dicts.
        """
        if not data:
            self.logger.warning("No data to load.")
            return

        os.makedirs(self.output_dir, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # Timestamped snapshot
        ts_path = os.path.join(self.output_dir, f"substack_{timestamp}.json")
        with open(ts_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self.logger.info(f"Saved timestamped snapshot → {ts_path}")

        # Latest file (consumed by the dashboard)
        latest_path = os.path.join(self.output_dir, "latest.json")
        with open(latest_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self.logger.info(f"Updated latest.json → {latest_path}")

        self.metrics.records_loaded = len(data)


if __name__ == "__main__":
    etl = SubstackETL()
    etl.run()
