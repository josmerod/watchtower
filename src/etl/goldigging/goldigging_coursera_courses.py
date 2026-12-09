"""Scrape Class Central's Coursera provider catalog into data/coursera/.

Scrapes classcentral.com/provider/coursera (not coursera.org). The Learning tab of the dashboard prefers this ETL's catalog,
data/coursera/coursera_courses.json, and reads data/classcentral/coursera_courses.json, the last pages goldigging_deeplearningai_courses.py writes, only without it.

How many pages a run reads (T-378): 10 on every run, first run included. The orchestrator runs this file with no
argument, ``--max-pages`` then defaults to 10, and each run merges what it read into the catalog and stamps it. The
scraper built without ``max_pages`` reads 150 pages when no run is recorded yet and 10 after; that branch is not
reached from the command line since the argument got a default (5 in April 2025, five days after it was added
without one; 10 since May 2025). It stays as production runs it: a fresh volume then gets the newest ten pages,
not 150.

What a run keeps under data/coursera/debug/ (T-449): the HTML of a page that lists no course, the evidence of that failure,
under the name ``page_N_failed.html``. A page that loads leaves nothing there, and the folder is created only when a dump
is written; nothing else is saved, no screenshot.
"""

import argparse
import asyncio
import json
import os
import random
import sys
from datetime import UTC, datetime
from typing import Any

# Add project root to Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
# Import utilities
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.previous_file import read_previous
from src.exceptions.base import error_frames, error_text
from src.utils.course_deduplication import deduplicate_courses
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

# The logger is named by the path of the module, written out: the orchestrator runs this file by path, where ``__name__`` is ``__main__`` (T-388; until
# then the name was written by hand, T-378).
logger = get_logger("src.etl.goldigging.goldigging_coursera_courses")

# Constants
BASE_OUTPUT_DIR = "data/coursera"
MAX_PAGES_FIRST_RUN = 150
MAX_PAGES_SUBSEQUENT_RUN = 10
# Named with a slash on every platform: the line of a page that lists no course says where its HTML was kept.
DEBUG_DIR = f"{BASE_OUTPUT_DIR}/debug"


class CourseraScraper:
    """Scraper for retrieving Coursera courses from Class Central.

    This class uses Playwright to scrape the Coursera provider page on classcentral.com
    and saves the course data in JSON and CSV formats for further analysis.
    """

    BASE_URL = "https://www.classcentral.com/provider/coursera"

    def __init__(self, max_pages: int | None = None) -> None:
        """Initialize the CourseraScraper.

        Args:
            max_pages: Maximum number of pages to scrape. If None, determined automatically
                       based on whether this is first run (150 pages) or subsequent run (10 pages).
        """
        # Ensure base output directory exists
        project_root = get_project_root()
        self.output_dir = os.path.join(project_root, BASE_OUTPUT_DIR)
        ensure_directories([BASE_OUTPUT_DIR])

        # Where the HTML of a page that lists no course is kept (T-449). The folder is created when such a dump is written, and at no other time.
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
        """Scrape courses from classcentral.com (Coursera provider)."""
        from bs4 import BeautifulSoup
        from playwright.async_api import async_playwright

        all_courses: list[dict[str, Any]] = []
        page_num = 1

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,  # Must run headless in Docker
                    args=["--disable-blink-features=AutomationControlled"],
                )
                context = await browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    user_agent=SCRAPER_DEFAULT_USER_AGENT,
                )
                # Stealth: mask automation to bypass Cloudflare detection
                await context.add_init_script("() => { Object.defineProperty(navigator, 'webdriver', { get: () => undefined }); }")
                page = await context.new_page()

                # Visit the main site first to establish cookies
                logger.info("Visiting main site to establish cookies")
                await page.goto("https://www.classcentral.com/", timeout=60000)
                await page.wait_for_timeout(3000)

                while page_num <= self.max_pages:  # type: ignore[operator]  # __init__ resolves the None default to MAX_PAGES_*_RUN, so max_pages is always int here
                    url = f"{self.BASE_URL}?sort=created-down&page={page_num}"
                    logger.info(f"Fetching page {page_num}: {url}")

                    try:
                        await page.goto(url, timeout=60000)
                        await page.wait_for_timeout(random.randint(5000, 8000))  # Wait with random delay to avoid detection

                        # Extract page content, fallback to cloudscraper if Cloudflare challenge
                        content = await page.content()
                        # Detect Cloudflare challenge page
                        if "Just a moment" in content or "needs to review the security" in content:
                            logger.warning(f"Cloudflare challenge detected on page {page_num}, falling back to cloudscraper")
                            try:
                                import cloudscraper

                                scraper = cloudscraper.create_scraper()
                                resp = scraper.get(
                                    url,
                                    headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT},
                                )
                                content = resp.text
                            except ImportError:
                                logger.error("cloudscraper not installed; install via 'pip install cloudscraper'")
                        # Parse content
                        soup = BeautifulSoup(content, "html.parser")

                        # Find all course listings - they're in a list structure
                        course_elements = soup.find_all("li", class_="course-list-course")

                        if not course_elements:
                            # Try alternative selector
                            course_elements = soup.select("div.catalog-grid__results li")

                        if not course_elements:
                            # The evidence of a page that lists no course: what the site answered, for a look at why (T-449). A page that loads
                            # leaves nothing under debug/. The page is named by its number here, never by its address.
                            os.makedirs(self.debug_dir, exist_ok=True)
                            with open(os.path.join(self.debug_dir, f"page_{page_num}_failed.html"), "w", encoding="utf-8") as f:
                                f.write(content)
                            logger.warning(f"No courses found on page {page_num}; its HTML was kept as {DEBUG_DIR}/page_{page_num}_failed.html")
                            break

                        logger.info(f"Found {len(course_elements)} course elements on page {page_num}")

                        # Process courses
                        for course_element in course_elements:
                            course_data = self.extract_course_info(course_element, soup)
                            if course_data:
                                all_courses.append(course_data)

                        page_num += 1

                    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                        # The page by its number and the type of the error: the call log of the browser names the address of the page (T-410)
                        logger.error(f"Error processing page {page_num}: {error_text(e)}")
                        break

                await browser.close()

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            # The type of the error: the message of the browser names the address of the page (T-410)
            logger.error(f"Error in scrape_courses: {error_text(e)}")

        logger.info(f"Scraped {len(all_courses)} courses in total")
        return all_courses

    def extract_course_info(self, course_element, soup) -> dict[str, Any] | None:
        """Extract course information from a ClassCentral course listing."""
        course_data: dict[str, Any] = {}

        try:
            # Extract course title and URL
            course_name_element = course_element.find("h2", class_="text-1")
            if course_name_element:
                course_data["title"] = course_name_element.text.strip()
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
            if desc_element:
                course_data["description"] = desc_element.text.strip()

            # Extract details
            details_list = course_element.find("ul")
            if details_list:
                for item in details_list.find_all("li"):
                    icon = item.find("i")
                    if not icon:
                        continue
                    icon_class = icon.get("class", [])
                    text_content = item.get_text(strip=True)

                    if "icon-provider-charcoal" in icon_class:
                        course_data["provider"] = "Coursera"
                    elif "icon-clock-charcoal" in icon_class:
                        course_data["duration"] = text_content
                    elif "icon-calendar-charcoal" in icon_class:
                        course_data["start_date"] = text_content
                    elif "icon-tag-red" in icon_class or "icon-tag-charcoal" in icon_class:
                        course_data["cost"] = text_content
                        course_data["is_free"] = "Free" in text_content

            # Extract rating
            rating_element = course_element.find("span", class_="cmpt-rating-medium")
            if rating_element:
                filled_stars = rating_element.find_all("i", class_=lambda c: c and "icon-star-" in c and "empty" not in c)
                course_data["rating"] = len(filled_stars)

            # Extract subject and language from track props
            track_props = course_element.find(attrs={"data-track-props": True})
            if track_props:
                try:
                    props = json.loads(track_props["data-track-props"])
                    course_data["subject"] = props.get("course_subject", "")
                    course_data["language"] = props.get("course_language", "")
                    course_data["certificate_offered"] = props.get("course_certificate", False)
                except json.JSONDecodeError:
                    pass

            # When the course was last seen on the site: the instant of the run in UTC, with its zone named. The freshness watcher reads
            # "scraped_at" as UTC (T-390); without the zone it was the hour of the clock of the machine.
            course_data["scraped_at"] = datetime.now(UTC).isoformat()

        except Exception as e:  # broad by design: BeautifulSoup DOM extraction from messy external HTML
            # The class of the error, and its message only when it names no address (T-397)
            logger.error(f"Error extracting course info: {error_text(e)}")
            return None

        return course_data

    def save_courses(self, courses: list[dict[str, Any]]) -> None:
        """Save scraped courses to JSON and CSV files, the catalog of the run before kept and the run's added.

        Args:
            courses: List of course dictionaries to save.

        Raises:
            ETLError: The catalog is there and cannot be read whole. Nothing is written then: until 2026-12-09 a file that was not
                JSON was replaced by what the run read alone, with a line of warning, and every course of the runs before was
                lost (T-496).
        """
        if not courses:
            logger.warning("No courses to save")
            return

        # If the file is there, we don't delete it, we update the contents: it is read whole before anything is written (T-496)
        existing_courses = read_previous(self.courses_file, what="list of courses", shape=list, each=dict, logger=logger)
        all_courses = courses if existing_courses is None else existing_courses + courses
        if existing_courses is not None:
            logger.info(f"Combined {len(courses)} new courses with {len(existing_courses)} existing courses")

        try:
            # Ensure we have at least some data before saving
            if len(courses) < 3:
                logger.warning(f"Found only {len(courses)} courses, which is suspiciously low. Check scraping.")

            # Deduplicate courses before saving
            deduplicated_courses, removed_count = deduplicate_courses(all_courses, key_field="url", prefer_newer=True)
            if removed_count > 0:
                logger.info(f"Removed {removed_count} duplicate courses")

            # Sort courses by scraped_at date in descending order (newest first)
            if deduplicated_courses and "scraped_at" in deduplicated_courses[0]:
                deduplicated_courses.sort(key=lambda x: x.get("scraped_at", ""), reverse=True)
                logger.info("Sorted courses by newest first before saving")

            # Save courses as JSON: written beside the catalog and moved over it, so that a failed write cannot empty it
            temporary_file = f"{self.courses_file}.tmp"
            try:
                with open(temporary_file, "w", encoding="utf-8") as f:
                    json.dump(deduplicated_courses, f, ensure_ascii=False, indent=2)
                os.replace(temporary_file, self.courses_file)
            except Exception:
                if os.path.exists(temporary_file):
                    os.remove(temporary_file)
                raise
            logger.info(f"Saved {len(deduplicated_courses)} unique courses to {self.courses_file}")

            # Update last run information
            last_run_info = {
                "timestamp": datetime.now(UTC).isoformat(),
                "courses_count": len(deduplicated_courses),
                "new_courses_added": len(courses),
                "duplicates_removed": removed_count,
            }

            write_json_whole(self.last_run_file, last_run_info)

            # Save as CSV for easier viewing
            try:
                import pandas as pd

                csv_file = os.path.join(self.output_dir, "coursera_courses.csv")
                # Convert to DataFrame
                df = pd.DataFrame(deduplicated_courses)
                # Drop description to avoid CSV formatting issues
                if "description" in df.columns:
                    df = df.drop(columns=["description"])
                df.to_csv(csv_file, index=False)
                logger.info(f"Also saved courses to CSV: {csv_file}")
            except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
                # The class of the error, and its message only when it names no address (T-397)
                logger.warning(f"Could not save courses to CSV: {error_text(e)}")

        except Exception as e:  # broad by design: whole save function incl. json + pandas
            # The class of the error, and its message only when it names no address (T-397)
            logger.error(f"Error saving courses: {error_text(e)}")
            raise  # the script exits 1: a run whose catalog could not be written is no success

    async def run(self) -> None:
        """Run the scraper asynchronously."""
        logger.info("Starting Coursera course scraper")
        courses = await self.scrape_courses()
        if not courses:
            # No course was read from any page: the run fails here, and the catalog keeps what it had
            raise RuntimeError("Coursera courses ETL read nothing: no course was read from the Class Central catalog; nothing was saved and the previous file is kept")
        self.save_courses(courses)
        logger.info("Coursera course scraping completed")


async def main_async(max_pages: int | None = None) -> None:
    """Asynchronous main entry point for the script.

    A failure propagates to ``main``, which logs it once with the frames of the error and exits 1.

    Args:
        max_pages: Optional override for the number of pages to scrape.
    """
    logger.info("Starting Coursera course scraping process")
    scraper = CourseraScraper(max_pages=max_pages)
    await scraper.run()
    logger.info("Coursera course scraping completed successfully")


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
        logger.error(f"Coursera courses ETL failed: {error_text(e)}\n{error_frames(e)}")
        sys.exit(1)


def _argument_parser() -> argparse.ArgumentParser:
    """The command line of the script: ``--max-pages``, 10 pages when it is not given (the module docstring says why)."""
    parser = argparse.ArgumentParser(description="Scrape Coursera courses from classcentral.com provider page")
    parser.add_argument("--max-pages", type=int, help="Maximum number of pages to scrape", default=10)
    return parser


if __name__ == "__main__":
    args = _argument_parser().parse_args()
    main(max_pages=args.max_pages)
    logger.info("ClassCentral Coursera scraper script completed")
