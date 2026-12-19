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

A feed that gives nothing, because its request failed or because it answered with no entry, costs that feed alone (T-519):
the file of the run keeps the entries that feed had in the previous ``latest.json``, as they are there and in its place among
the feeds, and a warning says how many were kept, or that the previous file held none of it. What was read alone decides
how the run ends, as before: no kept entry saves a run that read nothing.
"""

import os
from datetime import UTC, datetime
from urllib.parse import urlsplit

from src.etl.base import BaseETL
from src.etl.news._feed import each_feed_in_its_place, kept_of_missing_feeds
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
LATEST_FILE = "latest.json"
# How the warning of a feed that gave nothing ends, by the way it gave nothing (T-519).
COULD_NOT_BE_READ = "the feed could not be read in this run"
GAVE_NO_ENTRY = "the feed gave no entry in this run"


def _host(url: str) -> str:
    """The host of ``url``: what names a feed configured without a name, where its address used to."""
    return urlsplit(url).hostname or "?"


def _source(feed_cfg: dict[str, str]) -> str:
    """What names a feed in the output: its name, or its address when it is configured without one."""
    return f"RSS ({feed_cfg.get('name', feed_cfg['url'])})"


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
        self._missing: dict[str, str] = {}  # what ``extract`` writes down: the feeds that gave nothing, and why (T-519)

    def extract(self) -> list[dict]:
        """Fetch and parse all configured RSS/Atom feeds.

        A feed that cannot be read is logged as an error and skipped while the others answer; when every one of them
        failed, the stage raises, so the base class counts a failed run and not an empty one (T-214). A feed that gives
        nothing, because its request failed or because it answered with no entry, goes into ``_missing`` with the words
        that end its warning: ``load`` keeps from the previous file the entries it had there (T-519).
        """
        all_entries: list[dict] = []
        failed = 0
        self._missing = {}  # asked again by the class after a failed attempt, the stage writes the attempt down alone

        for feed_cfg in self.feeds:
            feed_url = feed_cfg["url"]
            # What names the feed in the output: its name, or its address when it is configured without one
            feed_name = feed_cfg.get("name", feed_url)
            # What names the feed in the lines of the log: its name, or its host when it is configured without one (T-397). Never its address
            label = feed_cfg.get("name") or _host(feed_url)
            self.logger.info(f"Parsing feed: {label}")

            before, failed_before = len(all_entries), failed  # a feed that adds no entry gave nothing in this run (T-519)
            try:
                parsed = fetch_feed(feed_url, label, self.logger)

                if parsed.bozo and not parsed.entries:
                    # The class of the error, and its message when it quotes no address (T-410)
                    self.logger.warning(f"Feed '{label}' returned errors: {error_text(parsed.bozo_exception)}")
                else:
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
            if len(all_entries) == before:
                self._missing[_source(feed_cfg)] = COULD_NOT_BE_READ if failed > failed_before else GAVE_NO_ENTRY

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
        """Write feed entries to JSON, with those of the feeds that gave nothing, kept from the previous file (T-519)."""
        if not data:
            self.logger.warning("No data to load.")
            return

        data = self._keep_missing_feeds(data)
        os.makedirs(self.output_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        ts_path = os.path.join(self.output_dir, f"rss_feeds_{timestamp}.json")
        write_json_whole(ts_path, data)

        latest_path = os.path.join(self.output_dir, LATEST_FILE)
        write_json_whole(latest_path, data)

        self.logger.info(f"Saved {len(data)} entries → {latest_path}")
        self.metrics.records_loaded = len(data)

    def _keep_missing_feeds(self, data: list[dict]) -> list[dict]:
        """The entries of the run with those of the feeds that gave nothing, kept from the previous ``latest.json`` (T-519).

        A feed that was down, or that answered with no entry, took its entries out of the file until it gave some again,
        and the run ended well. Each feed of ``_missing`` now gives the entries it has in the previous ``latest.json``, as
        they are there, dates and all, in its place: the file goes by feed, in the order of ``feeds``, as every run. One
        warning per feed names it by its name, or by its host when it is configured without one, and says how many were
        kept, or that the previous file held none of them (T-438): never its address, which is what names it in the file
        then. A previous file that is there and cannot be read whole ends the load with ``ETLError`` before anything is
        written (T-496), and the class ends the run with it. The previous file is not read while no feed is missing.
        ``run()`` calls ``load`` only with entries: no kept entry saves a run that read nothing. The reading and the
        warnings are those of the helper of ``src.etl.news._feed``.

        Args:
            data: The entries of the run, transformed.

        Returns:
            ``data`` with the kept ones, each feed in its place.

        Raises:
            ETLError: The previous file is there and cannot be read whole.
        """
        if not self._missing:
            return data
        kept = kept_of_missing_feeds(
            self._missing,
            self.output_dir / LATEST_FILE,
            by="source",
            record="entry",
            records="entries",
            logger=self.logger,
            named={_source(feed): feed.get("name") or _host(feed["url"]) for feed in self.feeds},
            etl_name=self.name,
            phase="load",
        )
        return each_feed_in_its_place(data, kept, (_source(feed) for feed in self.feeds), "source")


if __name__ == "__main__":
    etl = RSSFeedETL()
    etl.run()
