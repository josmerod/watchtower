"""ETL pipeline for fetching Udemy courses from a Google Spreadsheet."""

from datetime import datetime
from typing import Any, cast

import pandas as pd
from pydantic import ValidationError

from src.etl.base import BaseETL
from src.models.course import CourseModel
from src.utils.datetime_utils import utc_now, utc_stamp
from src.utils.file_system import write_json_whole


class UdemySpreadsheetETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """Fetches Udemy courses from a specific public Google Spreadsheet CSV."""

    def __init__(self):
        super().__init__(name="udemy")
        self.csv_url = "https://docs.google.com/spreadsheets/d/1AZ3pw48rDAHZM3C_5S-GkKS7t8dkX9PiGLy39VAYe2U/export?format=csv&gid=2134015255"

    def extract(self) -> list[dict[str, Any]]:
        """Download and parse the CSV from Google Sheets.

        A request that fails propagates, and ``run()`` fails the run with it. Caught here and turned into an empty
        list, it counted as an empty run, and only the third in a row failed. An empty body is read as an empty
        answer, as it was before.
        """
        self.logger.info(f"Downloading Udemy courses from {self.csv_url}")
        try:
            df = pd.read_csv(self.csv_url)
        except pd.errors.EmptyDataError:
            self.logger.info("The spreadsheet exports an empty body: no rows.")
            return []
        # Create a list of dicts. Fill na with empty string or None.
        df = df.where(pd.notna(df), None)
        records = cast("list[dict[str, Any]]", df.to_dict(orient="records"))  # a CSV's columns are str
        self.logger.info(f"Extracted {len(records)} records.")
        return records

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Transform spreadsheet rows to CourseModel structures."""
        self.logger.info("Transforming Udemy spreadsheet data")
        transformed = []

        for row in data:
            course_id = row.get("Course ID")
            title = row.get("Course Title")
            date_added = row.get("Date Added")
            lang = row.get("Collection Language")
            category = row.get("Category")
            subcategory = row.get("Subcategory")

            if not title:
                # self.metrics.records_failed += 1 (handled by BaseETL counting transformed len)
                continue

            # Construct a basic udemy search or course URL if missing
            url = f"https://www.udemy.com/course/{course_id}/" if course_id else f"https://www.udemy.com/courses/search/?q={title}"

            # Parse date if possible
            scraped_at = utc_now()
            dated_by_the_sheet = False  # the sheet states a day: it is the source's date, not our clock
            if date_added:
                try:
                    scraped_at = datetime.strptime(str(date_added).strip(), "%Y-%m-%d")
                    dated_by_the_sheet = True
                except ValueError:
                    try:
                        scraped_at = datetime.strptime(str(date_added).strip(), "%m/%d/%Y")
                        dated_by_the_sheet = True
                    except ValueError:
                        pass  # keep utc_now()

            try:
                # Use CourseModel to validate
                course = CourseModel(
                    title=str(title).strip(),
                    url=url,
                    provider="Udemy",
                    language=str(lang).strip() if lang else "Unknown",
                    category=str(category).strip() if category else "Other",
                    subcategory=str(subcategory).strip() if subcategory else "Other",
                    scraped_at=scraped_at,
                    published_date=scraped_at,  # Map date_added to published as well
                    is_free=False,  # By default, assumed mostly paid or unknown based on sheet
                )

                # Dashboard specifically expects this dictionary
                course_dict = course.model_dump()
                # ``scraped_at`` is typed ``Stamp``: the dump already holds its text, with its zone (T-409).
                if course.published_date:
                    # The day the sheet states is the source's date, written as it came; with no day from the sheet the value is our clock, and it names its zone
                    course_dict["published_date"] = course.published_date.isoformat() if dated_by_the_sheet else utc_stamp(course.published_date)

                transformed.append(course_dict)
            except ValidationError as e:
                self.logger.error(f"Validation error for {title}: {e}")
                self.metrics.records_failed += 1

        self.logger.info(f"Transformed {len(transformed)} valid courses.")
        return transformed

    def load(self, data: list[dict[str, Any]]) -> None:
        """Save the transformed data to data/udemy/udemy_courses.json"""
        if not data:
            self.logger.warning("No data to save.")
            return

        # Dashboard expects udemy_courses.json in data/udemy/
        # The base dir path is self.output_dir which is data/udemy/output
        # Actually the frontend looks for get_data_path("udemy", "udemy_courses.json")
        # which points to data/udemy/udemy_courses.json (parent of output_dir)
        custom_path = self.data_dir / "udemy_courses.json"

        try:
            write_json_whole(custom_path, data, default=str)
            self.logger.info(f"Saved specific dashboard file: {custom_path}")
        except Exception as e:
            self.logger.error(f"Failed to save dashboard file {custom_path}: {e}")
            raise

        # Also save a timestamped / latest in output_dir for archiving/tracking
        latest_file = self.output_dir / "latest.json"
        try:
            write_json_whole(latest_file, data, default=str)
        except Exception as e:  # an archive no reader opens: the dashboard file is whole already, so the run goes on and says it
            self.logger.warning(f"The archive latest.json was not written ({type(e).__name__})")


if __name__ == "__main__":
    etl = UdemySpreadsheetETL()
    etl.run()
