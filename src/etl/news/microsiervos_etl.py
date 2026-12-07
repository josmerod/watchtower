from datetime import UTC, datetime

import feedparser

from src.etl.base import SimpleETL
from src.exceptions.base import error_text
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger
from src.utils.text import html_to_text, plain_excerpt

logger = get_logger("src.etl.news.microsiervos_etl")

RSS_URL = "https://www.microsiervos.com/index.xml"
SOURCE_NAME = "microsiervos"


class MicrosiervosETL(SimpleETL):
    def __init__(self):
        super().__init__(name=SOURCE_NAME)

    def load(self, data: list[dict]) -> None:
        """Persist the timestamped snapshot (SimpleETL) plus a stable latest file.

        The dashboard news tab reads ``microsiervos_latest.json``, which the
        base SimpleETL.load() does not produce.
        """
        super().load(data)
        latest = self.output_dir / f"{self.name}_latest.json"
        write_json_whole(latest, data)  # whole, never onto the previous file (T-391)
        logger.info(f"Latest data saved to {latest}")

    def parse_date(self, date_str: str) -> str:
        """The date in ISO 8601 and in UTC, or the text of the feed when it names no way known here.

        A date that names UTC (``GMT``, ``UT``, ``UTC``, ``Z``) is read once, with its zone, as the offset the name stands for. Until T-390 (2) ``GMT``
        went through ``%Z`` and got its zone back by hand, and ``UT`` and ``Z`` stayed as the feed wrote them. A date that ends in a zone name of the table keeps its offset on every machine since T-482; one that ends in any other zone name stays as the feed wrote it, and one line names the zone.
        """
        try:
            # Common RSS formats
            dt = datetime.strptime(zone_name_as_offset(date_str, logger=logger), "%a, %d %b %Y %H:%M:%S %z")
            return dt.astimezone(UTC).isoformat()
        except ValueError:
            return date_str

    def extract(self) -> list[dict]:
        """Fetch and parse RSS feed using requests session with proxy support."""
        logger.info(f"Fetching RSS feed from {RSS_URL}")

        try:
            # Story 7.2: Use proxied session
            response = self.http_session.get(RSS_URL, timeout=30)
            response.raise_for_status()
            content = response.content
        except Exception as e:  # broad by design: proxied session fetch via BaseETL infra (transport/proxy failures)
            # Re-raised for BaseETL.run() to retry and to fail the run in this cycle: returned as an empty list,
            # a failed request counted as an empty run (T-214) and only the third cycle in a row failed
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Failed to fetch feed: {type(e).__name__}")
            raise

        feed = feedparser.parse(content)

        if feed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Error parsing feed: {error_text(feed.bozo_exception)}")

        entries = []
        for entry in feed.entries:
            try:
                published = self.parse_date(entry.get("published", ""))

                item = {
                    "source": SOURCE_NAME,
                    "id": entry.get("id", entry.get("link")),
                    "title": html_to_text(entry.get("title")),
                    "url": entry.get("link"),
                    "published_at": published,
                    # The summary is the article with its images and styles: plain text, cut like the RSS feeds (T-190)
                    "description": plain_excerpt(entry.get("summary"), 500),
                    "author": entry.get("author", "Microsiervos"),
                    "tags": [tag.term for tag in entry.get("tags", [])] if "tags" in entry else [],
                }
                entries.append(item)
            except (AttributeError, KeyError, TypeError) as e:
                # The type of the error alone: its message may quote an address (T-397).
                logger.error(f"Error processing entry {entry.get('title', 'Unknown')}: {type(e).__name__}")

        return entries

    def transform(self, data: list[dict]) -> list[dict]:
        """No transformation needed as we formatted in extract."""
        return data


if __name__ == "__main__":
    etl = MicrosiervosETL()
    etl.run()
