"""ETL for extracting latest courses from Pluralsight.

What the reading keeps (T-477): nothing while its pages load. A page that could not be read, by an error of its reading or by a wait
for its course links that ran out with no course to read after it, keeps its HTML as evidence under
``data/pluralsight_courses/output/debug_page_failed_playwright.html``, which the next page that fails overwrites, and one line at
WARNING names the file by its path from the root of the project. What is said per page and per course goes out at DEBUG; the address
of each page and the count of the run stay at INFO.

What a page is waited for (T-492): its course links, attached, with one budget. Until 2026-12-08 the reading paused five seconds
after the navigation and then waited ten more for the first match, in the order of the document, of a list of four selectors to be
visible. On the catalog that first match was a ``div`` inside a menu of the header that the page keeps hidden, so the wait ran out on
every page with a line that said no selector had been found, while the ten course links were there and visible.
"""

import asyncio
import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from bs4 import BeautifulSoup, Tag

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.base import BaseETL
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.models.course import PluralsightCourseModel
from src.utils.datetime_utils import sortable_date, utc_now, utc_stamp
from src.utils.file_system import write_json_whole

# Where the HTML of a page that could not be read is kept, as evidence (T-477): its path from the root of the project, as the base
# class lays the folders of an ETL out (data/<name>/output/)
KEPT_PAGE = Path("data") / "pluralsight_courses" / "output" / "debug_page_failed_playwright.html"

# What the reading of a page waits for before it reads the page, and the selector it takes its elements from (T-492): the links of
# the courses, the first of the list it asks for. On the catalog of 2026-12-08 it was the only selector of the list that matched
# (ten links, in a live reading and in the page the old code saved); the wait used to ask for a list whose first match in the order
# of the document was a ``div`` inside a menu of the header that the page keeps hidden, and so ran out on every page.
COURSE_LINKS = 'a[href*="/courses/"]'
WAIT_FOR_COURSES_MS = 15000


class PluralsightETL(BaseETL[dict, PluralsightCourseModel]):
    """ETL for extracting latest courses from Pluralsight."""

    def __init__(self, max_pages: int = 5, **kwargs):
        """Initialize the Pluralsight ETL with configuration."""
        super().__init__(
            name="pluralsight_courses",
            description="Extract latest courses from Pluralsight",
            **kwargs,
        )
        self.max_pages = max_pages
        self.base_url = "https://www.pluralsight.com"
        self.browse_url = f"{self.base_url}/browse"

    def extract(self) -> list[dict]:
        """Extract course data from Pluralsight browse pages."""
        # Use asyncio to run the async scraping method
        return asyncio.run(self._extract_async())

    async def _extract_async(self) -> list[dict]:
        """Async extraction using Playwright for JavaScript rendering."""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            self.logger.error("Playwright not installed. Run: pip install playwright")
            raise

        courses = []

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                )
                context = await browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    user_agent=SCRAPER_DEFAULT_USER_AGENT,
                )
                page = await context.new_page()

                for page_num in range(1, self.max_pages + 1):
                    self.logger.debug(f"Extracting from page {page_num}")

                    try:
                        page_courses = await self._extract_page_async(page, page_num)
                        courses.extend(page_courses)

                        # Rate limiting
                        await asyncio.sleep(random.uniform(2, 4))

                    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                        # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
                        self.logger.error(f"Error extracting page {page_num}: {error_text(e)}")
                        continue

                await browser.close()

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            self.logger.error(f"Error in async extraction: {error_text(e)}")

        self.logger.info(f"Extracted {len(courses)} courses total")
        return courses

    async def _extract_page_async(self, page, page_num: int) -> list[dict]:
        """Extract courses from a single page using Playwright."""
        url = f"{self.browse_url}?sort=new&page={page_num}"
        # What the wait for the course links catches (T-477): the class of every error of the browser, ``Error``, and under it the one
        # of a wait that ran out, ``TimeoutError``. It used to catch anything, a task cancelled or an interrupt included.
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        try:
            self.logger.info(f"Navigating to: {url}")
            await page.goto(url, timeout=60000)

            # Wait for the course links to be attached, with one budget and no pause of courtesy (T-492). The links are what the
            # reading reads below, so the page is not read before they are there; and what the wait asks for is asked attached,
            # not visible: whether the first of them is shown says nothing of the rest. The words of the wait that ran out say that
            # the page is read anyway, because it is: one that gives its courses after the wait was read, and keeps nothing (T-449).
            the_wait_ran_out = False
            try:
                await page.wait_for_selector(COURSE_LINKS, state="attached", timeout=WAIT_FOR_COURSES_MS)
            except PlaywrightTimeoutError:
                self.logger.warning(f"The course links of page {page_num} did not show in {WAIT_FOR_COURSES_MS // 1000} s: the page is read as it is")
                the_wait_ran_out = True
            except PlaywrightError as e:
                self.logger.warning(f"The wait for the course links of page {page_num} ended with {error_text(e)}: the page is read as it is")
                the_wait_ran_out = True

            # Get page content and parse with BeautifulSoup
            content = await page.content()
            soup = BeautifulSoup(content, "html.parser")
            courses = []

            # Look for course cards with better selectors for modern Pluralsight
            # (Playwright path appends dicts, BeautifulSoup fallback appends Tags; the
            # consumer _extract_course_from_element duck-types both)
            course_elements: list[dict[str, str] | Tag] = []

            # Try multiple selectors that might match Pluralsight's structure. The course links come first (T-492): the wait above
            # waited for them, and they are what the catalog gives.
            selectors_to_try = [
                COURSE_LINKS,  # Course URLs
                'div[data-cy*="course"]',  # Data-cy attributes
                ".course-card",  # Course card class
                '[class*="course"]',  # Any class containing "course"
                '[data-testid*="course"]',  # Test ID attributes
                ".search-result",  # Search result items
                '[class*="card"]',  # Generic cards
            ]

            for selector in selectors_to_try:
                try:
                    elements = await page.query_selector_all(selector)
                    if elements:
                        self.logger.debug(f"Found {len(elements)} elements with selector: {selector}")
                        # Extract data directly from Playwright elements
                        for element in elements[:20]:  # Limit to first 20
                            # Get href and text content directly from Playwright element
                            try:
                                href = await element.get_attribute("href")
                                text_content = await element.text_content()
                                inner_text = await element.inner_text() if hasattr(element, "inner_text") else ""

                                if href and "/courses/" in href:
                                    # Create a simple dict to pass to extraction
                                    element_data = {
                                        "href": href,
                                        "text": text_content or inner_text or "",
                                        "type": "playwright_element",
                                    }
                                    course_elements.append(element_data)
                            except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
                                self.logger.debug(f"Error extracting from element: {error_text(e)}")
                                continue
                        break
                except Exception as e:  # broad by design: Playwright selector strategy attempts on messy DOM
                    self.logger.debug(f"Selector {selector} failed: {error_text(e)}")
                    continue

            # If no elements found with Playwright selectors, fall back to BeautifulSoup parsing
            if not course_elements:
                self.logger.info("No elements found with Playwright selectors, trying BeautifulSoup parsing")
                # Try finding course links in the rendered HTML
                all_links = soup.find_all("a", href=True)
                # href is single-valued; cast only drops bs4's AttributeValueList union
                course_links = [link for link in all_links if "/courses/" in cast("str", link.get("href", ""))]

                if course_links:
                    # list invariance: list[Tag] -> list[dict | Tag] needs the cast; the
                    # consumer duck-types both element kinds anyway
                    course_elements = cast("list[dict[str, str] | Tag]", course_links[:20])
                    self.logger.debug(f"Found {len(course_elements)} course links via BeautifulSoup")

            self.logger.debug(f"Found {len(course_elements)} course elements on page {page_num}")

            # Extract course data from elements
            for i, element in enumerate(course_elements):
                self.logger.debug(f"Processing element {i + 1}/{len(course_elements)}")
                course_data = self._extract_course_from_element(element)
                if course_data:
                    courses.append(course_data)
                    self.logger.debug(f"Successfully extracted course: {course_data.get('title', 'No title')}")
                else:
                    self.logger.debug(f"Failed to extract course data from element {i + 1}")

            if the_wait_ran_out and not courses:
                # The page showed none of its course selectors in time, and it has no course to read either: the page could not be read, and its
                # HTML is the evidence of what the site answered. A page that gave its courses after the wait ran out was read, and keeps nothing (T-449).
                await self._keep_the_page(page, page_num)
            return courses

        except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
            # The class of the error, and what error_text keeps of its message: the call log of the browser names the address that was asked for (T-410)
            self.logger.error(f"Error extracting page {page_num}: {error_text(e)}")
            # The page could not be read, and gives no course: its HTML is the evidence of what the site answered (T-477)
            await self._keep_the_page(page, page_num)
            return []

    async def _keep_the_page(self, page: Any, page_num: int) -> None:
        """Keep the HTML of a page that could not be read, as evidence (T-477).

        Until T-477 the first page was written on every run, as ``debug_page_1_playwright.html``, with a line at INFO, and nothing read it.
        The file is written now only for a page that could not be read, and the next page that fails overwrites it. One line at WARNING
        names the page and the file by its path from the root of the project, never an address. When the HTML cannot be read or written,
        one line says so instead: the evidence never decides how the run ends.
        """
        try:
            (self.output_dir / KEPT_PAGE.name).write_text(await page.content(), encoding="utf-8")
        except Exception as e:  # broad by design: no run is worth the evidence, and the error of the browser names the address that was asked for (T-410)
            self.logger.warning(f"The HTML of page {page_num} could not be kept as evidence: {error_text(e)}")
            return
        self.logger.warning(f"Page {page_num} could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}")

    def _extract_course_from_element(self, element) -> dict | None:
        """Extract course information from a course element."""
        try:
            course_data = {}

            # Handle different element types
            if isinstance(element, dict) and element.get("type") == "playwright_element":
                # Playwright-extracted element
                course_data["url"] = self._build_full_url(element.get("href", ""))
                full_text = element.get("text", "").strip()
                course_data["title"] = full_text

                # Extract instructor from the full text
                if " by " in full_text:
                    parts = full_text.split(" by ")
                    if len(parts) > 1:
                        instructor_part = parts[1].split(" Libraries:")[0] if " Libraries:" in parts[1] else parts[1]
                        instructor_part = instructor_part.split(" Core Tech")[0]  # Remove category info
                        instructor_part = instructor_part.split(" Data ")[0]  # Remove data category
                        course_data["instructor"] = instructor_part.strip()

                self.logger.debug(f"Playwright element: {course_data['url'][:50]}, title: {course_data['title'][:50]}")

            elif hasattr(element, "get") and hasattr(element, "get_text"):
                # This is a BeautifulSoup element
                if element.name == "a" and element.get("href"):
                    # Direct link element
                    course_data["url"] = self._build_full_url(element.get("href"))
                    course_data["title"] = element.get_text(strip=True)
                    self.logger.debug(f"Direct link: {course_data['url'][:50]}, title: {course_data['title'][:50]}")
                else:
                    # Container element - find course link and title
                    link_element = element.find("a", href=lambda x: x and "/courses/" in str(x))
                    if link_element:
                        course_data["url"] = self._build_full_url(link_element.get("href"))

                    # Try to find title in headers or in the link text
                    title_element = element.find(["h1", "h2", "h3", "h4", "h5", "h6"])
                    if title_element:
                        course_data["title"] = title_element.get_text(strip=True)
                    elif link_element:
                        course_data["title"] = link_element.get_text(strip=True)

                # Extract additional metadata for BeautifulSoup elements
                if hasattr(element, "get_text"):
                    all_text = element.get_text()
                    text_parts = [part.strip() for part in all_text.split("\n") if part.strip()]

                    # Look for instructor info
                    for part in text_parts:
                        if any(keyword in part.lower() for keyword in ["by ", "instructor", "author"]):
                            course_data["instructor"] = part.replace("by ", "").replace("By ", "").strip()
                            break

                    # Look for duration
                    for part in text_parts:
                        if re.search(r"\d+h|\d+m|\d+ hours|\d+ minutes", part, re.I):
                            course_data["duration"] = part.strip()
                            break

                    # Look for level
                    for part in text_parts:
                        if any(level in part.lower() for level in ["beginner", "intermediate", "advanced"]):
                            course_data["level"] = part.strip()
                            break

            # Clean up title
            if course_data.get("title"):
                title = course_data["title"]
                # Remove "Course" prefix if present
                if title.startswith("Course "):
                    title = title[7:]

                # Try to extract just the course name (everything before "by" or "Libraries:")
                if " by " in title:
                    title = title.split(" by ")[0]
                elif " Libraries:" in title:
                    title = title.split(" Libraries:")[0]

                # Clean up whitespace
                course_data["title"] = " ".join(title.split()).strip()

            # Basic validation
            if not course_data.get("title") or not course_data.get("url"):
                self.logger.debug(f"Missing title or URL: title={course_data.get('title')}, url={course_data.get('url')}")
                return None

            # Skip if title is too short or seems invalid
            if len(course_data["title"]) < 3:
                self.logger.debug(f"Title too short: '{course_data['title']}'")
                return None

            # Extract course ID from URL
            if course_data.get("url"):
                course_id_match = re.search(r"/courses/([^/?]+)", course_data["url"])
                if course_id_match:
                    course_data["course_id"] = course_id_match.group(1)

            # Set provider and timestamp
            course_data["provider"] = "Pluralsight"
            # A stamp of ours, written with its zone (T-409); the model reads it into the clock of the models
            course_data["scraped_at"] = utc_stamp(utc_now())

            return course_data

        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            self.logger.warning(f"Error extracting course from element: {error_text(e)}")
            return None

    def _build_full_url(self, relative_url: str) -> str:
        """Build full URL from relative URL."""
        if relative_url.startswith("http"):
            return relative_url
        if relative_url.startswith("/"):
            return f"{self.base_url}{relative_url}"
        return f"{self.base_url}/{relative_url}"

    def transform(self, data: list[dict]) -> list[PluralsightCourseModel]:
        """Transform extracted data into PluralsightCourseModel objects."""
        transformed = []

        for item in data:
            try:
                # Clean and validate data
                if not item.get("title") or not item.get("url"):
                    continue

                # Ensure URL is properly formatted
                if not item["url"].startswith(("http://", "https://")):
                    item["url"] = f"https://{item['url']}"

                # Parse published date if available
                if item.get("published_date"):
                    try:
                        if isinstance(item["published_date"], str):
                            item["published_date"] = datetime.fromisoformat(item["published_date"].replace("Z", "+00:00"))
                    except (ValueError, TypeError):
                        item["published_date"] = None

                # Create model instance
                course = PluralsightCourseModel(**item)
                transformed.append(course)

            except (ValueError, TypeError, KeyError, AttributeError) as e:
                self.logger.warning(f"Error transforming course data: {error_text(e)}")
                self.metrics.records_failed += 1
                continue

        self.logger.info(f"Transformed {len(transformed)} courses")
        return transformed

    def _load_existing_courses(self) -> list[dict[str, Any]]:
        """The courses of the file of the run before, whole, or the run ends with its error before anything is written (T-496).

        The file is missing only before the first run that loads: the answer is then an empty list. A file that is there and cannot
        be read whole raises ``ETLError``. Until 2026-12-09 a line of warning answered an empty list, and ``load()`` went on to
        write the file with the courses of this run alone: every course of the runs before was lost, and the run ended well.

        Raises:
            ETLError: The file of the run before is there and cannot be read whole.
        """
        return read_previous(self.output_dir / "pluralsight_courses.json", what="list of courses", shape=list, each=dict, logger=self.logger, etl_name=self.name, phase="load") or []

    def load(self, data: list[PluralsightCourseModel]) -> None:
        """Load transformed data to JSON file, merged with the courses of the run before.

        Raises:
            ETLError: The file of the run before is there and cannot be read whole. Nothing is written then (T-496).
        """
        if not data:
            self.logger.warning("No courses to save")
            return

        # Convert to dictionaries for JSON serialization
        courses_data = [course.model_dump() for course in data]

        # The file of the run before is read whole before anything is written (T-496)
        output_file = self.output_dir / "pluralsight_courses.json"
        existing_courses = self._load_existing_courses()
        self.logger.info(f"Loaded {len(existing_courses)} existing courses")

        # Combine and deduplicate by URL (keep newer scraped_at). The stamps are compared as instants, through the one date reader:
        # as text, 10:00:00Z was more than 10:00:00.25+00:00, and it is a quarter of a second earlier.
        all_courses = existing_courses + courses_data
        unique_courses: dict[str, dict[str, Any]] = {}

        for course in all_courses:
            url = course.get("url")
            if url and (url not in unique_courses or sortable_date(course.get("scraped_at")) > sortable_date(unique_courses[url].get("scraped_at"))):
                unique_courses[url] = course

        final_courses = list(unique_courses.values())

        # Sort by scraped_at descending (newest first)
        # Every stamp is read as an instant, whatever way the file says it
        final_courses.sort(key=lambda x: sortable_date(x.get("scraped_at")), reverse=True)

        # Save to JSON
        try:
            write_json_whole(output_file, final_courses, default=str)

            self.logger.info(f"Saved {len(final_courses)} unique courses to {output_file}")

            # Also save to CSV for easier viewing
            csv_file = self.output_dir / "pluralsight_courses.csv"
            try:
                import pandas as pd

                df = pd.DataFrame(final_courses)
                # Drop description to avoid CSV formatting issues
                if "description" in df.columns:
                    df = df.drop(columns=["description"])
                df.to_csv(csv_file, index=False)
                self.logger.info(f"Also saved courses to CSV: {csv_file}")
            except ImportError:
                self.logger.info("Pandas not available, skipping CSV export")
            except Exception as e:  # broad by design: pandas DataFrame/CSV serialization of scraped data
                self.logger.warning(f"Could not save to CSV: {error_text(e)}")

        except Exception as e:  # broad by design: whole save function incl. json + pandas
            self.logger.error(f"Error saving courses: {error_text(e)}")
            raise


def main():
    """Main function to run the Pluralsight ETL."""
    etl = PluralsightETL(max_pages=3)  # Start with fewer pages for testing
    metrics = etl.run()

    etl.logger.info(f"ETL completed. Extracted: {metrics.records_extracted}, Transformed: {metrics.records_transformed}, Loaded: {metrics.records_loaded}")


if __name__ == "__main__":
    main()
