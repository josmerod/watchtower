"""ETL for extracting the latest courses from Pluralsight.

What the reading reads (T-511): the search layer of the catalog itself. Until 2026-12-09 the reading drove a browser over the catalog
page ``/browse?sort=new&page=N`` and waited for its course links; on the catalog of that day the page answers no course link at all
(measured in production and from here: some two hundred anchors of marketing, none under ``/courses/``, and the courses' links only
as seven unrendered ``href="/${hit.url}"`` templates), and no link renders for a headless browser in thirty seconds of polling: the
catalog moved its course links client-side, into the search layer its own page renders its grid from. The static HTML of the page
names that layer: one index of the catalog, with one replica per sort, ``prod_pluralsight_pages_sortdate_desc`` for the newest
first, as the page's own ``?sort=new`` shows it. The reading asks the layer for the page's own query with the plain client — the
replica, the page's own filter of the four kinds of content of the catalog, twenty hits a page, the page counted as the page counts
it, from zero — and keeps the hits whose path is a course's, as the reading of the pages kept the links under ``/courses/`` and
nothing else.

What an ask carries (T-492's successor): one budget, of thirty seconds, measured from the layer's own answers — it answered in about
half a second — and no pause before the first ask. The pause of courtesy is made between two pages, as before.

What the reading keeps (T-477): nothing. A page whose ask or whose answer failed keeps nothing, because an ask of the layer has no
page to keep: until 2026-12-09 the HTML of a page that could not be read was kept as evidence under
``data/pluralsight_courses/output/debug_page_failed_playwright.html``, and the last page that failed still keeps there what it said
that day. What a page costs is said at ERROR, by the class of what failed — the message of the client names the address that was
asked for, and the query of the layer carries the site's public search key, so no line quotes it — and the next page is asked. What
is said per page and per hit goes out at DEBUG; the page number of each ask and the count of the run stay at INFO.
"""

import random
import re
import time
from datetime import datetime
from typing import Any

import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.base import BaseETL
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.models.course import PluralsightCourseModel
from src.utils.datetime_utils import sortable_date, utc_now, utc_stamp
from src.utils.file_system import write_json_whole

# The search layer the catalog renders its grid from (T-511): the static HTML of the page names the application, the index and one
# replica per sort, and it is the replica of the newest first that the page's own ``?sort=new`` shows. The search key is the site's
# public one, the same every visitor's browser builds its own asks with (it answers for search alone).
SEARCH_HOST = "https://kc0zleg4tr-dsn.algolia.net"
ALGOLIA_APPLICATION_ID = "KC0ZLEG4TR"
SEARCH_KEY = "f56f846caa0755a0efe616c4cec624aa"  # The site's public search-only key, as its own page carries it in the HTML and in every ask of its visitors # pragma: allowlist secret
ALGOLIA_AGENT = "Watchtower"  # what this reading calls itself in the asks, as the layer's protocol asks the client to say
SEARCH_INDEX = "prod_pluralsight_pages_sortdate_desc"
SEARCH_FILTER = 'pageType:COURSE OR pageType:LAB OR pageType:"LEARNING PATH" OR pageType:"CERTIFICATION PATH"'  # the page's own filter: the four kinds of content its grid holds
HITS_PER_PAGE = 20  # what the page itself asks of the layer, a page of its grid

# What the reading asks the layer to say of every hit: the fields the record of a course is built from (T-511)
HIT_FIELDS = ["title", "path", "pageType", "sortDate", "learnAuthors", "learnDuration", "learnLevel"]

# The budget of one ask of the layer (T-492's successor): the layer answered in about half a second in the reading of 2026-12-09,
# and the navigation of the old reading allowed a page a minute. One ask may take thirty seconds.
ASK_TIMEOUT_S = 30

COURSE_PATH = "/courses/"  # what the reading keeps of a page's hits: the courses (the paths, labs and certifications of the filter are not read)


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

    def extract(self) -> list[dict]:
        """Extract course data from the search layer of the catalog, one page of the newest at a time.

        A page whose ask or whose answer fails costs that page alone (T-477): one line at ERROR says the class of what
        failed, and the next page is asked. A run that could not read any page answers an empty list, as an empty run
        always did.
        """
        courses: list[dict] = []

        for page_num in range(1, self.max_pages + 1):
            self.logger.debug(f"Extracting from page {page_num}")

            try:
                hits = self._ask_for_hits(page_num)
                courses.extend(self._courses_from(hits, page_num))

                # Rate limiting, between two pages and after none (T-492's successor: no pause before the first ask)
                if page_num < self.max_pages:
                    time.sleep(random.uniform(2, 4))

            except Exception as e:  # broad by design: a page of an external search layer (unpredictable answers and shapes)
                # The class of the error, and what error_text keeps of its message: the message of the client names the address that was
                # asked for, and the query of the layer carries the site's public search key (T-410)
                self.logger.error(f"Error extracting page {page_num}: {error_text(e)}")
                continue

        self.logger.info(f"Extracted {len(courses)} courses total")
        return courses

    def _ask_for_hits(self, page_num: int) -> list[dict]:
        """One page of the catalog, as its search layer answers the page's own query (T-511).

        The ask is the one the page of the catalog builds for ``?sort=new&page=N``, with the plain client: the replica
        of the index that holds the newest first, the page's own filter of its four kinds of content, twenty hits, and
        the page counted as the layer counts it, from zero. The query of the address carries the site's public search
        key, as every ask of every visitor's browser carries it, and one ask may take the budget of ``ASK_TIMEOUT_S``.

        Args:
            page_num: The number of the page, as this reading counts the pages, from one.

        Returns:
            The hits of the page, in the order the layer answered them.

        Raises:
            requests.RequestException: The ask failed, or the status of the answer is no answer of the layer.
            ValueError: The answer is no JSON, or holds no results under the one index asked for.
        """
        self.logger.info(f"Asking the search layer for page {page_num}")
        answer = requests.post(
            f"{SEARCH_HOST}/1/indexes/*/queries",
            params={"x-algolia-application-id": ALGOLIA_APPLICATION_ID, "x-algolia-api-key": SEARCH_KEY, "x-algolia-agent": ALGOLIA_AGENT},
            json={"requests": [self._the_page_query(page_num)]},
            headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT, "Content-Type": "text/plain"},
            timeout=ASK_TIMEOUT_S,
        )
        answer.raise_for_status()
        results = answer.json().get("results") or []
        if not results:
            raise ValueError(f"the answer of page {page_num} holds no results")
        hits = results[0].get("hits") or []
        self.logger.debug(f"Found {len(hits)} hits on page {page_num}")
        return list(hits)

    def _the_page_query(self, page_num: int) -> dict[str, Any]:
        """The query of one page, as the page of the catalog builds it for ``?sort=new&page=N`` (T-511)."""
        return {
            "indexName": SEARCH_INDEX,
            "attributesToRetrieve": list(HIT_FIELDS),
            "filters": SEARCH_FILTER,
            "hitsPerPage": HITS_PER_PAGE,
            "page": page_num - 1,
            "query": "",
        }

    def _courses_from(self, hits: list[dict], page_num: int) -> list[dict]:
        """The courses of one page's hits, read one by one (T-511).

        The filter of the ask is the page's own, and it answers the four kinds of content of the catalog: a hit whose
        path is no course's gives no course, and a hit whose fields raise out of the reading of the course costs itself
        alone, said at DEBUG by the class, as an element that failed always did.

        Args:
            hits: The hits of the page, as the layer answered them.
            page_num: The number of the page, as this reading counts the pages, from one.

        Returns:
            The raw courses of the page, in the order of its hits.
        """
        courses: list[dict] = []

        for i, hit in enumerate(hits):
            try:
                course = self._course_from_hit(hit)
            except Exception as e:  # broad by design: a hit of an external search layer (unpredictable shapes)
                self.logger.debug(f"Error reading hit {i + 1} of page {page_num}: {error_text(e)}")
                continue
            if course:
                courses.append(course)
                self.logger.debug(f"Successfully extracted course: {course.get('title', 'No title')}")
            else:
                self.logger.debug(f"Failed to extract course data from hit {i + 1}")

        self.logger.debug(f"Found {len(courses)} courses on page {page_num}")
        return courses

    def _course_from_hit(self, hit: dict) -> dict | None:
        """Extract course information from one hit of the search layer (T-511).

        The hit spells the fields the record keeps: the path of the course for its URL, its title, its authors for the
        instructor, its duration and its level as the layer spells them. The reading keeps the courses alone, as the
        reading of the pages kept the links under ``/courses/`` and nothing else.

        Args:
            hit: The hit of the layer, as the answer of a page holds it.

        Returns:
            The raw course, with the provider and the stamp of this reading, or None when the hit is no course's or
            holds no course to read.
        """
        try:
            path = str(hit.get("path") or "")
            if COURSE_PATH not in path:
                return None

            title = " ".join(str(hit.get("title") or "").split())
            if not title:
                self.logger.debug("Missing title or URL in hit")
                return None
            if len(title) < 3:
                self.logger.debug(f"Title too short: '{title}'")
                return None

            course_data: dict[str, Any] = {
                "title": title,
                "url": self._build_full_url(path),
                "provider": "Pluralsight",
                # A stamp of ours, written with its zone (T-409); the model reads it into the clock of the models
                "scraped_at": utc_stamp(utc_now()),
            }

            authors = hit.get("learnAuthors") or []
            instructor = ", ".join(str(author) for author in authors).strip()
            if instructor:
                course_data["instructor"] = instructor
            duration = str(hit.get("learnDuration") or "").strip()
            if duration:
                course_data["duration"] = duration
            level = str(hit.get("learnLevel") or "").strip()
            if level:
                course_data["level"] = level

            # Extract course ID from URL
            course_id_match = re.search(r"/courses/([^/?]+)", course_data["url"])
            if course_id_match:
                course_data["course_id"] = course_id_match.group(1)

            return course_data

        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            self.logger.warning(f"Error extracting course from hit: {error_text(e)}")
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
