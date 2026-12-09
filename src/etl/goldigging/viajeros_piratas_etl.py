"""Viajeros Piratas Travel Deals Scraper ETL

This ETL scrapes travel deals from Viajeros Piratas website using Playwright.
It handles pagination and extracts deal information including price, destination, and type.
"""

import asyncio
import concurrent.futures
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from playwright.async_api import Browser, Page, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.base import BaseETL
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.ecommerce import TravelDeal, TravelDealRawData
from src.utils.datetime_utils import utc_now, utc_stamp
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.goldigging.viajeros_piratas_etl")

# Where the HTML of a page that could not be read is kept, as evidence (T-449): its path from the root of the project, as the base
# class lays the folders of an ETL out (data/<name>/output/)
KEPT_PAGE = Path("data") / "viajeros_piratas" / "output" / "debug_viajeros_piratas.html"


class ViajerosPrivatasETL(BaseETL[TravelDealRawData, TravelDeal]):
    """ETL class for scraping travel deals from Viajeros Piratas using Playwright."""

    def __init__(self, max_pages: int = 10):
        """Initialize the Viajeros Piratas scraper.

        Args:
            max_pages: Maximum number of pages to scrape (default: 10)
        """
        super().__init__(
            name="viajeros_piratas",
            description="Scrapes travel deals from Viajeros Piratas website",
            # No checkpoint: a run reads every page, from the first one. The checkpoint of the page made a run after a failed one start
            # where that one died, with nothing read, and the load then overwrote the file with the tail alone. The source is ten
            # pages and under a minute, so a run that failed costs the next one its whole reading.
            enable_checkpointing=False,
            max_retries=3,
            retry_delay=5,
        )

        self.max_pages = max_pages
        self.base_url = "https://www.viajerospiratas.es/"

        # Browser settings
        self.browser_timeout = 60000  # 60 seconds
        self.page_timeout = 30000  # 30 seconds
        self.wait_timeout = 10000  # 10 seconds

        self.logger.info(f"Initialized Viajeros Piratas scraper for {self.max_pages} pages max")

    def _build_url(self, page_num: int = 1) -> str:
        """Build the URL for a specific page."""
        if page_num == 1:
            return self.base_url
        return f"{self.base_url}?page={page_num}"

    async def _setup_browser(self) -> tuple[Browser, Page]:
        """Set up Playwright browser and page."""
        playwright = await async_playwright().start()
        browser = await playwright.chromium.launch(
            headless=True,  # Must run headless in Docker (no X server)
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-web-security",
                "--disable-features=VizDisplayCompositor",
            ],
        )

        context = await browser.new_context(
            user_agent=SCRAPER_DEFAULT_USER_AGENT,
            viewport={"width": 1920, "height": 1080},
            locale="es-ES",
        )

        page = await context.new_page()
        page.set_default_timeout(self.page_timeout)

        return browser, page

    async def _keep_the_page(self, page: Page, page_num: int) -> None:
        """Keep the HTML of a page that could not be read, as evidence (T-449).

        The file is the one the first page used to be written to on every run, with a line at INFO, and nothing read it. It is written
        now only for a page whose deals are lost, and the next page that fails overwrites it. One line at WARNING names the page and
        the file by its path from the root of the project, never an address. When the HTML cannot be read or written, one line says
        so instead: the evidence never decides how the run ends.
        """
        try:
            (self.output_dir / KEPT_PAGE.name).write_text(await page.content(), encoding="utf-8")
        except Exception as e:  # broad by design: no run is worth the evidence, and the error of the browser names the address that was asked for (T-410)
            self.logger.warning(f"The HTML of page {page_num} could not be kept as evidence: {error_text(e)}")
            return
        self.logger.warning(f"Page {page_num} could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}")

    def _parse_relative_time(self, time_str: str) -> datetime:
        """Parse relative time strings like 'hace 21 horas' into a datetime.

        Every answer is a date of ours, aware and in UTC (T-409): the page says how long ago a deal appeared or names a day, and never a
        moment with its zone, so the date is counted from the clock of UTC and a day is its first instant in UTC.
        """
        now = datetime.now(UTC)
        if not time_str:
            return now

        time_str = time_str.lower().strip()

        # Handle specific patterns
        if "hace" in time_str:
            if "minuto" in time_str:
                minutes = re.search(r"(\d+)", time_str)
                if minutes:
                    from datetime import timedelta

                    return now - timedelta(minutes=int(minutes.group(1)))
            elif "hora" in time_str:
                hours = re.search(r"(\d+)", time_str)
                if hours:
                    from datetime import timedelta

                    return now - timedelta(hours=int(hours.group(1)))
            elif "día" in time_str:
                days = re.search(r"(\d+)", time_str)
                if days:
                    from datetime import timedelta

                    return now - timedelta(days=int(days.group(1)))

        # Handle absolute dates like "1/7/2025"
        date_match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", time_str)
        if date_match:
            day, month, year = date_match.groups()
            try:
                return datetime(int(year), int(month), int(day), tzinfo=UTC)
            except ValueError:
                pass

        return now

    def _extract_price(self, price_text: str) -> dict[str, Any]:
        """Extract price information from text."""
        if not price_text:
            return {"raw_price": "", "amount": 0.0, "currency": "EUR"}

        # Extract price with regex
        price_match = re.search(r"(\d+)€", price_text)
        if price_match:
            amount = float(price_match.group(1))
            return {"raw_price": price_text, "amount": amount, "currency": "EUR"}

        return {"raw_price": price_text, "amount": 0.0, "currency": "EUR"}

    def _categorize_deal(self, title: str, description: str) -> str:
        """Categorize the deal based on title and description."""
        text = f"{title} {description}".lower()

        if any(word in text for word in ["hotel", "spa", "resort"]):
            return "hotel"
        elif any(word in text for word in ["vuelo", "vuelos", "flight"]):
            return "flight"
        elif any(word in text for word in ["vacaciones", "viaje", "escapada", "ruta", "tour", "circuito"]):
            return "vacation"
        elif any(word in text for word in ["entrada", "parque", "attraction"]):
            return "attraction"
        else:
            return "other"

    async def _extract_deal_data(self, page: Page, page_num: int) -> list[TravelDealRawData]:
        """Extract deal data from a page."""
        deals: list[TravelDealRawData] = []

        try:
            # Wait for the page to load
            await page.wait_for_load_state("networkidle", timeout=self.wait_timeout)

            # The selectors the page is read with, in order: the first that finds deal cards wins
            deal_selectors = [
                "a[href*='/vacaciones/']",
                "a[href*='/hoteles/']",
                "a[href*='/vuelos/']",
                "a[href*='/cruceros/']",
                "a[href*='/viajes/']",
                "article",
                ".deal",
            ]

            # Wait for the deals to be present, with the selectors the page is then read with (T-417). Until 2026-12-06 the wait asked for
            # "article, .deal, .offer, .post": the page no longer had them, so the wait ran out on every page, ten seconds each.
            the_wait_ran_out = False
            try:
                await page.wait_for_selector(", ".join(deal_selectors), timeout=self.wait_timeout)
            except Exception as e:  # broad by design: Playwright navigation on external site
                # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                self.logger.warning(f"Timeout waiting for selectors: {error_text(e)}")
                the_wait_ran_out = True
                # Continue to try parsing anyway, as content might be there just not matching selectors exactly

            deal_elements = []
            for selector in deal_selectors:
                elements = await page.query_selector_all(selector)
                if elements:
                    # Filter out small elements or duplicates if needed
                    valid_elements = []
                    for el in elements:
                        # Ensure it's a deal card (has significant text)
                        text = await el.inner_text()
                        if len(text) > 20:
                            valid_elements.append(el)

                    if valid_elements:
                        deal_elements = valid_elements
                        self.logger.debug(f"Found {len(valid_elements)} elements with selector: {selector}")
                        break

            if not deal_elements:
                self.logger.warning(f"No deal elements found on page {page_num}")
                if the_wait_ran_out:
                    # The page showed none of its deals in time, and it has none to read: the deals of the page are lost, and its HTML
                    # is the evidence of what the site answered. A page that showed its listing with no deal in it is simply empty
                    # (T-449).
                    await self._keep_the_page(page, page_num)
                return deals

            for idx, element in enumerate(deal_elements, 1):
                try:
                    # Extract deal data
                    deal_data = await self._extract_single_deal(element, page_num, idx)
                    if deal_data:
                        deals.append(deal_data)

                except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                    # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                    self.logger.warning(f"Error extracting deal {idx} on page {page_num}: {error_text(e)}")
                    continue
            # The count of the page is said once, by the loop over the pages (T-417): there it stands next to its warning for a page that gave none

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
            self.logger.error(f"Error extracting deals from page {page_num}: {error_text(e)}")

        return deals

    async def _extract_single_deal(self, element, page_num: int, position: int) -> TravelDealRawData | None:
        """Extract data from a single deal element."""
        try:
            # Get all text content from the element
            text_content = await element.inner_text()

            if not text_content or len(text_content.strip()) < 20:
                return None

            # Extract title
            # Try to find the title element specifically
            title = ""

            # Strategy 1: Look for specific classes (if known/stable)
            # Strategy 2: Look for the largest text or specific structure

            # Try to find title by excluding price and time
            lines = text_content.split("\n")
            clean_lines = [l.strip() for l in lines if l.strip()]

            # Usually title is the first or second meaningful line
            # Skip "Vacaciones", "Hoteles" etc if they appear first
            categories = ["Vacaciones", "Hoteles", "Vuelos", "Cruceros", "Viajes"]

            for line in clean_lines:
                if line in categories:
                    continue
                if "Desde" in line or "€" in line:
                    continue
                if "hace" in line:
                    continue
                title = line
                break

            if not title and clean_lines:
                title = clean_lines[0]

            # Extract price information
            price_text = ""
            price_selectors = [".price", "[class*='price']", "[class*='cost']"]
            for selector in price_selectors:
                price_element = await element.query_selector(selector)
                if price_element:
                    price_text = (await price_element.inner_text()).strip()
                    break

            if not price_text:
                # Search for price patterns in text
                # Look for "Desde X€" or just "X€"
                price_match = re.search(r"(?:Desde\s+)?(\d+(?:[.,]\d+)?\s*€)", text_content, re.IGNORECASE)
                if price_match:
                    price_text = price_match.group(1)

            # Extract time information
            time_text = ""
            # Search for time patterns in text
            time_match = re.search(
                r"hace\s+\d+\s+\w+|\d{1,2}/\d{1,2}/\d{4}",
                text_content,
                re.IGNORECASE,
            )
            if time_match:
                time_text = time_match.group(0)

            # Extract link
            link = ""
            # If the element itself is an 'a' tag
            tag_name = await element.evaluate("el => el.tagName")
            if tag_name == "A":
                href = await element.get_attribute("href")
                if href:
                    link = urljoin(self.base_url, href)
            else:
                link_element = await element.query_selector("a")
                if link_element:
                    href = await link_element.get_attribute("href")
                    if href:
                        link = urljoin(self.base_url, href)

            # Generate unique ID
            deal_id = f"vp_{page_num}_{position}"

            # Store raw HTML for transformation
            raw_html = await element.inner_html()

            return TravelDealRawData(
                deal_id=deal_id,
                raw_content=raw_html,
                text_content=text_content,
                title=title,
                price_text=price_text,
                time_text=time_text,
                link=link,
                page_number=page_num,
                position=position,
                fetched_at=utc_now(),
            )

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
            self.logger.warning(f"Error extracting single deal: {error_text(e)}")
            return None

    async def _extract_async(self) -> list[TravelDealRawData]:
        """Async extraction method to handle Playwright operations."""
        all_deals = []

        async with async_playwright() as playwright:
            browser = None

            try:
                browser = await playwright.chromium.launch(
                    headless=True,  # Must run headless in Docker (no X server)
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                        "--disable-web-security",
                    ],
                )

                context = await browser.new_context(
                    user_agent=SCRAPER_DEFAULT_USER_AGENT,
                    viewport={"width": 1920, "height": 1080},
                    locale="es-ES",
                )

                page = await context.new_page()
                page.set_default_timeout(self.page_timeout)

                # Every page, from the first one, whatever a checkpoint of a run before says (see the constructor).
                # What is said of each page goes out at DEBUG (T-477): ten pages made thirty lines at INFO in a run. What is said once
                # a run stays at INFO, and so does the address of each page (T-446).
                for page_num in range(1, self.max_pages + 1):
                    self.logger.debug(f"Scraping page {page_num}/{self.max_pages}")

                    url = self._build_url(page_num)
                    self.logger.info(f"Generated URL: {url}")

                    page_deals: list[TravelDealRawData] = []
                    try:
                        # Navigate to page
                        await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=self.browser_timeout,
                        )

                        # Wait for content to load
                        await page.wait_for_timeout(3000)

                        # Extract deals from this page
                        page_deals = await self._extract_deal_data(page, page_num)

                        if not page_deals:
                            self.logger.warning(f"No deals found on page {page_num}")
                            # Continue to next page instead of breaking
                            continue

                        all_deals.extend(page_deals)
                        self.logger.debug(f"Extracted {len(page_deals)} deals from page {page_num}")

                        # Brief pause between pages
                        await page.wait_for_timeout(2000)

                    except PlaywrightTimeoutError:
                        self.logger.error(f"Timeout on page {page_num}")
                        await self._keep_the_page(page, page_num)  # the page never loaded in time, and the reading ends here (T-449)
                        break
                    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                        # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                        self.logger.error(f"Error on page {page_num}: {error_text(e)}")
                        if not page_deals:
                            # The page gave no deal, so it was not read: its HTML is the evidence of what the site answered. A page that gave
                            # its deals was read, and keeps nothing (T-449).
                            await self._keep_the_page(page, page_num)
                        continue

            finally:
                if browser:
                    await browser.close()

        self.logger.info(f"Extracted {len(all_deals)} total deals from {self.max_pages} pages")
        return all_deals

    def _read_in_its_own_loop(self) -> list[TravelDealRawData]:
        """The reading on a loop of its own, in the thread that calls: for a thread where a loop already runs."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(self._extract_async())
        finally:
            loop.close()

    def extract(self) -> list[TravelDealRawData]:
        """Extract raw deal data from Viajeros Piratas using Playwright."""
        # The reading is a coroutine, and it needs a loop that nothing else uses. Which way it gets one is decided here, before
        # any of it runs: ``asyncio.get_running_loop()`` says whether a loop runs in this thread. The reading used to be wrapped
        # in a handler of ``RuntimeError``, for the thread where asyncio has no loop to give, and any such error raised inside
        # the reading, by the browser or by asyncio, was answered with a second run of the whole reading (T-441). An error
        # raised inside the reading comes out now, and one reading is made per call.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._extract_async())  # no loop runs in this thread
        with concurrent.futures.ThreadPoolExecutor() as executor:  # a loop runs in this thread: the reading gets its own, in another thread
            return executor.submit(self._read_in_its_own_loop).result()

    def transform(self, data: list[TravelDealRawData]) -> list[TravelDeal]:
        """Transform raw deal data into structured TravelDeal objects."""
        transformed_deals = []

        for raw_deal in data:
            # A record the parser refuses comes back as ``None`` and is not loaded: the parser says it, once, in its own line. What
            # comes out of the parser is not caught here (T-477): the parser catches the five classes its reading can raise, and an
            # error of any other class fails the run (the fail-loudly rule of AGENTS.md). The handler that stood here caught those
            # five classes first, so its line was never written.
            deal = self._parse_deal_data(raw_deal)
            if deal:
                transformed_deals.append(deal)

        self.logger.info(f"Transformed {len(transformed_deals)} deals")
        return transformed_deals

    def _parse_deal_data(self, raw_deal: TravelDealRawData) -> TravelDeal | None:
        """Parse raw deal data into structured format."""
        try:
            # Extract price information
            price_info = self._extract_price(raw_deal.price_text)

            # Parse time
            published_time = self._parse_relative_time(raw_deal.time_text)

            # Categorize deal
            category = self._categorize_deal(raw_deal.title, raw_deal.text_content)

            # Extract description (clean up text content)
            description = raw_deal.text_content.strip()
            lines = description.split("\n")
            # Remove empty lines and duplicate content
            clean_lines = [line.strip() for line in lines if line.strip() and len(line.strip()) > 3]
            description = "\n".join(clean_lines[:5])  # Take first 5 meaningful lines

            return TravelDeal(
                deal_id=raw_deal.deal_id,
                title=raw_deal.title,
                description=description,
                price=price_info["amount"],
                currency=price_info["currency"],
                raw_price=price_info["raw_price"],
                category=category,
                url=raw_deal.link,
                published_at=published_time,
                fetched_at=raw_deal.fetched_at,
                parsed_at=utc_now(),
                page_number=raw_deal.page_number,
                position=raw_deal.position,
                source="viajeros_piratas",
            )

        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as e:
            # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410)
            self.logger.error(f"Error parsing deal data for {raw_deal.deal_id}: {error_text(e)}")
            return None

    def load(self, data: list[TravelDeal]) -> None:
        """Load the transformed deals into JSON and CSV files.

        Raises:
            ETLError: The JSON file of this run cannot be written (T-506). Nothing is saved then, and the file of the run before
                stays as it is.
        """
        if not data:
            self.logger.warning("No deals to load")
            return

        # Prepare data for saving
        deals_data = []
        for deal in data:
            deal_dict = deal.model_dump()
            if "published_at" in deal_dict:
                # A date of ours, aware: it is written the one way, with its zone (T-409), not as the text ``str`` gives it
                deal_dict["published_at"] = utc_stamp(deal_dict["published_at"])
            deals_data.append(deal_dict)

        # Save as JSON
        json_file = self.output_dir / "viajeros_piratas_deals.json"
        try:
            write_json_whole(json_file, deals_data, default=str)
            self.logger.info(f"Saved {len(deals_data)} deals to {json_file}")
        except (TypeError, ValueError) as e:
            # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410)
            self.logger.error(f"Error saving JSON file: {error_text(e)}")
        except OSError as e:
            # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410).
            # A write that cannot be finished fails the run (T-506): the base class ends it, and the file of the run before stays as it is.
            self.logger.error(f"Error saving JSON file: {error_text(e)}")
            raise ETLError(f"The JSON file of this run could not be written ({error_text(e)}): nothing was saved and the previous file is kept", etl_name=self.name, phase="load") from e

        # Save as CSV
        csv_file = self.output_dir / "viajeros_piratas_deals.csv"
        try:
            import pandas as pd

            df = pd.DataFrame(deals_data)
            df.to_csv(csv_file, index=False, encoding="utf-8")
            self.logger.info(f"Saved {len(deals_data)} deals to {csv_file}")
        except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
            # What error_text keeps of the error: the message of a local error stays, and one that names an address gives its class alone (T-410)
            self.logger.error(f"Error saving CSV file: {error_text(e)}")


def main():
    """Main function to run the Viajeros Piratas scraper."""
    import argparse

    parser = argparse.ArgumentParser(description="Viajeros Piratas Travel Deals Scraper")
    parser.add_argument("--max-pages", type=int, default=10, help="Maximum pages to scrape")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")

    args = parser.parse_args()

    if args.debug:
        import logging

        logging.getLogger().setLevel(logging.DEBUG)

    scraper = ViajerosPrivatasETL(max_pages=args.max_pages)

    try:
        metrics = scraper.run()
        logger.info(f"Scraper completed successfully: {metrics}")
    except Exception as e:  # broad by design: wrapper around scraper.run() pipeline
        # The class of the error and what error_text keeps of its message: an error that reaches this handler may name an address. The error is raised again (T-410)
        logger.error(f"Scraper failed: {error_text(e)}")
        raise


if __name__ == "__main__":
    main()
