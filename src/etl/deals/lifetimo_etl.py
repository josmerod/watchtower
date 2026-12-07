import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import requests
from bs4 import BeautifulSoup

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.base import BaseETL
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.ecommerce import LifetimeDeal
from src.utils.file_system import ensure_directories, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("LifetimoETL")


class LifetimoETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """ETL to scrape Lifetimo Deals and format them for the Shopping + Scavenging tab (its Lifetimo subtab)."""

    def __init__(self):
        super().__init__(name="lifetimo_deals", description="Scrapes Lifetimo Lifetime Deals for productivity, AI, and automation", enable_checkpointing=True, max_retries=3, retry_delay=5)
        self.base_url = "https://lifetimo.com/dealbox/?_deal_categories=productivity%2Cai%2Cbundles%2Cself-hosted%2Cbackup%2Clearning%2Cautomation%2Cscheduling"
        self.headers = {
            "User-Agent": SCRAPER_DEFAULT_USER_AGENT,
        }

    def extract(self) -> list[dict[str, Any]]:
        """Extract deals from the Lifetimo dealbox."""
        self.logger.info(f"Scraping Lifetimo deals from {self.base_url}")
        try:
            response = requests.get(self.base_url, headers=self.headers, timeout=20)
            response.raise_for_status()
            soup = BeautifulSoup(response.content, "html.parser")
        except Exception as e:
            # The class and the status, never the message: a request error repeats the address that was asked for (T-410)
            self.logger.error(f"Failed to fetch Lifetimo page: {error_text(e)}")
            # Raised again, never answered with an empty list: the base class asks again and ends the run with it, and the
            # file of the run before stays. An empty list counts as an empty run, and the source would go stale unseen.
            raise

        articles = soup.find_all("article", class_="elementor-post")
        self.logger.info(f"Found {len(articles)} deal articles.")

        extracted_data = []
        skipped_without_title = 0
        for art in articles:
            try:
                title_tag = art.find("h3", class_="elementor-post__title")
                if not title_tag:
                    skipped_without_title += 1
                    continue
                a_tag = title_tag.find("a")
                title = a_tag.text.strip() if a_tag else title_tag.text.strip()
                url = cast("str", a_tag["href"]) if a_tag and "href" in a_tag.attrs else ""  # href is single-valued

                excerpt_tag = art.find("div", class_="elementor-post__excerpt")
                description = excerpt_tag.text.strip() if excerpt_tag else ""

                date_tag = art.find("span", class_="elementor-post-date")
                date_str = date_tag.text.strip() if date_tag else ""

                # Categories from classes (e.g. platform-ai, platform-productivity)
                # class is bs4's only multi-valued attribute: at runtime it yields list[str]
                classes = cast("list[str]", art.get("class", []))  # type: ignore[arg-type]  # stubs type the default as str|AttributeValueList|None
                categories = [c.replace("platform-", "") for c in classes if c.startswith("platform-")]

                # Deduce deal_id from URL or Title
                deal_id = hashlib.md5(url.encode()).hexdigest() if url else hashlib.md5(title.encode()).hexdigest()

                extracted_data.append({"deal_id": deal_id, "title": title, "url": url, "description": description, "date_str": date_str, "categories": categories})
            except Exception as e:
                self.logger.warning(f"Error parsing deal article: {error_text(e)}")

        if skipped_without_title:
            # One line per run, with the two counts and never an address: each article used to be skipped in silence (T-440)
            self.logger.warning(f"Skipped {skipped_without_title} of {len(articles)} articles: no title element")
        if articles and skipped_without_title == len(articles):
            # Articles were found and not one has its title: the markup of the page changed. A run that ends at zero every cycle
            # looks like a quiet day, so it fails here instead, and the file of the run before stays. A page with no article at all
            # is an empty run, which the streak rule of the base class counts (T-214).
            raise ETLError(f"All {len(articles)} articles of the page were skipped, none with a title element: the page's markup changed", etl_name=self.name, phase="extract")

        return extracted_data

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Transform raw extracted data into LifetimeDeal format."""
        transformed = []
        dates_unread = 0
        for item in data:
            try:
                # Attempt to parse date (DD/MM/YYYY)
                published_at = None
                if item.get("date_str"):
                    try:
                        # Common format on Lifetimo seems to be DD/MM/YYYY
                        day, month, year = item["date_str"].split("/")
                        published_at = datetime(int(year), int(month), int(day), tzinfo=UTC)
                    except (ValueError, TypeError, AttributeError):
                        # What the reading raises: a date that is not DD/MM/YYYY, one that is bytes, one of another type. The deal goes in
                        # without its date, as before, and is counted below (the handler was bare, and the date was dropped in silence).
                        pass

                deal = LifetimeDeal(
                    deal_id=item["deal_id"],
                    title=item["title"],
                    url=item["url"],
                    description=item["description"],
                    categories=item["categories"],
                    published_at=published_at,
                    last_checked_at=datetime.now(UTC),
                    source="lifetimo",
                )
                deal_dict = deal.model_dump()
                # ``last_checked_at`` is typed ``Stamp``: the dump already holds its text, with its zone (T-409).
                # ``published_at`` is the source's date, a datetime in the dump.
                if deal_dict.get("published_at"):
                    deal_dict["published_at"] = deal_dict["published_at"].isoformat()

                transformed.append(deal_dict)
                dates_unread += published_at is None and bool(item.get("date_str"))  # the deal is in, without the date the page states
            except Exception as e:
                self.logger.warning(f"Transformation error for deal {item.get('title')}: {error_text(e)}")

        if dates_unread:
            # One line per run, with the two counts and never an address, as the articles without a title are counted in extract (T-440)
            self.logger.warning(f"Left {dates_unread} of {len(data)} deals without a date: theirs could not be read")

        return transformed

    def load(self, data: list[dict[str, Any]]) -> None:
        """Save results to data/deals/lifetimo_deals.json."""
        if not data:
            self.logger.warning("No data to load.")
            return

        output_path = Path(self.data_dir).parent.parent / "data" / "deals" / "lifetimo_deals.json"
        ensure_directories([str(output_path.parent)])

        write_json_whole(output_path, data)

        self.logger.info(f"Loaded {len(data)} deals to {output_path}")


if __name__ == "__main__":
    LifetimoETL().run()
