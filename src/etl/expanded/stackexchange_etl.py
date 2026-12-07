"""Stack Exchange ETL using BaseETL pattern.

Part of Phase 2 ETL implementation for Stack Exchange Network.
Supports 180+ sites including Stack Overflow, Server Fault, Super User, etc.

Author: Phase 2 Implementation Team
Version: 1.0.0
"""

from __future__ import annotations

import re
import time as _time
from datetime import UTC, datetime
from typing import Any

import requests

from src.config.settings import get_settings
from src.etl.base import BaseETL
from src.exceptions.base import error_frames, error_text
from src.exceptions.etl import ETLError
from src.models.stackexchange import (
    StackExchangeMetricsModel,
    StackExchangeQuestionModel,
    StackExchangeSite,
)
from src.utils.datetime_utils import utc_now
from src.utils.file_system import write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import RETRY_AFTER_MAX_SECONDS, WAIT_BUDGET_SECONDS, retry_after_seconds

# The orchestrator runs the script by its path, where ``__name__`` is ``__main__``: the logger of ``main`` is named with the path
# of the module, at the module level (T-388). Until 2026-12-07 ``main`` took its own, ``StackExchangeETL`` (T-431).
logger = get_logger("src.etl.expanded.stackexchange_etl")


class StackExchangeApiError(ETLError):
    """The API answered 200 with a body that is no page of questions: an error object, or one that holds no list under ``items`` (T-431)."""


_ERROR_NAME = re.compile(r"[a-z_]{1,40}")  # what the API writes in ``error_name``: lower case letters and underscores


def _error_object(data: Any) -> str:
    """What the error object of the API names itself, between brackets: ``(error_id 502, error_name throttle_violation)``.

    The API writes an error as an object with ``error_id``, ``error_message`` and ``error_name``. The id is said when it is a number and
    the name when it is what the API writes; the message is said nowhere: it can name an address, with its key (T-410). Any other
    body names nothing.
    """
    if not isinstance(data, dict):
        return ""
    said = []
    number = data.get("error_id")
    if isinstance(number, int) and not isinstance(number, bool):
        said.append(f"error_id {number}")
    name = data.get("error_name")
    if isinstance(name, str) and _ERROR_NAME.fullmatch(name):
        said.append(f"error_name {name}")
    return f" ({', '.join(said)})" if said else ""


class StackExchangeETL(BaseETL[dict[str, Any], StackExchangeQuestionModel]):
    """ETL for Stack Exchange Network - 180+ Q&A sites.

    Features:
    - Multi-site support (Stack Overflow, Server Fault, etc.)
    - Question and answer tracking
    - Tag-based filtering
    - Engagement metrics
    - Reputation tracking

    API: https://api.stackexchange.com/

    Stack Overflow is asked once per tag (T-431), the five tags it filters by: the API answers the questions that have
    every tag a request names, and five together named none. A 429 gets the rule of the aid portals (T-416): one wait
    when ``Retry-After`` names one that the run has time for, then one request more.
    """

    def __init__(
        self,
        sites: list[str] | None = None,
        tags: list[str] | None = None,
        max_questions_per_site: int = 100,
        api_key: str | None = None,
        **kwargs,
    ):
        """Initialize Stack Exchange ETL.

        Args:
            sites: Sites to fetch (defaults to major sites)
            tags: Tags to filter questions
            max_questions_per_site: Max questions per site
            api_key: Stack Exchange API key (higher rate limits)
            **kwargs: Additional BaseETL arguments
        """
        super().__init__(
            name="stackexchange",
            description="Stack Exchange Network ETL for 180+ Q&A sites",
            **kwargs,
        )

        self.settings = get_settings()
        self.api_key = api_key or getattr(self.settings.api, "stackexchange_key", None)

        # Default major sites
        self.sites = sites or [
            "stackoverflow",
            "serverfault",
            "superuser",
            "askubuntu",
            "mathematics",
            "gaming",
            "softwareengineering",
        ]

        # Default programming tags for Stack Overflow
        self.tags = tags or [
            "python",
            "javascript",
            "java",
            "c#",
            "react",
            "node.js",
            "machine-learning",
            "docker",
        ]

        self.max_questions_per_site = max_questions_per_site
        self.base_url = "https://api.stackexchange.com/2.3"

        # Metrics
        self.api_metrics = StackExchangeMetricsModel()

        # What a run carries across its requests (T-431), made whole where each run starts, in on_run_start: the seconds of waits it
        # has left of WAIT_BUDGET_SECONDS, and the quota its last answer named, said in one line and counted nowhere.
        self.wait_seconds_left = WAIT_BUDGET_SECONDS
        self.quota_remaining: int | None = None

    def on_run_start(self) -> None:
        """Make whole what the run carries across its requests: the budget of the waits, and the quota of the answers.

        ``BaseETL.run()`` calls this where each run starts (T-448), before the first request: a run waits at most
        ``WAIT_BUDGET_SECONDS``, and says the quota its own answers named.
        """
        self.wait_seconds_left = WAIT_BUDGET_SECONDS
        self.quota_remaining = None

    def extract(self) -> list[dict[str, Any]]:
        """Extract questions from Stack Exchange API.

        Returns:
            List of raw question dictionaries.
        """
        self.logger.info(f"Starting extraction for {len(self.sites)} sites")

        all_questions = []
        failed_sites = 0

        # Extract from each site
        for site in self.sites:
            try:
                questions = self._fetch_site_questions(site)
                all_questions.extend(questions)
                self.logger.info(f"Fetched {len(questions)} questions from {site}")
            except Exception as e:
                # The class of the error with its HTTP status, never its message: the key travels in the query string of the address
                # a failed request repeats (T-410); and what the API's error object names itself, when the answer carried one (T-489)
                failed_sites += 1
                self.logger.error(f"Failed to fetch site '{site}': {error_text(e)}{self._api_error_object(e)}")
                self.metrics.add_error_detail(
                    error_message=f"Site failed: {site}",
                    error_type=type(e).__name__,
                    context={"site": site},
                )
            finally:
                # After a site that failed too (T-489): the next request used to follow a refusal at once, and on 2026-12-07 at 17:56:39 CET
                # three answers of 400 were followed by four of 429
                _time.sleep(2)  # Rate limit: avoid 429 from Stack Exchange API

        # No site answered: a failed run for BaseETL.run(), not the empty one an empty list would make of it, which fails only at
        # the third in a row (T-415). A site that answers with no question has answered. Raised bare, as the RSS feeds ETL raises
        # its own: over the error of a site, this error would lose its message wherever error_text speaks of it
        if self.sites and failed_sites == len(self.sites):
            # Every site was asked and none answered: a new pass of the stage would ask all of them again and fail the same way, so the base class starts it no more (T-401).
            # A failed connection, a failed read before the body, a 429 and a 5xx had the session's own attempts; anything else came in one request
            self._request_gave_up = True
            raise RuntimeError(f"Stack Exchange ETL read nothing: none of the {len(self.sites)} sites asked could be read; nothing was saved and the previous file is kept")

        self.logger.info(f"Extraction complete: {len(all_questions)} total questions")
        self.api_metrics.total_questions_discovered = len(all_questions)
        if self.quota_remaining is not None:
            # What the last answer named, once a run (T-431). Nothing is counted from it: the API keeps the count.
            self.logger.info(f"Stack Exchange API quota remaining: {self.quota_remaining}")

        return all_questions

    def _api_error_object(self, error: Exception) -> str:
        """What ``_error_object`` says of the body of the answer the error carries, when there is one that can be read (T-489).

        The answer of the error is read, never the error: its message repeats the address, which carries the key (T-410). An answer
        that cannot be read names nothing: a line that says a failure must not fail itself.
        """
        response = getattr(error, "response", None)
        if response is None:
            return ""
        try:
            return _error_object(response.json())
        except Exception:
            return ""

    def _fetch_site_questions(self, site: str) -> list[dict[str, Any]]:
        """Fetch the questions of a site, the most recent by activity first.

        Stack Overflow is asked once per tag and the other sites once (T-431): the answers are merged, a question that came
        in two of them comes once, and at most ``max_questions_per_site`` stay.

        Args:
            site: Site API name (e.g., "stackoverflow")

        Returns:
            List of question dictionaries.
        """
        url = f"{self.base_url}/questions"
        params: dict[str, Any] = {
            "order": "desc",
            "sort": "activity",
            "site": site,
            "pagesize": min(100, self.max_questions_per_site),
            "filter": "withbody",
        }

        # Add API key if available (higher rate limits)
        if self.api_key:
            params["key"] = self.api_key

        # Tag filtering for Stack Overflow: one request per tag, with the same parameters (T-431). Until 2026-12-07 the first five
        # tags travelled together in one request, ``tagged=python;javascript;java;c#;react``, and the API answers the questions that
        # have every tag it is asked for: none has those five, and Stack Overflow answered no question cycle after cycle.
        asks: list[tuple[str | None, dict[str, Any]]]
        if site == "stackoverflow" and self.tags:
            asks = [(tag, {**params, "tagged": tag}) for tag in self.tags[:5]]  # API limit: 5 tags max
        else:
            asks = [(None, params)]

        merged: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for tag, asked in asks:
            what = f"site '{site}'" if tag is None else f"site '{site}', tag '{tag}'"  # how the lines of a wait name the request
            for item in self._ask(url, asked, what, site):
                number = item.get("question_id")
                # A question that came in two answers comes once, by its id; an item that carries none is kept as it came
                if number is not None:
                    if number in seen:
                        continue
                    seen.add(number)
                merged.append(item)

        # Each answer came in this order; the merge of five is sorted again, and the site keeps its share
        merged.sort(key=lambda item: item.get("last_activity_date") or 0, reverse=True)
        return merged[: self.max_questions_per_site]

    def _ask(self, url: str, params: dict[str, Any], what: str, site: str) -> list[dict[str, Any]]:
        """One request of a site: its questions, each told its site. Counts the request, and raises what could not be read.

        Args:
            url: The address of the questions endpoint.
            params: The parameters of the request.
            what: The site and the tag asked for, as the lines of a wait name them.
            site: Site API name, written into each question.

        Returns:
            List of question dictionaries.

        Raises:
            requests.HTTPError: The answer was an error status, the one wait of a 429 having been made or not.
            StackExchangeApiError: A 200 whose body is an error object, or holds no list of questions (T-431).
        """
        try:
            data = self._get_page(url, params, what).json()
            items = self._questions_of(data)
            self.api_metrics.successful_requests += 1
        except requests.HTTPError as e:
            self.api_metrics.failed_requests += 1
            # ``response`` is None for an HTTPError raised without one: no status came, so nothing says it is a rate limit
            status = e.response.status_code if e.response is not None else None
            if status == 429:
                self.logger.warning("Rate limited by Stack Exchange API")
            raise
        except Exception:
            self.api_metrics.failed_requests += 1
            raise

        if isinstance(data, dict) and isinstance(data.get("quota_remaining"), int):
            self.quota_remaining = data["quota_remaining"]  # what the last answer named

        # Add site information to each question
        for item in items:
            item["site"] = site
            item["site_name"] = site.replace(".", " ").title()
            item["site_url"] = f"https://{site}.com" if "." in site else f"https://{site}.stackexchange.com"

        return items

    def _get_page(self, url: str, params: dict[str, Any], what: str) -> requests.Response:
        """GET one page. A 429 that says how long to wait gets that wait once, then one request more (T-431).

        The rule is the one of the aid portals (T-416): one wait per request, only when ``Retry-After`` names a wait of at most
        ``RETRY_AFTER_MAX_SECONDS`` that fits in what the run has left of ``WAIT_BUDGET_SECONDS``. A wait that does not fit is the
        refusal, never a shorter wait. After the one wait an answer is an answer: a second 429, a 429 without the header and one
        that asks for more are raised as they came, and the site fails.

        Args:
            url: The address asked.
            params: The parameters of the request.
            what: The site and the tag asked for, as the lines of a wait name them.

        Returns:
            The answer, whose status is no error.

        Raises:
            requests.HTTPError: The status is an error.
        """
        try:
            response = self.http_session.get(url, params=params, timeout=30)
            response.raise_for_status()
        except requests.HTTPError as error:
            # The answer of the error is handed on, never the error: its message repeats the address, which carries the key (T-410)
            wait = self._wait_a_429_asks_for(error.response, what)
            if wait is None:
                raise
            # The site, the tag and the seconds, and never the address, which carries the key (T-410)
            self.logger.warning(f"Stack Exchange answered 429 to the request for {what}: waiting {wait} s as it asks, then asking once more")
            if wait:
                _time.sleep(wait)
            response = self.http_session.get(url, params=params, timeout=30)
            response.raise_for_status()
        return response

    def _wait_a_429_asks_for(self, response: requests.Response | None, what: str) -> int | None:
        """The seconds a 429 asks to wait, when this request makes that wait (T-431): taken off what the run has left here.

        Args:
            response: The answer the error of the status carries, or None when the error was raised without one.
            what: The site and the tag asked for, as the lines of a wait name them.

        Returns:
            The seconds to wait, or None when no wait comes: no answer came with the error or its status is another one, the
            header names no wait, it asks for more than ``RETRY_AFTER_MAX_SECONDS``, or for more than the run has left. The
            last is said in one line: the refusal says the status alone, and would not say why no wait came.
        """
        if response is None or response.status_code != 429:
            return None
        wait = retry_after_seconds(response.headers.get("Retry-After"), datetime.now(UTC))
        if wait is None or wait > RETRY_AFTER_MAX_SECONDS:
            return None
        if wait > self.wait_seconds_left:
            # The seconds asked and the seconds left, and never the address (T-410)
            self.logger.warning(f"Stack Exchange answered 429 to the request for {what}: not waiting the {wait} s it asks, {self.wait_seconds_left} s left of the {WAIT_BUDGET_SECONDS} s of waits a run makes")
            return None
        self.wait_seconds_left -= wait
        return wait

    @staticmethod
    def _questions_of(data: Any) -> list[dict[str, Any]]:
        """The list of questions in the body of an answer. A body that holds none fails the site (T-431).

        The API says an error as an object with ``error_id``, ``error_message`` and ``error_name``. Until 2026-12-07 such a body
        with a status of 200 was taken for a site that answered with no question. Of it the id and the name are said: the message
        can name an address, with its key (T-410).
        """
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        if isinstance(data, dict) and (data.get("error_id") is not None or data.get("error_name") is not None):
            raise StackExchangeApiError(f"the API answered an error object (error_id {data.get('error_id')}, error_name {data.get('error_name')})")
        raise StackExchangeApiError("the API answered a body that holds no list of questions")

    def transform(self, raw_data: list[dict[str, Any]]) -> list[StackExchangeQuestionModel]:
        """Transform raw Stack Exchange data to models.

        Args:
            raw_data: List of raw question dictionaries

        Returns:
            List of StackExchangeQuestionModel instances.
        """
        transformed = []

        for raw_question in raw_data:
            try:
                model = self._transform_question(raw_question)
                if model:
                    transformed.append(model)
                    self.api_metrics.new_questions_this_run += 1
            except Exception as e:
                self.logger.warning(f"Failed to transform question: {e}")
                self.metrics.records_failed += 1

        # Update metrics
        for question in transformed:
            site = question.site.value if isinstance(question.site, StackExchangeSite) else str(question.site)
            self.api_metrics.site_distribution[site] = self.api_metrics.site_distribution.get(site, 0) + 1

            for tag in question.tags:
                self.api_metrics.tag_distribution[tag] = self.api_metrics.tag_distribution.get(tag, 0) + 1

            self.api_metrics.avg_score = (self.api_metrics.avg_score or 0) + question.score
            self.api_metrics.avg_answers = (self.api_metrics.avg_answers or 0) + question.answers_count

            if question.answers_count > 0:
                self.api_metrics.answered_questions += 1
            if question.is_answered:
                self.api_metrics.accepted_answers += 1
            if question.is_trending:
                self.api_metrics.trending_questions += 1

        if transformed:
            self.api_metrics.avg_score = (self.api_metrics.avg_score or 0) / len(transformed)
            self.api_metrics.avg_answers = (self.api_metrics.avg_answers or 0) / len(transformed)

        self.logger.info(f"Transformed {len(transformed)} questions")
        return transformed

    def _transform_question(self, raw: dict[str, Any]) -> StackExchangeQuestionModel | None:
        """Transform single question.

        Args:
            raw: Raw question dictionary

        Returns:
            StackExchangeQuestionModel or None if transformation fails.
        """
        question_id = str(raw.get("question_id"))
        title = raw.get("title")

        if not question_id or not title:
            return None

        # Parse site
        site_str = raw.get("site", "stackoverflow")
        try:
            site = StackExchangeSite(site_str)
        except ValueError:
            site = StackExchangeSite.STACKOVERFLOW

        # Parse owner
        owner = raw.get("owner", {})
        author_id = str(owner.get("user_id", "unknown"))
        author_name = owner.get("display_name", "Unknown")

        # Parse dates
        created_at = self._parse_date(raw.get("creation_date"))
        last_activity_at = self._parse_date(raw.get("last_activity_date"))

        # Get accepted answer ID
        accepted_answer = raw.get("accepted_answer_id")
        if accepted_answer:
            accepted_answer = str(accepted_answer)

        return StackExchangeQuestionModel(
            question_id=question_id,
            title=title,
            body=raw.get("body"),
            excerpt=raw.get("excerpt"),
            url=raw.get("link", f"https://{site_str}.com/questions/{question_id}"),
            site=site,
            site_name=raw.get("site_name", site_str.title()),
            site_url=raw.get("site_url"),
            author_id=author_id,
            author_name=author_name,
            author_reputation=owner.get("reputation", 0),
            score=raw.get("score", 0),
            views_count=raw.get("view_count", 0),
            answers_count=raw.get("answer_count", 0),
            comments_count=raw.get("comment_count", 0),
            is_answered=raw.get("is_answered", False),
            accepted_answer_id=accepted_answer,
            tags=raw.get("tags", []),
            api_created_at=created_at,
            last_activity_at=last_activity_at,
            original_id=question_id,
            metadata=raw,
        )

    @staticmethod
    def _parse_date(date_str: str | int | None) -> datetime | None:
        """Parse date string to datetime.

        Args:
            date_str: Date string (Unix timestamp or ISO format)

        Returns:
            Datetime or None.
        """
        if not date_str:
            return None
        try:
            # Stack Exchange uses Unix timestamps. Read in UTC: naive, they came out in the local time of the
            # machine (CET in the container) and the readers take a date without a zone for UTC (T-307).
            if isinstance(date_str, (int, float)) or date_str.isdigit():
                return datetime.fromtimestamp(int(date_str), tz=UTC)
            return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except (ValueError, OSError):
            return None

    def load(self, data: list[StackExchangeQuestionModel]) -> None:
        """Load questions to JSON storage.

        Args:
            data: List of StackExchangeQuestionModel instances.
        """
        # Convert to dicts
        questions_data = [q.model_dump(mode="json") for q in data]

        # Generate timestamp
        timestamp = utc_now().strftime("%Y%m%d_%H%M%S")

        # Save main file
        main_file = self.output_dir / f"stackexchange_{timestamp}.json"
        write_json_whole(main_file, questions_data)

        # Save latest file
        latest_file = self.output_dir / "stackexchange_latest.json"
        write_json_whole(latest_file, questions_data)

        # Save metrics
        metrics_file = self.output_dir / "stackexchange_metrics.json"
        write_json_whole(metrics_file, self.api_metrics.model_dump(mode="json"))

        self.logger.info(f"Saved {len(data)} questions to {main_file.name}")
        self.logger.info(f"Saved latest to {latest_file.name}")
        self.logger.info(f"Saved metrics to {metrics_file.name}")


def main() -> None:
    """Main entry point for Stack Exchange ETL."""
    logger.info("Starting Stack Exchange ETL")

    try:
        etl = StackExchangeETL()
        metrics = etl.run()

        # What ``run()`` returns says what happened (T-431, T-432). Until 2026-12-07 every run that raised nothing was said to have
        # completed successfully: a run the circuit breaker skipped (exit 0 stays: the base class skips it by design) and a run
        # that went on with the sites that answered after others failed.
        details = metrics.errors_detail
        if any(detail.get("type") == "CircuitBreakerOpen" for detail in details):
            skipped = next(detail for detail in details if detail.get("type") == "CircuitBreakerOpen")
            recovery_at = (skipped.get("context") or {}).get("recovery_time")
            logger.info(f"ETL skipped: the circuit breaker of '{etl.name}' is open (recovery at {recovery_at}); no site was asked and nothing was saved")
            return
        failed = [detail["context"]["site"] for detail in details if (detail.get("context") or {}).get("site")]
        if failed:
            logger.warning(f"ETL completed with errors: {len(failed)} of {len(etl.sites)} sites failed: {', '.join(failed)}")
        else:
            logger.info("ETL completed successfully")
        logger.info(f"Records extracted: {metrics.records_extracted}")
        logger.info(f"Records transformed: {metrics.records_transformed}")
        logger.info(f"Records loaded: {metrics.records_loaded}")
        logger.info(f"Errors: {metrics.error_count}")
        logger.info(f"Duration: {metrics.duration_seconds:.2f}s")

    except Exception as e:
        # The frames of the error instead of a traceback (``exc_info``): a traceback prints the message of every error of the
        # chain, and the one of a failed request repeats the address and its key (T-410).
        logger.error(f"ETL failed: {error_text(e)}\n{error_frames(e)}")
        raise


if __name__ == "__main__":
    main()
