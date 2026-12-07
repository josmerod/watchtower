"""Scrape Class Central's Coursera provider catalog into data/classcentral/.

Despite the historical filename, this ETL does NOT touch deeplearning.ai; it
scrapes classcentral.com/provider/coursera. Its output feeds the dashboard
Learning tab (Coursera subtab).

How many pages a run reads (T-378): the scraper decides, because ``--max-pages`` has no default: 50 pages when no
run is recorded yet, 10 on every run after. Each run replaces the catalog with what it read. It stays as
production runs it; a default on the argument would change what a fresh volume reads.

What a run keeps under data/classcentral/debug/ (T-477): only a page that could not be read, its HTML and its
screenshot when the browser gives one, under the fixed names ``page_failed.html`` and ``page_failed.png``, which
the next page that fails overwrites. A page that loads, with courses or without, leaves nothing there: one that
lists no course is an empty answer. The folder is created only when such a dump is written.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from typing import Any

# Add project root to Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
# Import utilities
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.exceptions.base import error_frames, error_text
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

# The logger's name is written out: the orchestrator runs this file by path, where ``__name__`` is ``__main__`` (T-378).
logger = get_logger("src.etl.goldigging.goldigging_deeplearningai_courses")

# Constants
BASE_OUTPUT_DIR = "data/classcentral"
MAX_PAGES_FIRST_RUN = 50
MAX_PAGES_SUBSEQUENT_RUN = 10
# Named with a slash on every platform: the line of a page that could not be read says where its dump was kept.
DEBUG_DIR = f"{BASE_OUTPUT_DIR}/debug"


class ClassCentralScraper:
    """Scraper for retrieving Coursera courses from classcentral.com.

    This class uses direct HTTP requests to retrieve courses from classcentral.com
    and save them in JSON and CSV formats for further analysis.
    """

    BASE_URL = "https://www.classcentral.com/provider/coursera"

    def __init__(self, max_pages: int | None = None) -> None:
        """Initialize the ClassCentralScraper.

        Args:
            max_pages: Maximum number of pages to scrape. If None, determined automatically
                       based on whether this is first run (50 pages) or subsequent run (10 pages).
        """
        # Ensure base output directory exists
        project_root = get_project_root()
        self.output_dir = os.path.join(project_root, BASE_OUTPUT_DIR)
        ensure_directories([BASE_OUTPUT_DIR])

        # Where the dump of a page that could not be read is kept (T-477). The folder is created when such a dump is written, and at no other time.
        self.debug_dir = os.path.join(self.output_dir, "debug")

        # Define output files
        self.courses_file = os.path.join(self.output_dir, "coursera_courses.json")
        self.last_run_file = os.path.join(self.output_dir, "last_run_info.json")

        # Configuration
        self.max_pages = max_pages

        # Determine if this is first run
        self.is_first_run = not os.path.exists(self.last_run_file)

        # Set max pages based on whether this is first run
        if self.max_pages is None:
            if self.is_first_run:
                logger.info(f"First run detected, will scrape {MAX_PAGES_FIRST_RUN} pages")
                self.max_pages = MAX_PAGES_FIRST_RUN
            else:
                logger.info(f"Not first run, using default of {MAX_PAGES_SUBSEQUENT_RUN} pages")
                self.max_pages = MAX_PAGES_SUBSEQUENT_RUN

    async def scrape_courses(self) -> list[dict[str, Any]]:
        """Scrape courses from classcentral.com.

        Returns:
            List of dictionaries containing course information.
        """
        from bs4 import BeautifulSoup
        from playwright.async_api import async_playwright

        all_courses = []
        page_num = 1

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    user_agent=SCRAPER_DEFAULT_USER_AGENT,
                )
                page = await context.new_page()

                # Visit the main site first to establish cookies
                logger.info("Visiting main site to establish cookies")
                await page.goto("https://www.classcentral.com/", timeout=60000)
                await page.wait_for_timeout(3000)

                while page_num <= self.max_pages:  # type: ignore[operator]  # __init__ resolves the None default to MAX_PAGES_*_RUN, so max_pages is always int here
                    url = f"{self.BASE_URL}?sort=created-up&page={page_num}"
                    logger.info(f"Fetching page {page_num}: {url}")

                    try:
                        await page.goto(url, timeout=60000)
                        await page.wait_for_timeout(5000)  # Wait for page to load

                        # Extract course elements
                        content = await page.content()
                        soup = BeautifulSoup(content, "html.parser")

                        # Find all course listings - they're in a list structure
                        course_elements = soup.find_all("li", class_="course-list-course")

                        if not course_elements:
                            # Try alternative selector
                            course_elements = soup.select("div.catalog-grid__results li")

                        if not course_elements:
                            # The page loaded and lists no course: an empty answer, not a page that failed, so nothing is kept of it (T-477)
                            logger.info(f"No courses found on page {page_num}")

                            # Check if we've reached the end (no next page link)
                            next_link = soup.find("link", attrs={"rel": "next"})
                            if not next_link:
                                logger.info("No next page link found, stopping")
                                break

                            page_num += 1
                            continue

                        logger.info(f"Found {len(course_elements)} course elements on page {page_num}")

                        # Process courses
                        for course_element in course_elements:
                            course_data = self.extract_course_info(course_element, soup)
                            if course_data:
                                all_courses.append(course_data)

                        # Check for next page
                        next_link = soup.find("link", attrs={"rel": "next"})
                        if not next_link:
                            logger.info("No next page link found, stopping")
                            break

                        # Next page exists, move to next page
                        page_num += 1

                    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                        # The page by its number and the type of the error: the call log of the browser names the address of the page (T-410)
                        logger.error(f"Error processing page {page_num}: {error_text(e)}")
                        await self._keep_the_page(page, page_num)
                        break

                await browser.close()

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            # The type of the error: the message of the browser names the address of the page (T-410)
            logger.error(f"Error in scrape_courses: {error_text(e)}")

        logger.info(f"Scraped {len(all_courses)} courses in total")
        return all_courses

    async def _keep_the_page(self, page: Any, page_num: int) -> None:
        """Keep what the browser holds of a page that could not be read, as evidence (T-477): its HTML and, when the browser gives one, its screenshot.

        Both go under fixed names in the debug folder, which is created here and at no other time, so the page that fails after another one
        overwrites what that one left. One line at WARNING names the files by their path from the root of the project, never an address.
        The evidence never decides how the run ends: when the HTML cannot be had or written, one line at WARNING says so and nothing is kept,
        and when the screenshot cannot be taken the HTML stays, named alone.
        """
        kept = os.path.join(self.debug_dir, "page_failed.html")
        try:
            content = await page.content()
            os.makedirs(self.debug_dir, exist_ok=True)
            with open(kept, "w", encoding="utf-8") as f:
                f.write(content)
        except Exception as e:  # broad by design: no run is worth its evidence, and the error of the browser names the address that was asked for (T-410)
            logger.warning(f"The HTML of page {page_num} could not be kept as evidence: {error_text(e)}")
            return
        named = f"{DEBUG_DIR}/page_failed.html"
        try:
            await page.screenshot(path=os.path.join(self.debug_dir, "page_failed.png"))
            named += f" and its screenshot in {DEBUG_DIR}/page_failed.png"
        except Exception as e:  # broad by design: as above
            logger.warning(f"The screenshot of page {page_num} could not be kept as evidence: {error_text(e)}")
        logger.warning(f"Page {page_num} could not be read: its HTML is kept as evidence in {named}")

    def extract_course_info(self, course_element, soup) -> dict[str, Any] | None:
        """Extract course information from a course element.

        Args:
            course_element: BeautifulSoup element containing course information.
            soup: The complete BeautifulSoup object for context

        Returns:
            Dictionary with extracted course information.
        """
        course_data = {}

        try:
            # Extract course title and URL
            course_name_element = course_element.find("h2", class_="text-1")
            if course_name_element:
                course_data["title"] = course_name_element.text.strip()

                # Get course URL from the nearest a tag
                a_tag = course_name_element.find_parent("a")
                if a_tag:
                    relative_url = a_tag.get("href", "")
                    course_data["url"] = f"https://www.classcentral.com{relative_url}"

            # Extract institution
            institution_element = course_element.find("a", href=lambda x: x and "/institution/" in x)
            if institution_element:
                course_data["institution"] = institution_element.text.strip()

            # Extract description
            desc_element = course_element.find("p", class_="text-2")
            if desc_element and desc_element.a:
                course_data["description"] = desc_element.a.text.strip()

            # Extract details from the list items
            details_list = course_element.find("ul")
            if details_list:
                list_items = details_list.find_all("li")

                for item in list_items:
                    icon = item.find("i")
                    if not icon:
                        continue

                    icon_class = icon.get("class", [])
                    text_content = item.get_text(strip=True)

                    # Provider
                    if "icon-provider-charcoal" in icon_class:
                        course_data["provider"] = "Coursera"

                    # Duration
                    elif "icon-clock-charcoal" in icon_class:
                        course_data["duration"] = text_content

                    # Start date
                    elif "icon-calendar-charcoal" in icon_class:
                        course_data["start_date"] = text_content

                    # Cost/Pricing
                    elif "icon-tag-red" in icon_class or "icon-tag-charcoal" in icon_class:
                        course_data["cost"] = text_content
                        course_data["is_free"] = "Free" in text_content

            # Extract rating if available
            rating_element = course_element.find("span", class_="cmpt-rating-medium")
            if rating_element:
                filled_stars = rating_element.find_all("i", class_=lambda c: c and "icon-star-" in c and "empty" not in c)
                course_data["rating"] = len(filled_stars) if filled_stars else 0

            # Extract subject/category if available
            track_props = course_element.find(attrs={"data-track-props": True})
            if track_props:
                try:
                    props = json.loads(track_props["data-track-props"])
                    if "course_subject" in props:
                        course_data["subject"] = props["course_subject"]
                    if "course_language" in props:
                        course_data["language"] = props["course_language"]
                    if "course_certificate" in props:
                        course_data["certificate_offered"] = props["course_certificate"]
                except (json.JSONDecodeError, KeyError) as e:
                    logger.warning(f"Error extracting track props: {error_text(e)}")

            # Add metadata. When the course was last seen on the site: the instant of the run in UTC, with its zone named. The freshness
            # watcher reads "scraped_at" as UTC (T-390); without the zone it was the hour of the clock of the machine.
            course_data["scraped_at"] = datetime.now(UTC).isoformat()

        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            logger.error(f"Error extracting course info: {error_text(e)}")
            return None

        return course_data

    def save_courses(self, courses: list[dict[str, Any]]) -> None:
        """Save scraped courses to JSON and CSV files.

        Args:
            courses: List of course dictionaries to save.
        """
        if not courses:
            logger.warning("No courses to save")
            return

        try:
            # Ensure we have at least some data before saving
            if len(courses) < 3:
                logger.warning(f"Found only {len(courses)} courses, which is suspiciously low. Check scraping.")

            # Save courses as JSON: written beside the catalog and moved over it, so that a failed write cannot empty it
            temporary_file = f"{self.courses_file}.tmp"
            try:
                with open(temporary_file, "w", encoding="utf-8") as f:
                    json.dump(courses, f, ensure_ascii=False, indent=2)
                os.replace(temporary_file, self.courses_file)
            except Exception:
                if os.path.exists(temporary_file):
                    os.remove(temporary_file)
                raise
            logger.info(f"Saved {len(courses)} courses to {self.courses_file}")

            # Update last run information
            last_run_info = {
                "timestamp": datetime.now(UTC).isoformat(),
                "courses_count": len(courses),
            }

            write_json_whole(self.last_run_file, last_run_info)

            # Save as CSV for easier viewing
            try:
                import pandas as pd

                csv_file = os.path.join(self.output_dir, "coursera_courses.csv")
                # Convert to DataFrame
                df = pd.DataFrame(courses)
                # Drop description to avoid CSV formatting issues
                if "description" in df.columns:
                    df = df.drop(columns=["description"])
                df.to_csv(csv_file, index=False)
                logger.info(f"Also saved courses to CSV: {csv_file}")
            except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
                logger.warning(f"Could not save courses to CSV: {error_text(e)}")

        except Exception as e:  # broad by design: whole save function incl. json + pandas
            logger.error(f"Error saving courses: {error_text(e)}")
            raise  # the script exits 1: a run whose catalog could not be written is no success

    async def run(self) -> None:
        """Run the scraper asynchronously."""
        logger.info("Starting Class Central Coursera course scraper")
        courses = await self.scrape_courses()
        if not courses:
            # No course was read from any page: the run fails here, and the catalog keeps what it had
            raise RuntimeError("Class Central Coursera courses ETL read nothing: no course was read from the provider catalog; nothing was saved and the previous file is kept")
        self.save_courses(courses)
        logger.info("Class Central Coursera course scraping completed")


async def main_async(max_pages: int | None = None) -> None:
    """Asynchronous main entry point for the script.

    A failure propagates to ``main``, which logs it once with the frames of the error and exits 1.

    Args:
        max_pages: Optional override for the number of pages to scrape.
    """
    logger.info("Starting Class Central Coursera course scraping process")
    scraper = ClassCentralScraper(max_pages=max_pages)
    await scraper.run()
    logger.info("Class Central Coursera course scraping completed successfully")


def main(max_pages: int | None = None) -> None:
    """Synchronous main entry point for the script.

    This function sets up the event loop and runs the async main function. A failure is logged here, once, with the
    frames of the error, and the script exits 1.

    Args:
        max_pages: Optional override for the number of pages to scrape.
    """
    try:
        # On Windows, use the ProactorEventLoop policy
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

        asyncio.run(main_async(max_pages=max_pages))
    except KeyboardInterrupt:
        logger.info("Script interrupted by user")
        sys.exit(0)
    except Exception as e:  # broad by design: asyncio entry point incl. event-loop policy setup
        # The run ends here without raising the error again: its frames stay, where its traceback used to be printed (T-410)
        logger.error(f"Class Central courses ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)


def _argument_parser() -> argparse.ArgumentParser:
    """The command line of the script: ``--max-pages``, with no default, so that the scraper chooses by whether a run is recorded."""
    parser = argparse.ArgumentParser(description="Scrape Coursera courses from classcentral.com")
    parser.add_argument("--max-pages", type=int, help="Maximum number of pages to scrape")
    return parser


if __name__ == "__main__":
    args = _argument_parser().parse_args()
    main(max_pages=args.max_pages)
    logger.info("Script completed")
