"""ETL module for collecting active "General" threads from selected 4chan boards.

This ETL fetches each board's catalog via the official 4chan JSON API, filters
threads whose OP (subject or comment) contains the word "General" (case-
insensitive), and stores a consolidated list in the Watchtower data directory.

The boards go into one file. A board whose catalog could not be read, or
that answers with no thread at all, costs that board alone: the file of the
run keeps the threads it had in the previous ``latest.json``, as they are
there and in its place among the boards, and a warning says how many were kept
and which board it was, or that the previous file held none of it (T-519). A
catalog that answers threads and none of them is a *General* is no board that
gave nothing: nothing is kept for it, and its threads go out of the file when
its catalog no longer lists them, as always. A run where no board gave a
thread is an empty run, as before.

Output files (one dated and one `latest.json`) are written to
`data/4chan_generals/output/` for the dashboard's 4chan Generals tab.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

from src.etl.base import SimpleETL
from src.etl.news._feed import each_feed_in_its_place, kept_of_missing_feeds
from src.exceptions.base import error_text
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger

# Filter out BeautifulSoup warnings for URL-like content
warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

# Canonical board list + descriptions. The dashboard tab imports these so a
# board is added/removed in exactly one place.
DEFAULT_BOARDS: dict[str, str] = {
    "g": "Technology - hardware, software, programming",
    "vg": "Video Games Generals - per-game general threads",
    "t": "Torrents/Technology - file sharing and tech",
    "pol": "Politically Incorrect - news and politics",
    "biz": "Business & Finance - markets, crypto, entrepreneurship",
    "sci": "Science & Math - research and study",
    "tv": "Television & Film - shows and movies",
    "fit": "Fitness - training and health",
    "mu": "Music - artists, genres, production",
    "v": "Video Games - gaming discussion",
    "k": "Weapons - firearms and militaria",
    "o": "Auto - cars and motorcycles",
    "diy": "Do It Yourself - home improvement, maker projects",
    "his": "History & Humanities - historical discussion",
    "int": "International - country/culture generals",
}


class FourChanGeneralsETL(SimpleETL):
    """ETL for 4chan *General* threads."""

    CATALOG_URL = "https://a.4cdn.org/{board}/catalog.json"
    LATEST_FILE = "latest.json"
    # How the warning of a board that gave nothing ends, by the way it gave nothing (T-519).
    COULD_NOT_BE_READ = "the catalog could not be read in this run"
    GAVE_NO_THREAD = "the catalog gave no thread in this run"

    def __init__(self, boards: list[str] | None = None, **kwargs: Any):
        self.boards = boards or list(DEFAULT_BOARDS.keys())
        super().__init__(name="4chan_generals", **kwargs)
        # The logger names the path of this module, not the instance (T-472)
        self.logger = get_logger("src.etl.fourchan.fourchan_generals_etl")
        self._missing: dict[str, str] = {}  # what ``extract`` writes down: the boards whose catalog could not be read or brought no thread (T-519)

    # ------------------------------------------------------------------
    # Extract
    # ------------------------------------------------------------------
    def extract(self) -> list[dict[str, Any]]:
        """Retrieve raw thread data from each board's catalog.

        A board whose catalog could not be read, or that answers with no thread at all, goes into ``_missing`` with the words
        that end its warning: ``load`` keeps from the previous file the threads it had there (T-519). A catalog with threads
        and no *General* among them is read like any other: the transform decides what is kept of it.
        """
        self.logger.info("Extracting catalog data from 4chan API …")
        extracted: list[dict[str, Any]] = []
        failed = 0
        self._missing = {}  # asked again by the class after a failed attempt, the stage writes the attempt down alone

        for board in self.boards:
            url = self.CATALOG_URL.format(board=board)
            try:
                resp = requests.get(url, timeout=15)
                resp.raise_for_status()
                pages = resp.json()
            except Exception as exc:  # Broad catch -> logged & continue
                # The board is named, never the address of its catalog: an address may carry a credential (T-410)
                self.logger.error(f"Failed to fetch /{board}/: {error_text(exc)}")
                failed += 1
                self._missing[board] = self.COULD_NOT_BE_READ
                continue

            before = len(extracted)  # a catalog that brings no thread at all gave nothing, like a feed that answers with no entry (T-519)
            for page in pages:
                for thread in page.get("threads", []):
                    # Attach board identifier early - useful downstream
                    thread["board"] = board
                    extracted.append(thread)
            if len(extracted) == before:
                self._missing[board] = self.GAVE_NO_THREAD

        # Every catalog failed: a failed run for BaseETL.run(), not the empty one an empty list would make of it (T-214)
        if self.boards and failed == len(self.boards):
            raise RuntimeError(f"4chan Generals ETL read nothing: none of the {len(self.boards)} catalogs asked could be read; nothing was saved and the previous file is kept")

        return extracted

    # ------------------------------------------------------------------
    # Transform
    # ------------------------------------------------------------------
    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Filter *General* threads and clean up fields."""
        if not data:
            self.logger.warning("No data extracted – skipping transform phase.")
            return []

        transformed: list[dict[str, Any]] = []
        general_pattern = re.compile(r"\bgeneral\b", re.IGNORECASE)

        for item in data:
            combined_text = f"{item.get('sub', '')} {item.get('com', '')}"
            if not general_pattern.search(combined_text):
                continue  # Not a *General* thread

            board = item["board"]
            thread_id = item.get("no")
            if not thread_id:
                continue  # safety guard

            # Convert HTML comment to plain-text
            comment_html = item.get("com", "")
            comment_text = BeautifulSoup(comment_html, "html.parser").get_text(" ", strip=True) if comment_html else ""

            transformed.append(
                {
                    "board": board,
                    "thread_id": thread_id,
                    "subject": item.get("sub", ""),
                    "comment": comment_text,
                    "timestamp": item.get("time"),
                    "last_modified": item.get("last_modified"),
                    "replies": item.get("replies"),
                    "images": item.get("images"),
                    "url": f"https://boards.4chan.org/{board}/thread/{thread_id}",
                }
            )

        return transformed

    # ------------------------------------------------------------------
    # Load
    # ------------------------------------------------------------------
    def load(self, data: list[dict[str, Any]]) -> None:
        """Persist results to JSON - dated and latest pointers, with the threads of the boards that gave none kept (T-519)."""
        if not data:
            self.logger.info("No *General* threads detected – nothing to load.")
            return

        data = self._keep_missing_boards(data)  # what was read alone decides how the run ends: a kept thread never saves an empty run

        # Call parent loader to persist time-stamped snapshot
        super().load(data)

        # Overwrite/update `latest.json` for quick access by Streamlit
        latest_path: Path = self.output_dir / self.LATEST_FILE
        write_json_whole(latest_path, data, default=str)
        self.logger.info(f"Latest snapshot saved to {latest_path}")

    def _keep_missing_boards(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The threads of the run with those of the boards that gave nothing, kept from the previous ``latest.json`` (T-519).

        A board whose catalog could not be read, or that answered with no thread at all, took its threads out of the file
        until its catalog gave some again, and the run ended well. Each board of ``_missing`` now gives the threads it has in
        the previous ``latest.json``, as they are there, in its place: the file goes by board, in the order of ``boards``, as
        every run. A catalog that answers threads and none of them is a *General* keeps nothing: its threads went out of the
        catalog, and they go out of the file. One warning per board names it and says how many were kept, or that the
        previous file held none of them (T-438). A previous file that is there and cannot be read whole ends the load with
        ``ETLError`` before anything is written (T-496), and the class ends the run with it. The previous file is not read
        while no board is missing. ``run()`` calls ``load`` only with threads: no kept thread saves an empty run. The
        reading and the warnings are those of the helper of ``src.etl.news._feed``.

        Args:
            data: The threads of the run, transformed.

        Returns:
            ``data`` with the kept ones, each board in its place.

        Raises:
            ETLError: The previous file is there and cannot be read whole.
        """
        if not self._missing:
            return data
        kept = kept_of_missing_feeds(self._missing, self.output_dir / self.LATEST_FILE, by="board", record="thread", records="threads", logger=self.logger, etl_name=self.name, phase="load")
        return each_feed_in_its_place(data, kept, self.boards, "board")


if __name__ == "__main__":
    """Run the 4chan Generals ETL."""
    etl = FourChanGeneralsETL()
    try:
        metrics = etl.run()
        etl.logger.info(f"ETL completed successfully. Processed {metrics.records_extracted} records.")
    except Exception as e:
        etl.logger.error(f"ETL failed with error: {error_text(e)}")
        raise
