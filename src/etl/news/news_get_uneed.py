"""Uneed.best ETL Module

Scrapes the products launching today on Uneed.best (the list under "Best products launching today") using Playwright.
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

from playwright.sync_api import Browser, BrowserContext, ElementHandle, Page, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

# Initialize logger
logger = get_logger("src.etl.news.news_get_uneed")

# A launch card is the link that covers it: it points to /tool/<slug> and carries the product's name as its aria-label.
# The home page links /tool/<slug> from other places too (the tags inside the community posts of its sidebar, a second
# link some cards carry), and those are not launches (T-362). The second pattern only when the first finds nothing.
LAUNCH_LINK_SELECTORS = ('a[href^="/tool/"][aria-label]', 'a[href^="/tools/"][aria-label]')
ANY_TOOL_LINK_SELECTOR = 'a[href^="/tool/"], a[href^="/tools/"]'  # to wait for the page, and to tell a changed markup from an empty one
CHALLENGE_STATUS = 403  # how the site answers a browser it distrusts (T-362)
CHALLENGE_TITLE = "Just a moment"
NAVIGATION_TIMEOUT_MS = 60000
LINK_TIMEOUT_MS = 20000  # served, the page holds its links from the first second
RETRY_PAUSE_SECONDS = 3
SCROLL_STEPS = 3  # each one scrolls 1000 px and waits 2 s
DEBUG_HTML_NAME = "uneed_debug.html"


class UneedScraper:
    def __init__(self):
        self.base_url = "https://www.uneed.best/"
        self.products = []
        self.seen_urls = set()
        self.page_html = ""  # what the page held when no product link was found, for the debug dump

    def _open_browser(self, p: Playwright) -> tuple[Browser, BrowserContext]:
        """Launch the Chromium of the image; the remote browser only when that launch fails.

        The remote one came first until T-362 (2026-12-05): it is an old Chromium (121) that the site answers with
        its challenge page in most cycles, and the run came back empty with exit code 0. The image's own browser, with
        the user agent a headless Chromium reports, gets the page.
        """
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as e:  # broad by design: Playwright launch fallback (no local Chromium on this machine)
            # The first line of Playwright's message says what is missing. It can only name an executable of this machine: the
            # launch never reaches the remote browser, whose address is what must not reach the log.
            reason = str(e).partition("\n")[0]
            named = f"{type(e).__name__}: {reason}" if reason else type(e).__name__
            logger.warning(f"Could not launch the local browser ({named}). Falling back to the remote one.")
            try:
                browser = p.chromium.connect_over_cdp(os.getenv("BROWSERLESS_ENDPOINT", "ws://localhost:3000"))
            except Exception as remote_error:  # its message quotes the endpoint: the type is all the log needs
                raise RuntimeError(f"The remote browser could not be reached ({type(remote_error).__name__})") from None
            return browser, browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=SCRAPER_DEFAULT_USER_AGENT)
        return browser, browser.new_context()

    def _load_products_page(self, page: Page) -> bool:
        """Open the page and wait for its product links; navigate a second time when the site serves its challenge page.

        Returns False when the challenge page came both times: there is nothing to wait for.
        """
        served = False
        for attempt in (1, 2):
            logger.info(f"Navigating to {self.base_url}" + ("" if attempt == 1 else " again"))
            response = page.goto(self.base_url, timeout=NAVIGATION_TIMEOUT_MS, wait_until="domcontentloaded")
            status = response.status if response is not None else None
            if status != CHALLENGE_STATUS and CHALLENGE_TITLE not in page.title():
                served = True
                break
            logger.warning(f"The site answered with its challenge page (HTTP {status})")
            if attempt == 1:
                time.sleep(RETRY_PAUSE_SECONDS)
        if not served:
            return False
        try:
            page.wait_for_selector(ANY_TOOL_LINK_SELECTOR, state="attached", timeout=LINK_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            logger.warning(f"No product link in the page after {LINK_TIMEOUT_MS // 1000} s")
        return True

    def _load_more(self, page: Page) -> None:
        """Scroll to load more."""
        for _ in range(SCROLL_STEPS):
            page.evaluate("window.scrollBy(0, 1000)")
            time.sleep(2)

    def _extract(self, page: Page, max_products: int) -> None:
        """Read the launch cards of the page into ``self.products``; keep the page itself when there is none."""
        link_elements = page.query_selector_all(LAUNCH_LINK_SELECTORS[0])
        if not link_elements:
            link_elements = page.query_selector_all(LAUNCH_LINK_SELECTORS[1])

        logger.info(f"Found {len(link_elements)} launch cards")
        if not link_elements:
            other_links = len(page.query_selector_all(ANY_TOOL_LINK_SELECTOR))
            if other_links:
                logger.warning(f"Found {other_links} links to a tool but not one launch card: the site's markup may have changed")
            self.page_html = page.content()
            return

        for link in link_elements:
            if len(self.products) >= max_products:
                break
            try:
                self._read_link(link)
            except PlaywrightError as e:  # a link that left the DOM while the page was still settling: only that one is lost
                logger.warning(f"Skipped a link the page changed under the scraper ({type(e).__name__})")

    def _read_link(self, link: ElementHandle) -> None:
        """Read one product link into ``self.products``; links without an address or a name are left out."""
        url = link.get_attribute("href")
        if not url:
            return

        full_url = "https://www.uneed.best" + url if url.startswith("/") else url

        if full_url in self.seen_urls:
            return

        # Extract text info from the link or parent
        # Uneed redesigned (~Sep 2026): card links are absolute-overlay <a> with
        # aria-label and NO inner text, so inner_text() is empty. Fall back to
        # aria-label, then to the link's title attribute.
        name = link.inner_text().split("\n")[0].strip()  # Often name is first line
        if not name:
            name = (link.get_attribute("aria-label") or "").strip()
        if not name:
            name = (link.get_attribute("title") or "").strip()

        # Try to find description in parent card
        # Walk up
        card: ElementHandle | None = link
        description = ""
        for _ in range(3):
            if not card:
                break
            card = card.query_selector("xpath=..")
            if not card:
                break

            # Look for p tag that is not the name
            p_tags = card.query_selector_all("p")
            for p_tag in p_tags:
                text = p_tag.inner_text().strip()
                if text and text != name and len(text) > 10:
                    description = text
                    break
            if description:
                break

        if name:
            self.products.append({"name": name, "url": full_url, "description": description, "source": "uneed.best"})
            self.seen_urls.add(full_url)

    def scrape(self, max_products: int = 50) -> list[dict[str, Any]]:
        """Main scraping method."""
        logger.info("Starting Uneed.best scraper with Playwright...")

        with sync_playwright() as p:
            browser, context = self._open_browser(p)
            page = context.new_page()

            try:
                if self._load_products_page(page):
                    self._load_more(page)
                    logger.info("Extracting products...")
                self._extract(page, max_products)
            finally:
                browser.close()

        logger.info(f"Total unique products scraped: {len(self.products)}")
        return self.products


def process_data(raw_products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Process raw scraped data into final format."""
    processed = []
    current_time = datetime.now(UTC).isoformat()

    for i, p in enumerate(raw_products):
        try:
            processed.append(
                {
                    "id": f"uneed_product_{i}",
                    "name": p["name"],
                    "tagline": p["description"],
                    "description": p["description"],
                    "url": p["url"],
                    "website": p["url"],
                    "votes_count": 0,  # the home page shows a vote count on each card; this ETL does not read it
                    "featured_at": current_time,  # when the run read the list: the home page gives no launch date, and lists one day
                    "created_at": current_time,
                    "platform": "uneed.best",
                    "data_source": "uneed_scrape_playwright",
                    "topics": ["tech", "tools"],
                }
            )
        except (KeyError, TypeError, ValueError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.warning(f"Error processing item {i}: {type(e).__name__}")
            continue

    return processed


def _dump_debug_html(scraper: UneedScraper) -> None:
    """Keep what the browser got when nothing was found, for the next look (``logs/uneed_debug.html``)."""
    try:
        debug_path = os.path.join(get_project_root(), "logs", DEBUG_HTML_NAME)
        # logs/ appears with the dump, not at import (T-207)
        os.makedirs(os.path.dirname(debug_path), exist_ok=True)
        with open(debug_path, "w", encoding="utf-8") as f:
            f.write(scraper.page_html)
        logger.info(f"Dumped the page to {debug_path}")
    except Exception as dump_err:  # the dump is a courtesy: the error raised next is what matters
        # The type of the error alone: its message may quote an address (T-397).
        logger.warning(f"Debug HTML dump failed: {type(dump_err).__name__}")


def main():
    try:
        scraper = UneedScraper()
        raw_products = scraper.scrape(max_products=50)

        if not raw_products:
            # Until T-362 the run returned here with exit code 0 and the cycle said SUCCESS; the previous file is kept.
            logger.warning("No products scraped.")
            _dump_debug_html(scraper)
            raise RuntimeError("No products scraped from Uneed: nothing was saved and the previous file is kept")

        processed_data = process_data(raw_products)

        # Save
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data", "uneed")
        ensure_directories([output_dir])

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        latest_json = os.path.join(output_dir, "uneed_latest.json")
        archive_json = os.path.join(output_dir, f"uneed_{timestamp}.json")

        write_json_whole(latest_json, processed_data)
        write_json_whole(archive_json, processed_data)

        logger.info(f"Saved {len(processed_data)} products to {latest_json}")

    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"ETL failed: {type(e).__name__}")
        raise


if __name__ == "__main__":
    main()
