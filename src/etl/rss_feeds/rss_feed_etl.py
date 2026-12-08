"""Generic RSS/Atom Feed ETL Pipeline.

Parses RSS and Atom feeds from a configurable list of URLs, transforms
into a unified format, and loads to JSON for Knowledge Garden consumption.

The feed is read through ``src/utils/feed_fetch.py``, the helper the feed modules of the family share (T-392): asked for
with ``requests`` and handed to ``feedparser`` as bytes (T-374). Until then ``feedparser.parse`` made the request itself,
and it raises for neither an HTTP error nor a connection never made, and nothing held a timeout on the socket. A feed
that cannot be read is ONE ERROR line with its cause (the HTTP status, or the class of the exception: never the
address): the run goes on with the others, and fails when none could be read. A connection error, a timeout, a 429 and
a 5xx are tried again, three attempts in all; any other 4xx, and a 4xx or a 5xx that carries Cloudflare's challenge
header, are not. No title is read for it: a feed called «Just a moment» is a feed. Every request carries the descriptive
User-Agent of T-336. No line names a feed by its address: its name, or its host when it is configured without one (T-397).

One level retries (T-397): the helper asks a feed three times, and the base class asks ``extract`` once, where it asks
the other ETLs four times. A run in which every feed failed still fails on its own: one failure in the circuit breaker,
and ``failed`` in its summary.
"""

import os
from datetime import UTC, datetime
from urllib.parse import urlsplit

from src.etl.base import BaseETL
from src.exceptions.base import error_text
from src.utils.feed_fetch import FeedUnavailable, fetch_feed
from src.utils.file_system import write_json_whole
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


def _host(url: str) -> str:
    """The host of ``url``: what names a feed configured without a name, where its address used to."""
    return urlsplit(url).hostname or "?"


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
        max_retries: int = 0,
        **kwargs,
    ):
        """Initialize RSSFeedETL.

        Args:
            name: ETL pipeline name.
            feeds: List of dicts with 'url' and 'name' keys.
            max_entries_per_feed: Cap entries per feed.
            max_retries: How many times the base class asks a stage again after it raised, which ``extract`` does when
                every feed failed. 0, where the base class gives the other ETLs 3 (T-397): the helper already asks a
                feed that failed three times, 5 s apart, and a second level made up to twelve requests per feed and run.
            **kwargs: Additional BaseETL keyword arguments.
        """
        super().__init__(name=name, max_retries=max_retries, **kwargs)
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
            # What names the feed in the output: its name, or its address when it is configured without one
            feed_name = feed_cfg.get("name", feed_url)
            # What names the feed in the lines of the log: its name, or its host when it is configured without one (T-397). Never its address
            label = feed_cfg.get("name") or _host(feed_url)
            self.logger.info(f"Parsing feed: {label}")

            try:
                parsed = fetch_feed(feed_url, label, self.logger)

                if parsed.bozo and not parsed.entries:
                    # The class of the error, and its message when it quotes no address (T-410)
                    self.logger.warning(f"Feed '{label}' returned errors: {error_text(parsed.bozo_exception)}")
                    continue

                entries = parsed.entries[: self.max_entries_per_feed]
                for entry in entries:
                    entry["_feed_name"] = feed_name
                    entry["_feed_url"] = feed_url
                all_entries.extend(entries)
                self.logger.info(f"  → Got {len(entries)} entries from '{label}'")

            except FeedUnavailable as exc:
                # A failed request is not a feed without entries. The helper logged each attempt worth another; this is the one
                # line of the failure, with its cause. Counted, and the run goes on
                self.logger.error(f"  → Error parsing feed '{label}' after {exc.attempts} attempt{'s' if exc.attempts > 1 else ''}: {exc.cause}")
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

                # Parse date — feedparser gives 'published_parsed' as time.struct_time, in UTC: the stamp names that zone (T-426);
                # the fallback below keeps the text of the feed as it came. The six fields are named, not starred: mypy refuses a
                # starred tuple of no known length next to a keyword ("gets multiple values for keyword argument tzinfo")
                published_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if published_parsed:
                    year, month, day, hour, minute, second = published_parsed[:6]
                    published_at = datetime(year, month, day, hour, minute, second, tzinfo=UTC).isoformat()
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
                # The class of the error, and its message only when it quotes no address (T-410): an error raised while an entry is read can
                # quote one (T-483)
                self.logger.warning(f"Skipping entry due to transform error: {error_text(e)}")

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
        write_json_whole(ts_path, data)

        latest_path = os.path.join(self.output_dir, "latest.json")
        write_json_whole(latest_path, data)

        self.logger.info(f"Saved {len(data)} entries → {latest_path}")
        self.metrics.records_loaded = len(data)


if __name__ == "__main__":
    etl = RSSFeedETL()
    etl.run()
