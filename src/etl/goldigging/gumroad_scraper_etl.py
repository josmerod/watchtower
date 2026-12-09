"""Gumroad Free Products Scraper ETL

This ETL scrapes free products from Gumroad's discover page using Playwright.
It handles pagination using the 'from' parameter and supports both regular runs (500 items) and first run (10000 items).
"""

import asyncio
import concurrent.futures
import json
from pathlib import Path

from playwright.async_api import Browser, Page, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import ValidationError

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.base import BaseETL
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.ecommerce import GumroadProduct, GumroadRawData
from src.utils.datetime_utils import utc_now
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.goldigging.gumroad_scraper_etl")

# How many times one reading asks for the same offset of the search before it ends with an error (T-414). The base class starts up
# to three readings more over a run: each of them counts its asks from zero.
MAX_ATTEMPTS_PER_OFFSET = 3

# Where the HTML of a page that could not be read is kept, as evidence (T-449): its path from the root of the project, as the base
# class lays the folders of an ETL out (data/<name>/output/)
KEPT_PAGE = Path("data") / "gumroad_scraper" / "output" / "debug_page_content.html"


def what_was_refused(error: Exception) -> str:
    """What the model refused of a record of the file of the run before: its fields and the kind of refusal, never their values
    (``name: missing, url: url_parsing``). Any other error is said as ``error_text`` says it (T-493)."""
    if isinstance(error, ValidationError):
        return ", ".join(".".join(str(part) for part in refused["loc"]) + ": " + refused["type"] for refused in error.errors())
    return error_text(error)


class GumroadScraperETL(BaseETL[GumroadRawData, GumroadProduct]):
    """ETL class for scraping free products from Gumroad using Playwright.
    Uses 'from' parameter for pagination instead of page numbers.
    """

    def __init__(self, first_run: bool = False, max_items: int | None = None):
        """Initialize the Gumroad scraper.

        Args:
            first_run: If True, scrapes up to 10000 items. If False, scrapes up to 500 items.
            max_items: How many products the run loads at most. ``None``, which is what the command line gives when ``--max-items`` is
                absent, is no limit of its own: the run then takes the default of its kind, 10000 products on a first run and 500
                otherwise. What the run reads, ``max_items`` of the ETL, is always an ``int``.
        """
        super().__init__(
            name="gumroad_scraper",
            description="Scrapes free products from Gumroad discover page",
            enable_checkpointing=True,
            max_retries=3,
            retry_delay=5,
        )

        self.first_run = first_run
        self.max_items = max_items or (10000 if first_run else 500)
        self.base_url = "https://gumroad.com/products/search"
        self.base_params = {"max_price": "1", "sort": "hot_and_new"}

        # Browser settings
        self.browser_timeout = 60000  # 60 seconds
        self.page_timeout = 30000  # 30 seconds
        self.wait_timeout = 10000  # 10 seconds

        # Pagination settings
        self.items_per_page = 48  # Typical items per page on Gumroad

        self.logger.info(f"Initialized Gumroad scraper for {'first run' if first_run else 'regular run'} with {self.max_items} items max")

    def _build_url(self, from_offset: int = 0) -> str:
        """Build the URL for a specific starting position."""
        params = self.base_params.copy()
        if from_offset > 0:
            params["from"] = str(from_offset)

        param_str = "&".join([f"{k}={v}" for k, v in params.items()])
        # Match the exact format from Gumroad search results
        return f"{self.base_url}?&{param_str}"

    async def _setup_browser(self) -> tuple[Browser, Page]:
        """Set up Playwright browser and page."""
        playwright = await async_playwright().start()
        browser = await playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-extensions",
                "--disable-plugins",
                "--disable-images",  # Speed up loading
            ],
        )

        context = await browser.new_context(
            user_agent=SCRAPER_DEFAULT_USER_AGENT,
            viewport={"width": 1920, "height": 1080},
            locale="en-US",
        )

        page = await context.new_page()
        page.set_default_timeout(self.page_timeout)

        return browser, page

    async def _keep_the_page(self, page: Page, offset: int) -> None:
        """Keep the HTML of a page that could not be read, as evidence (T-449).

        The file is the one the first page used to be written to on every run, with a line at INFO, and nothing read it. It is written
        now only for a page at which the reading ends because the page could not be read, and the next one overwrites it. One line at
        WARNING names the offset and the file by its path from the root of the project, never an address. When the HTML cannot be read
        or written, one line says so instead: the evidence never decides how the run ends.
        """
        try:
            (self.output_dir / KEPT_PAGE.name).write_text(await page.content(), encoding="utf-8")
        except Exception as e:  # broad by design: no run is worth the evidence, and the error of the browser names the address that was asked for (T-410)
            self.logger.warning(f"The HTML of offset {offset} could not be kept as evidence: {error_text(e)}")
            return
        self.logger.warning(f"Offset {offset} could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}")

    async def _extract_product_data(self, page: Page, from_offset: int) -> list[GumroadRawData]:
        """Extract product data from a JSON API response."""
        products = []

        try:
            # Wait for the page to load
            await page.wait_for_load_state("networkidle", timeout=self.wait_timeout)

            # Get the page content - it should be JSON
            content = await page.content()

            # Extract JSON from the HTML
            if "<pre>" in content:
                # Extract JSON from the <pre> tag
                json_start = content.find("<pre>") + 5
                json_end = content.find("</pre>")
                json_str = content[json_start:json_end]
            else:
                # Try to find JSON in the content
                json_str = content

            try:
                # Parse the JSON response
                data = json.loads(json_str)

                if "products" in data and isinstance(data["products"], list):
                    products_list = data["products"]
                    self.logger.debug(f"Found {len(products_list)} products at offset {from_offset} from JSON response")

                    for idx, product in enumerate(products_list, 1):
                        try:
                            # Extract product ID
                            product_id = product.get("permalink", f"unknown_{from_offset}_{idx}")

                            # Store the raw JSON product data
                            raw_content = json.dumps(product, indent=2)

                            products.append(
                                GumroadRawData(
                                    product_id=product_id,
                                    raw_content=raw_content,
                                    fetched_at=utc_now(),
                                    page_number=from_offset // self.items_per_page + 1,
                                    position=idx,
                                )
                            )

                        except (KeyError, TypeError, ValueError, AttributeError) as e:
                            self.logger.warning(f"Error extracting product {idx} at offset {from_offset}: {error_text(e)}")
                            continue
                else:
                    self.logger.warning(f"No products found in JSON response at offset {from_offset}")

            except json.JSONDecodeError as e:
                self.logger.error(f"Failed to parse JSON response at offset {from_offset}: {error_text(e)}")
                # The page is not the JSON of the search: no product is read from it, and no end of the search either, which the
                # caller reads next (T-480). The offset counts there as one that could not be read, and its HTML is kept as evidence
                # when the reading gives it up, not before (T-449): an offset that answers on its next ask keeps nothing.
                return products

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            self.logger.error(f"Error extracting products at offset {from_offset}: {error_text(e)}")

        return products

    async def _has_more_results(self, page: Page, products_count: int, current_offset: int = 0) -> bool:
        """Say whether the search has more results after the page in front of the reader.

        The page has to be the JSON of the search and to name its ``total``: the answer is whether fewer products were read than that.

        Raises:
            json.JSONDecodeError: The page is not JSON, so it is not the JSON of the search.
            ValueError: The JSON of the page names no total: it is not the JSON of the search either, and says nothing of its end.
            Exception: Whatever the read of the page raises, a time-out of the browser included.
        Nothing of the three is caught here (T-480). Each used to answer that the search was over, and the run ended well with what
        it had read while the offsets behind were never read. The caller counts the offset as one that could not be read, asks for
        it again as for any page that fails, and ends the run when it never answers.
        """
        content = await page.content()

        # Extract JSON from the HTML
        if "<pre>" in content:
            json_start = content.find("<pre>") + 5
            json_end = content.find("</pre>")
            json_str = content[json_start:json_end]
        else:
            json_str = content

        data = json.loads(json_str)

        # The total of the search. An answer that names none is not the JSON of the search: it is not the end either
        total_products = data.get("total")
        if total_products is None:
            raise ValueError("the JSON of the page names no total: it is not the JSON of the search")

        # Calculate how many products we've processed so far
        processed_so_far = current_offset + products_count

        # If we've processed fewer products than the total available, there are more results
        if processed_so_far < total_products:
            self.logger.debug(f"More results available: {processed_so_far}/{total_products} processed")
            return True

        # If we've processed all available products, no more results
        self.logger.info(f"All results processed: {processed_so_far}/{total_products}")
        return False

    def _load_existing_data(self) -> list[GumroadProduct]:
        """Read the file of the run before, whole, or end the run with its error before anything is written (T-493).

        The file is missing only before the first run that loads: the answer is then an empty list. A file that is there and cannot
        be read whole (cut where a run died, not JSON, not a list of products) raises ``ETLError``, and so does a record the model
        refuses. Until 2026-12-08 the first answered an empty list and the second left its record out, with a line of error or one
        of warning, and ``load()`` went on to write the JSON and the CSV with what the run read alone: the products of the file were
        lost, all at once or one by one, and the run ended well. The base class asks ``load()`` again three times over a run; the
        file fails the same way each time, and the run ends with ``ETLError`` and leaves the file as it is. The reading of the file
        is ``read_previous``, shared with every ETL that keeps what only its file holds (T-496).

        Raises:
            ETLError: The file of the run before could not be read whole, or one of its records is not a product the model takes.
        """
        json_file = self.output_dir / "gumroad_free_products.json"

        data = read_previous(json_file, what="list of products", shape=list, logger=self.logger, etl_name=self.name, phase="load")
        if data is None:  # the file is missing, as before the first run that loads
            return []

        # Convert to GumroadProduct objects. A stamp of the file comes in as it was written, with Z, with an offset or
        # without its zone: the model reads it as the instant it names, in UTC (``Stamp``)
        products = []
        for position, item in enumerate(data, 1):
            try:
                products.append(GumroadProduct(**item))
            except (ValueError, TypeError, KeyError, AttributeError) as e:
                reason = f"Record {position} of the file of the run before is not a product the model takes ({what_was_refused(e)}): the run ends here and leaves the file as it is"
                self.logger.error(reason)
                raise ETLError(reason, etl_name=self.name, phase="load") from e

        self.logger.info(f"Loaded {len(products)} existing products from {json_file}")
        return products

    def _merge_with_existing(
        self,
        new_products: list[GumroadProduct],
        existing_products: list[GumroadProduct],
    ) -> list[GumroadProduct]:
        """Merge new products with existing ones, avoiding duplicates."""
        if not existing_products:
            return new_products

        # Create a set of existing product IDs for fast lookup
        existing_ids = {product.product_id for product in existing_products}

        # Filter out duplicates from new products
        unique_new_products = []
        for product in new_products:
            if product.product_id not in existing_ids:
                unique_new_products.append(product)

        # Add new products at the beginning (most recent first)
        merged_products = unique_new_products + existing_products

        self.logger.info(f"Merged {len(unique_new_products)} new products with {len(existing_products)} existing products")
        return merged_products

    async def _extract_async(self) -> list[GumroadRawData]:
        """Async extraction method to handle Playwright operations."""
        all_products: list[GumroadRawData] = []

        async with async_playwright() as playwright:
            browser = None

            try:
                browser = await playwright.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                        "--disable-extensions",
                        "--disable-plugins",
                    ],
                )

                context = await browser.new_context(
                    user_agent=SCRAPER_DEFAULT_USER_AGENT,
                    viewport={"width": 1920, "height": 1080},
                    locale="en-US",
                )

                page = await context.new_page()
                page.set_default_timeout(self.page_timeout)

                # Load checkpoint if available
                from_offset = 0
                if self.current_checkpoint:
                    from_offset = self.current_checkpoint.metadata.get("from_offset", 0)
                    self.logger.info(f"Resuming from offset {from_offset}")

                items_loaded = 0

                # How many times this reading asked for each offset, and how the last ask of the one in front ended. Three turns of
                # the loop below end without moving ``items_loaded`` (a page with no product while more results are said to
                # exist, any error that is not a time-out, and a page whose end of the search could not be read, T-480), and the
                # next turn asks for the same offset again: that used to go on without a pause and without end (T-414).
                attempts: dict[int, int] = {}
                last_attempt = ""
                offsets_read = 0
                # How many asks of an offset ended without the end of the search being read (T-480), by offset: the ask that
                # reads it after them says how many there were.
                unread_ends: dict[int, int] = {}

                # What is said once per offset goes out at DEBUG (T-449): a run asks 56 offsets, and each of its lines went to the log at
                # INFO. What is said once per run stays at INFO, and so does the address of each ask (T-446).
                while items_loaded < self.max_items:
                    current_offset = from_offset + items_loaded
                    attempted = attempts.get(current_offset, 0)
                    if attempted >= MAX_ATTEMPTS_PER_OFFSET:
                        # Said and raised here, outside the try below: from inside it, the handler of any other error would
                        # log this line again and ask for the offset once more. The error of the last ask is named as
                        # ``error_text`` keeps of it, never as its message: the call log of the browser names the address.
                        read = len(all_products)
                        reason = f"Offset {current_offset} asked {attempted} times in a row, the last time {last_attempt}: the run ends with {read} product{'' if read == 1 else 's'} read"
                        self.logger.error(reason)
                        await self._keep_the_page(page, current_offset)  # the page of the last ask, as the browser holds it: the offset could not be read (T-449)
                        raise ETLError(reason, etl_name=self.name, phase="extract")
                    attempts[current_offset] = attempted + 1
                    self.logger.debug(f"Scraping from offset {current_offset} (loaded {items_loaded}/{self.max_items})")

                    url = self._build_url(current_offset)
                    self.logger.info(f"Generated URL: {url}")

                    try:
                        # The pause before an offset is asked again (T-414): a first ask has none
                        if attempted:
                            await page.wait_for_timeout(1000)
                        # Navigate to page
                        await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=self.browser_timeout,
                        )

                        # Wait a bit for dynamic content
                        await page.wait_for_timeout(2000)

                        # Extract products from this page
                        page_products = await self._extract_product_data(page, current_offset)

                        # The end of the search is read before anything of the page is counted (T-480): a page is read when its
                        # products are and its end is. The end could not be read in three cases, and each of them ended the search
                        # there, as if nothing more existed: a page that is not the JSON of the search, a read that raises, and an
                        # answer that names no total. The offset counts now as one that could not be read, under the rule of the
                        # asks of this loop: nothing of the page goes into the count, the offset is asked for again, and the reading
                        # ends with an error when it never answers, before anything is loaded.
                        try:
                            more = await self._has_more_results(page, len(page_products), current_offset)
                        except Exception as e:  # broad by design: whatever the read of the end raises, a time-out of the browser included, is an offset that could not be read (T-480)
                            # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                            self.logger.error(f"Error at offset {current_offset}: {error_text(e)}")
                            last_attempt = f"it failed with {error_text(e)}"
                            unread_ends[current_offset] = unread_ends.get(current_offset, 0) + 1
                            continue

                        # The offset answers after one or more of its asks could not read the end of the search (T-480): one line
                        # says so, with the offset and never an address, as for a page read again
                        failed_asks = unread_ends.pop(current_offset, 0)
                        if failed_asks:
                            self.logger.warning(f"The end of the search could not be read at offset {current_offset} on {failed_asks} ask{'' if failed_asks == 1 else 's'} before this one: it is read now")

                        if not page_products:
                            self.logger.warning(f"No products found at offset {current_offset}")
                            # The search is over
                            if not more:
                                self.logger.debug(f"No more results available at offset {current_offset}")
                                break
                            last_attempt = "the page gave no product"
                            continue

                        all_products.extend(page_products)
                        items_loaded += len(page_products)
                        offsets_read += 1
                        self.logger.debug(f"Extracted {len(page_products)} products from offset {current_offset}")

                        # Update checkpoint
                        if self.enable_checkpointing:
                            if not self.current_checkpoint:
                                from src.etl.base import ETLCheckpoint

                                self.current_checkpoint = ETLCheckpoint(
                                    etl_name=self.name,
                                    checkpoint_id=f"{self.name}_{utc_now().isoformat()}",
                                    timestamp=utc_now(),
                                    metadata={},
                                )
                            # What the checkpoint says: the offset the reading started from, and its count of products (``processed_count``). How many
                            # it has loaded goes under no key of its own (T-441): a reading that finds the checkpoint starts again at the offset it
                            # names, with its count at zero, because what the reading before loaded went with it.
                            self.current_checkpoint.metadata["from_offset"] = from_offset
                            self.current_checkpoint.processed_count = len(all_products)
                            self._save_checkpoint(self.current_checkpoint)

                        # The end of the search, read before the page was counted
                        if not more:
                            self.logger.debug(f"Reached end of available results at offset {current_offset}")
                            break

                        # Brief pause between pages
                        await page.wait_for_timeout(1000)

                    except PlaywrightTimeoutError:
                        self.logger.error(f"Timeout at offset {current_offset}")
                        await self._keep_the_page(page, current_offset)  # the page never loaded in time and the reading ends here (T-449)
                        break
                    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                        # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                        self.logger.error(f"Error at offset {current_offset}: {error_text(e)}")
                        last_attempt = f"it failed with {error_text(e)}"
                        continue

            finally:
                if browser:
                    await browser.close()

        self.logger.info(f"Extracted {len(all_products)} total products from {offsets_read} offset{'' if offsets_read == 1 else 's'}, {self.max_items} items max")
        return all_products

    def _read_in_its_own_loop(self) -> list[GumroadRawData]:
        """The reading on a loop of its own, in the thread that calls: for a thread where a loop already runs."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(self._extract_async())
        finally:
            loop.close()

    def extract(self) -> list[GumroadRawData]:
        """Extract raw product data from Gumroad using Playwright."""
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

    def transform(self, data: list[GumroadRawData]) -> list[GumroadProduct]:
        """Transform raw product data into structured GumroadProduct objects."""
        transformed_products = []

        for raw_product in data:
            try:
                product = self._parse_product_html(raw_product)
                if product:
                    transformed_products.append(product)

            except Exception as e:  # broad by design: transform wraps BeautifulSoup HTML parsing of raw scraped page
                self.logger.error(f"Error transforming product {raw_product.product_id}: {error_text(e)}")
                continue

        self.logger.info(f"Transformed {len(transformed_products)} products")
        return transformed_products

    def _parse_product_html(self, raw_product: GumroadRawData) -> GumroadProduct | None:
        """Parse JSON content to extract product details."""
        try:
            # Parse the JSON data
            product_data = json.loads(raw_product.raw_content)

            # Extract product name
            name = product_data.get("name")
            if not name:
                self.logger.warning(f"Could not extract name for product {raw_product.product_id}")
                return None

            # Extract price information
            price_cents = product_data.get("price_cents", 0)
            currency_code = product_data.get("currency_code", "USD").upper()

            if price_cents == 0:
                price = "Free"
            else:
                price = f"${price_cents / 100:.2f} {currency_code}"

            # Extract seller information
            seller = None
            seller_data = product_data.get("seller", {})
            if seller_data:
                seller = seller_data.get("name")

            # Extract description
            description = product_data.get("description")

            # Extract thumbnail URL
            thumbnail_url = product_data.get("thumbnail_url")

            # Build product URL
            product_url = product_data.get("url", f"https://gumroad.com/l/{raw_product.product_id}")

            # Extract ratings
            ratings = product_data.get("ratings", {})
            rating = ratings.get("average")
            num_ratings = ratings.get("count")

            # Extract file type
            file_type = product_data.get("native_type")

            # Build additional info from the raw data
            additional_info = {
                "page_number": raw_product.page_number,
                "position": raw_product.position,
                "raw_json_length": len(raw_product.raw_content),
                "product_id_encoded": product_data.get("id"),
                "is_pay_what_you_want": product_data.get("is_pay_what_you_want", False),
                "quantity_remaining": product_data.get("quantity_remaining"),
                "is_sales_limited": product_data.get("is_sales_limited", False),
                "duration_in_months": product_data.get("duration_in_months"),
                "recurrence": product_data.get("recurrence"),
            }

            return GumroadProduct(
                product_id=raw_product.product_id,
                name=name,
                price=price,
                seller=seller,
                description=description,
                url=product_url,
                fetched_at=raw_product.fetched_at,
                parsed_at=utc_now(),
                tags=None,  # Not available in JSON response
                thumbnail_url=thumbnail_url,
                rating=rating,
                num_ratings=num_ratings,
                file_type=file_type,
                additional_info=additional_info,
            )

        except json.JSONDecodeError as e:
            self.logger.error(f"Error parsing JSON for product {raw_product.product_id}: {error_text(e)}")
            return None
        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            self.logger.error(f"Error parsing product data for {raw_product.product_id}: {error_text(e)}")
            return None

    def load(self, data: list[GumroadProduct]) -> None:
        """Load the transformed products into JSON and CSV files, merging with existing data.

        Raises:
            ETLError: The file of the run before could not be read whole, or one of its records is not a product the model takes
                (T-493), or the JSON file of this run cannot be written (T-506). Nothing is saved then, and the file of the run
                before stays as it is.
        """
        if not data:
            self.logger.warning("No products to load")
            return

        # For incremental runs, merge with existing data
        if not self.first_run:
            existing_products = self._load_existing_data()
            data = self._merge_with_existing(data, existing_products)

        # Prepare data for saving
        products_data = []
        for product in data:
            products_data.append(product.model_dump())

        # Save as JSON
        json_file = self.output_dir / "gumroad_free_products.json"
        try:
            write_json_whole(json_file, products_data, default=str)
            self.logger.info(f"Saved {len(products_data)} products to {json_file}")
        except (TypeError, ValueError) as e:
            self.logger.error(f"Error saving JSON file: {error_text(e)}")
        except OSError as e:
            # A write that cannot be finished fails the run (T-506), as a failed read of the file before does (T-493): the base
            # class ends the run, and the file of the run before stays as it is.
            self.logger.error(f"Error saving JSON file: {error_text(e)}")
            raise ETLError(f"The JSON file of this run could not be written ({error_text(e)}): nothing was saved and the previous file is kept", etl_name=self.name, phase="load") from e

        # Save as CSV
        csv_file = self.output_dir / "gumroad_free_products.csv"
        try:
            import pandas as pd

            df = pd.DataFrame(products_data)
            df.to_csv(csv_file, index=False, encoding="utf-8")
            self.logger.info(f"Saved {len(products_data)} products to {csv_file}")
        except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
            self.logger.error(f"Error saving CSV file: {error_text(e)}")


def main():
    """Main function to run the Gumroad scraper."""
    import argparse

    parser = argparse.ArgumentParser(description="Gumroad Free Products Scraper")
    parser.add_argument("--first-run", action="store_true", help="Run first-time scraping (10000 items)")
    parser.add_argument("--max-items", type=int, help="Override maximum items to scrape")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")

    args = parser.parse_args()

    if args.debug:
        import logging

        logging.getLogger().setLevel(logging.DEBUG)

    scraper = GumroadScraperETL(first_run=args.first_run, max_items=args.max_items)

    try:
        metrics = scraper.run()
        logger.info(f"Scraper completed successfully: {metrics}")
    except Exception as e:  # broad by design: wrapper around scraper.run() pipeline
        # The class of the error and what error_text keeps of its message: an error that reaches this handler may name an address. The error is raised again (T-410)
        logger.error(f"Scraper failed: {error_text(e)}")
        raise


if __name__ == "__main__":
    main()
