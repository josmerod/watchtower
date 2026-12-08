"""Substack Newsletter ETL Pipeline.

Extracts post metadata from configured Substack newsletters from their native RSS feeds, transforms it into a unified
format, and loads it to JSON for Knowledge Garden consumption.

The feed is read through ``src/utils/feed_fetch.py``, the helper the feed modules of the family share (T-392): asked for
with ``requests`` and handed to ``feedparser`` as bytes (T-374). Until then ``feedparser.parse`` made the request itself,
and it raises for neither an HTTP error nor a connection never made, and nothing held a timeout on the socket. A
newsletter that cannot be read is ONE ERROR line with its cause (the HTTP status, or the class of the exception: never
the address): the run goes on with the others, and fails when none could be read. A connection error, a timeout, a 429
and a 5xx are tried again, three attempts in all; any other 4xx, and a 4xx or a 5xx that carries Cloudflare's challenge
header, are not. No title is read for it: a newsletter called «Just a moment» is a newsletter.

A newsletter is a slug, and its feed is the one Substack serves under it; or a dict with the slug and the full address
of its feed, for a newsletter on its own domain (T-397). Every request carries the descriptive User-Agent of T-336.
No line names a newsletter by the address of its feed: by its slug (T-397).

One level retries (T-397): the helper asks a feed three times, and the base class asks ``extract`` once, where it asks
the other ETLs four times. A run in which every feed failed still fails on its own: one failure in the circuit breaker,
and ``failed`` in its summary.
"""

import os
from datetime import UTC, datetime

from src.etl.base import BaseETL
from src.exceptions.base import error_text
from src.utils.feed_fetch import FeedUnavailable, fetch_feed
from src.utils.file_system import write_json_whole
from src.utils.text import html_to_text, plain_excerpt

# Newsletter slugs — add more as needed. A newsletter on its own domain is a dict with its slug and the address of its feed: Substack
# answers 404 under the slug.
DEFAULT_NEWSLETTERS: list[str | dict[str, str]] = [
    "aimadesimple0",  # AI Made Simple by Nitin Sharma
    "adhdweasel",  # The ADHD Weasel
    {"slug": "interconnects", "url": "https://www.interconnects.ai/feed"},  # Interconnects (AI research) by Nathan Lambert
    "thepragmaticengineer",  # The Pragmatic Engineer (redirects to custom domain)
]


def _feed_address(newsletter: str | dict[str, str]) -> tuple[str, str]:
    """The slug of a newsletter and the address of its feed (T-397).

    A newsletter given as a dict takes the full address of its feed under ``url``, for one that Substack does not serve under its
    slug; the address built from the slug stays the default when it is absent.

    Raises:
        ValueError: A dict that names no slug. The message gives the keys it got, never a value: an address is a value.
    """
    if not isinstance(newsletter, dict):
        return newsletter, f"https://{newsletter}.substack.com/feed"
    slug = newsletter.get("slug")
    if not slug:
        raise ValueError(f"a newsletter given as a dict needs a slug, under 'slug': got the keys {sorted(newsletter)}")
    return slug, newsletter.get("url") or f"https://{slug}.substack.com/feed"


class SubstackETL(BaseETL):
    """ETL pipeline for Substack newsletters.

    Reads Substack's native RSS feeds ({slug}.substack.com/feed), or the feed at the address its configuration gives for
    a newsletter on its own domain, with feedparser, from the bytes ``requests`` fetches, to extract post metadata.
    """

    def __init__(
        self,
        name: str = "substack",
        newsletters: list[str | dict[str, str]] | None = None,
        max_posts_per_newsletter: int = 30,
        max_retries: int = 0,
        **kwargs,
    ):
        """Initialize SubstackETL.

        Args:
            name: ETL pipeline name (used for output directory).
            newsletters: Substack newsletter slugs; or dicts with a slug and, for a newsletter on its own domain, the
                address of its feed under ``url``.
            max_posts_per_newsletter: Max posts to fetch per newsletter.
            max_retries: How many times the base class asks a stage again after it raised, which ``extract`` does when
                every feed failed. 0, where the base class gives the other ETLs 3 (T-397): the helper already asks a
                feed that failed three times, 5 s apart, and a second level made up to twelve requests per feed and run.
            **kwargs: Additional BaseETL keyword arguments.
        """
        super().__init__(name=name, max_retries=max_retries, **kwargs)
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

        # Settled before the first request: a configuration that names no newsletter fails the run before anything is asked
        addresses = [_feed_address(newsletter) for newsletter in self.newsletters]
        for slug, feed_url in addresses:
            self.logger.info(f"Fetching RSS feed: {slug}")

            try:
                parsed = fetch_feed(feed_url, slug, self.logger)

                if parsed.bozo and not parsed.entries:
                    # The class of the error, and its message when it quotes no address (T-410)
                    self.logger.warning(f"Feed for '{slug}' returned errors: {error_text(parsed.bozo_exception)}")
                    continue

                entries = parsed.entries[: self.max_posts_per_newsletter]
                for entry in entries:
                    entry["_newsletter_slug"] = slug
                all_entries.extend(entries)
                self.logger.info(f"  → Got {len(entries)} posts from '{slug}'")

            except FeedUnavailable as exc:
                # A failed request is not a feed without posts. The helper logged each attempt worth another; this is the one
                # line of the failure, with its cause. Counted, and the run goes on
                self.logger.error(f"  → Error fetching '{slug}' after {exc.attempts} attempt{'s' if exc.attempts > 1 else ''}: {exc.cause}")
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

                # Parse date — feedparser gives 'published_parsed' as time.struct_time, in UTC: the stamp names that zone (T-426);
                # the fallback below keeps the text of the feed as it came. The six fields are named, not starred: mypy refuses a
                # starred tuple of no known length next to a keyword ("gets multiple values for keyword argument tzinfo")
                published_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
                if published_parsed:
                    year, month, day, hour, minute, second = published_parsed[:6]
                    published_at = datetime(year, month, day, hour, minute, second, tzinfo=UTC).isoformat()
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
                # The class of the error, and its message only when it quotes no address (T-410): an error raised while a post is read can
                # quote one (T-483)
                self.logger.warning(f"Skipping post due to transform error: {error_text(e)}")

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
        write_json_whole(ts_path, data)
        self.logger.info(f"Saved timestamped snapshot → {ts_path}")

        # Latest file (consumed by the dashboard)
        latest_path = os.path.join(self.output_dir, "latest.json")
        write_json_whole(latest_path, data)
        self.logger.info(f"Updated latest.json → {latest_path}")

        self.metrics.records_loaded = len(data)


if __name__ == "__main__":
    etl = SubstackETL()
    etl.run()
