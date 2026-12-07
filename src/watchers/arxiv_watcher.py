"""ArXiv Watcher for monitoring new research papers.

This module provides the `ArxivWatcher` class, which periodically checks
ArXiv for new papers in specified AI/ML and computer science categories.
It extracts paper metadata and saves information about new or updated papers.

It keeps the terms of the legacy API (https://info.arxiv.org/help/api/tou, T-336): no more than one request
every three seconds and a single connection at a time, the run going through one session that says who the
client is (``ARXIV_API_USER_AGENT``). The pace is kept between every two requests of the run, a failed one
and its retry included; until 2026-12-02 the session was a new one per request, under a browser's name, and
retried a 429 at once.
"""

import json
import os
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import feedparser
import requests
from requests.adapters import HTTPAdapter

from src.constants.etl import ARXIV_API_USER_AGENT
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.watchers.base_watcher import BaseWatcher


class ArxivWatcher(BaseWatcher):
    """Watcher for ArXiv papers related to AI/ML, Programming, Cloud Architecture, and Enterprise Architecture.

    This watcher monitors ArXiv for new papers in AI/ML categories and related computer science
    domains including programming languages, software engineering, distributed computing,
    networking, and systems architecture.
    """

    # ArXiv API URL with AI/ML categories
    ARXIV_API_BASE = "https://export.arxiv.org/api/query"

    # AI, ML, Programming, Cloud Architecture, and Enterprise Architecture related categories
    # AI, ML, Programming, Cloud Architecture, and Enterprise Architecture related categories
    # NOTE: Reduced list to avoid ArXiv API Internal Error (Query too complex)
    AI_ML_CATEGORIES = [
        # Core AI/ML Categories
        "cs.AI",  # Artificial Intelligence
        "cs.LG",  # Machine Learning
        "cs.CL",  # Computation and Language (NLP)
        "cs.CV",  # Computer Vision
        "cs.NE",  # Neural and Evolutionary Computing
        "stat.ML",  # Statistics - Machine Learning
        # Key Engineering
        "cs.SE",  # Software Engineering
        "cs.PL",  # Programming Languages
        "cs.DC",  # Distributed Computing (Important for Cloud)
    ]

    # Secondary category groups fetched with SEPARATE queries. The dashboard
    # splits papers into per-category files (robotics, security, quantum, data
    # engineering...) but a single mega-query returns "Query too complex" on
    # the ArXiv API, so these were historically under-fed. Each group is
    # capped to keep the run bounded.
    EXTRA_QUERY_GROUPS: list[list[str]] = [
        ["cs.RO"],  # Robotics
        ["cs.CR", "cs.CY"],  # Security & Privacy
        ["cs.AR", "cs.OS"],  # Systems & Cloud
        ["quant-ph"],  # Quantum Computing
        ["cs.DB", "cs.DS", "cs.IR"],  # Data Engineering
        # In the main query too, but cs.LG takes most of its hundred papers: on 2026-12-06 one paper of the 571 of a run
        # carried cs.NE, the file of the category held that one, and the freshness watcher saw it go stale a week later.
        # Asked on its own it brings its hundred, like the other groups.
        ["cs.NE"],  # Neural and Evolutionary Computing
    ]
    EXTRA_GROUP_MAX_RESULTS = 100

    # The terms of the API: one request every three seconds at most, a single connection at a time. A 429 or a 5xx
    # gets two more tries, each after the interval; a Retry-After longer than it is honoured.
    REQUEST_INTERVAL_SECONDS = 3.0
    REQUEST_TIMEOUT_SECONDS = 30
    REQUEST_ATTEMPTS = 3

    def __init__(
        self,
        name: str = "arxiv",
        check_interval: int = 86400,  # Default: check once per day
        max_results: int = 50,
        days_back: int = 7,
    ):
        """Initialize the ArXiv watcher.

        Args:
            name (str): Unique name for this watcher
            check_interval (int): Time in seconds between checks (default: 1 day)
            max_results (int): Maximum number of papers to retrieve per check
            days_back (int): Number of days back to search for papers
        """
        # Construct the API URL with search parameters
        categories = " OR ".join(self.AI_ML_CATEGORIES)

        # Build the complete search URL
        # We must encode the query parameters to avoid 400 Bad Request

        # Format: cat:(A OR B)
        # Note: We removed submittedDate filter as it caused 500 errors.
        raw_query = f"cat:({categories})"
        encoded_query = quote(raw_query)

        self.api_url = f"{self.ARXIV_API_BASE}?search_query={encoded_query}&sortBy=submittedDate&sortOrder=descending&max_results={max_results}"

        self.max_results = max_results
        self.days_back = days_back

        # Initialize the base watcher
        super().__init__(name, self.api_url, check_interval)

        # Why the last check was skipped, or None when it ran. The ETL reads it before it trusts
        # latest_papers.json: after a skipped check that file still holds the previous papers.
        self.last_check_skipped: str | None = None

        # One session for a run and the moment of its last request: the pace of the API is kept from it.
        self.session: requests.Session | None = None
        self._last_request_at = 0.0

    def _open_session(self) -> requests.Session:
        """The session of a run: the proxy of the shared one, the client's own name, and no retry of its own.

        The shared session retries a 429 at once, before any wait: on this API that is a burst against its
        limit. The pace lives in ``_get``, which keeps it between a failed request and its retry.
        """
        session = self.proxy_manager.get_session()
        session.headers["User-Agent"] = ARXIV_API_USER_AGENT
        adapter = HTTPAdapter(max_retries=0)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def _wait_turn(self) -> None:
        """Sleep what is left of the interval since the previous request of the run; the first one goes at once."""
        wait = self.REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)

    def _get(self, url: str) -> requests.Response:
        """One page of the API, under its terms.

        A 429 or a 5xx gets two more tries, and a ``Retry-After`` longer than the interval is honoured. Any
        other 4xx is a refusal and raises at once; a network error gets the same two tries. Every request of
        the run, these included, goes through ``_wait_turn``.
        """
        if self.session is None:
            self.session = self._open_session()
        failure: Exception | None = None
        refused: requests.Response | None = None
        for attempt in range(1, self.REQUEST_ATTEMPTS + 1):
            self._wait_turn()
            try:
                response = self.session.get(url, timeout=self.REQUEST_TIMEOUT_SECONDS)
            except requests.HTTPError:
                raise  # a refusal the session raised itself: never tried again
            except requests.RequestException as exc:
                self._last_request_at = time.monotonic()
                failure = exc
                self.logger.warning(f"Attempt {attempt}/{self.REQUEST_ATTEMPTS} failed for the arXiv API: {error_text(exc)}")
                continue
            self._last_request_at = time.monotonic()
            if response.status_code == 429 or response.status_code >= 500:
                refused = response
                retry_after = str(response.headers.get("Retry-After", "")).strip()
                longer = float(retry_after) - self.REQUEST_INTERVAL_SECONDS if retry_after.isdigit() else 0.0
                if longer > 0:
                    self._last_request_at += longer  # the next request waits the interval, or what the API asked
                self.logger.warning(f"Attempt {attempt}/{self.REQUEST_ATTEMPTS} got HTTP {response.status_code} from the arXiv API")
                continue
            response.raise_for_status()
            return response
        if refused is not None:
            refused.raise_for_status()
        raise failure if failure is not None else ETLError(f"The arXiv API gave no answer for {url}")

    def extract_value(self, xml_content: str) -> list[dict[str, Any]]:
        """Extract papers from the ArXiv API response.

        Args:
            xml_content (str): XML response from ArXiv API

        Returns:
            List[Dict[str, Any]]: List of papers with their metadata
        """
        self.logger.info("Parsing ArXiv API response")
        feed = feedparser.parse(xml_content)

        papers = []
        for entry in feed.entries:
            # Extract authors
            authors = [author.name for author in entry.authors]

            # Extract categories
            categories = [tag.term for tag in entry.tags] if hasattr(entry, "tags") else []

            # Create paper entry
            paper = {
                "id": entry.id.split("/")[-1],
                "title": entry.title,
                "authors": authors,
                "categories": categories,
                "summary": entry.summary,
                "published": entry.published,
                "updated": entry.updated,
                "link": entry.link,
                "pdf_url": next(
                    (link.href for link in entry.links if link.rel == "alternate" and link.type == "application/pdf"),
                    None,
                ),
            }

            papers.append(paper)

        self.logger.info(f"Found {len(papers)} papers")
        return papers

    def check(self) -> None:
        """Check for new/updated papers using the multi-group fetch.

        Overrides BaseWatcher.check so the run covers EXTRA_QUERY_GROUPS too
        (fetch_page/extract_value only handle a single XML document).

        A fetch that fails, or that comes back empty while the state holds papers, is not a
        check: the previous state stays and nothing is recorded. Read as "no papers", it emptied
        the state, and every paper would have been new at the next good fetch (2026-12-02: three
        empty ``papers_changed`` events while the API answered 403). ``last_check_skipped`` says why.

        A state that holds nothing (the first check, or a first fetch that saw no paper) is filled
        without an event: there is nothing to compare the papers against, so none of them is new.
        """
        try:
            current_papers = self.fetch_and_extract_all()
        except Exception as e:
            # The ETL writes this text into its own ERROR line: the message of a request error repeats the whole address of the
            # page, key included, so it is said as ``error_text`` keeps it (T-479). The class stays, the status when it carries one.
            self.last_check_skipped = f"the fetch failed: {error_text(e)}"
            self.logger.error(f"Check skipped, the previous state stays ({self.last_check_skipped})")
            return

        old_papers = self.previous_state["last_value"]
        if not current_papers and old_papers:
            self.last_check_skipped = f"the fetch returned no papers while the state holds {len(old_papers)}"
            self.logger.error(f"Check skipped, the previous state stays ({self.last_check_skipped})")
            return
        self.last_check_skipped = None

        try:
            now = datetime.now(UTC).isoformat()
            if not old_papers:
                self.logger.info(f"First check for {self.name}, {len(current_papers)} papers")
                self._save_papers(current_papers, "latest_papers")
                new_state = {
                    "last_check": now,
                    "last_value": current_papers,
                    "first_seen": self.previous_state["first_seen"],
                }
                self._save_state(new_state)
                self.previous_state = new_state
                return

            if self.has_changed(old_papers, current_papers):
                self.trigger_alarm(old_papers, current_papers)

            new_state = {
                "last_check": now,
                "last_value": current_papers,
                "first_seen": self.previous_state["first_seen"],
            }
            self._save_state(new_state)
            self.previous_state = new_state

        except Exception as e:
            self.logger.error(f"Error checking watcher {self.name}: {e}")

    def has_changed(self, old_papers: list[dict[str, Any]], new_papers: list[dict[str, Any]]) -> bool:
        """Determine if there are new papers or changes in the papers.

        Args:
            old_papers: Previously fetched papers
            new_papers: Currently fetched papers

        Returns:
            bool: True if there are new papers or updates
        """
        if not old_papers:
            return True

        # Extract IDs of papers we already have
        old_ids = {paper["id"] for paper in old_papers}
        new_ids = {paper["id"] for paper in new_papers}

        # Check if there are new papers
        added_papers = new_ids - old_ids

        if added_papers:
            self.logger.info(f"Found {len(added_papers)} new papers")
            return True

        # Even if no new papers, check if any existing papers have been updated
        for new_paper in new_papers:
            paper_id = new_paper["id"]
            if paper_id in old_ids:
                old_paper = next((p for p in old_papers if p["id"] == paper_id), None)
                if old_paper and new_paper["updated"] != old_paper["updated"]:
                    self.logger.info(f"Paper {paper_id} has been updated")
                    return True

        self.logger.info("No changes detected in ArXiv papers")
        return False

    def trigger_alarm(self, old_papers: list[dict[str, Any]], new_papers: list[dict[str, Any]]):
        """Process new papers when detected.

        Args:
            old_papers: Previously fetched papers
            new_papers: Currently fetched papers
        """
        old_ids = {paper["id"] for paper in old_papers} if old_papers else set()

        # Identify new papers
        new_ids = set()
        updated_ids = set()

        for paper in new_papers:
            paper_id = paper["id"]
            if paper_id not in old_ids:
                new_ids.add(paper_id)
            else:
                # Check if existing paper was updated
                old_paper = next((p for p in old_papers if p["id"] == paper_id), None)
                if old_paper and paper["updated"] != old_paper["updated"]:
                    updated_ids.add(paper_id)

        # Log the changes
        if new_ids:
            self.logger.warning(f"NEW PAPERS DETECTED: {len(new_ids)} new papers found")

            # Save new papers separately for easy access
            new_papers_list = [p for p in new_papers if p["id"] in new_ids]
            self._save_papers(new_papers_list, "new_papers")

            # Save detailed information for each new paper
            for paper in new_papers_list:
                paper_id = paper["id"]
                self._save_paper_detail(paper, paper_id)

        if updated_ids:
            self.logger.warning(f"UPDATED PAPERS DETECTED: {len(updated_ids)} papers updated")

        # Record the event with details about changes
        event_details = {
            "new_papers": list(new_ids),
            "updated_papers": list(updated_ids),
            "total_papers": len(new_papers),
        }

        super()._record_event(
            event_type="papers_changed",
            old_value=old_papers,
            new_value=new_papers,
            details=event_details,
        )

        # Save all papers for reference
        self._save_papers(new_papers, "latest_papers")

    def _save_papers(self, papers: list[dict[str, Any]], filename: str):
        """Save papers to a JSON file.

        Args:
            papers (List[Dict[str, Any]]): Papers to save
            filename (str): Filename without extension
        """
        self.logger.info(f"Attempting to save papers to {filename}.json in {self.data_dir}")
        filepath = os.path.join(self.data_dir, f"{filename}.json")
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(papers, f, ensure_ascii=False, indent=2)
            self.logger.info(f"Saved {len(papers)} papers to {filepath}")
        except Exception as e:
            self.logger.error(f"Error saving papers to {filepath}: {e!s}")

    def _save_paper_detail(self, paper: dict[str, Any], paper_id: str):
        """Save detailed information for a single paper.

        Args:
            paper (Dict[str, Any]): Paper data
            paper_id (str): Paper ID
        """
        # Create directory for individual papers if it doesn't exist
        papers_dir = os.path.join(self.data_dir, "papers")
        if not os.path.exists(papers_dir):
            os.makedirs(papers_dir)

        filepath = os.path.join(papers_dir, f"{paper_id}.json")
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(paper, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.logger.error(f"Error saving paper detail to {filepath}: {e!s}")

    def fetch_page(self) -> str:
        """Fetch a single page from the ArXiv API (main category query only).

        Kept for BaseWatcher compatibility; :meth:`check` bypasses it in
        favour of :meth:`fetch_and_extract_all`, which also covers the
        EXTRA_QUERY_GROUPS categories.
        """
        """Fetch the ArXiv API response.

        Overrides the base method to use the API URL that may change based on dates.

        Returns:
            str: XML content from ArXiv API
        """
        # We removed the submittedDate filter because it causes HTTP 500 Internal Errors
        # with the ArXiv API. We instead rely on sortBy=submittedDate to get the latest.

        categories = " OR ".join(self.AI_ML_CATEGORIES)

        raw_query = f"cat:({categories})"
        encoded_query = quote(raw_query)

        current_url = f"{self.ARXIV_API_BASE}?search_query={encoded_query}&sortBy=submittedDate&sortOrder=descending&max_results={self.max_results}"
        self.url = current_url

        return self._get(current_url).text

    def fetch_and_extract_all(self, max_total_results: int = None) -> list[dict[str, Any]]:
        """Fetch and extract papers with pagination support.

        Runs the main AI/ML query plus one query per EXTRA_QUERY_GROUPS group
        (small queries avoid the API's "Query too complex" limit) and returns
        the de-duplicated union. Every group is one request (the main one asks
        for ``max_results``, 50, each other for 100): a greater number per group
        would not lower the seven requests of a run (six in T-336; the seventh
        asks for cs.NE on its own).

        Args:
            max_total_results (int): Maximum number of papers for the MAIN
                                     query. If None, uses self.max_results.

        Returns:
            List[Dict[str, Any]]: List of extracted papers
        """
        self.session = self._open_session()  # one session, one connection kept alive, for the whole run
        all_papers = self._fetch_query(self.AI_ML_CATEGORIES, max_total_results or self.max_results)

        seen_ids = {paper.get("id") for paper in all_papers}
        for group in self.EXTRA_QUERY_GROUPS:
            group_papers = self._fetch_query(group, self.EXTRA_GROUP_MAX_RESULTS)
            added = 0
            for paper in group_papers:
                if paper.get("id") not in seen_ids:
                    seen_ids.add(paper.get("id"))
                    all_papers.append(paper)
                    added += 1
            self.logger.info(f"Group {group}: fetched {len(group_papers)}, new {added}")

        self.logger.info(f"Total unique papers across all query groups: {len(all_papers)}")
        return all_papers

    def _fetch_query(self, categories_list: list[str], target_count: int) -> list[dict[str, Any]]:
        """Fetch one category group with pagination (shared query logic)."""
        all_papers: list[dict[str, Any]] = []
        start = 0
        page_size = 100  # Fetch 100 at a time

        categories = " OR ".join(categories_list)
        raw_query = f"cat:({categories})"
        encoded_query = quote(raw_query)

        while len(all_papers) < target_count:
            # Calculate how many to fetch in this batch
            remaining = target_count - len(all_papers)
            current_max = min(page_size, remaining)

            # Construct URL with pagination
            current_url = f"{self.ARXIV_API_BASE}?search_query={encoded_query}&sortBy=submittedDate&sortOrder=descending&start={start}&max_results={current_max}"

            self.logger.info(f"Fetching batch: start={start}, max_results={current_max}")

            # A request that fails raises: the caller keeps its state, and a source that is
            # refusing gets no further requests from this run.
            response = self._get(current_url)

            # Extract papers from this batch
            batch_papers = self.extract_value(response.text)

            if not batch_papers:
                self.logger.info("No more papers found in this batch.")
                break

            all_papers.extend(batch_papers)
            self.logger.info(f"Retrieved {len(batch_papers)} papers. Total: {len(all_papers)}")

            start += len(batch_papers)
            # No sleep here: ``_get`` keeps the interval before the next request, and the last one waits for nothing.

        return all_papers[:target_count]
