"""Base class and core logic for web content watchers.

This module provides the `BaseWatcher` abstract base class, which defines
the common interface and core functionality for all watcher implementations.
Watchers periodically check web pages for changes in specific values or content.

One clock: every mark a watcher writes, in its state and in its events, is UTC with its offset, and its
event files are named by that time. Until 2026-12-02 three of them read the local clock, naive, next to the
aware ones of the constructors, and in a CET container the state mixed two clocks (T-334).
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.etl.proxy_manager import ProxyManager
from src.exceptions.base import error_text
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger


class BaseWatcher(ABC):
    """Base class for all watchers.

    Watchers are processes that periodically check if a web page has changed
    with respect to some specific value or content. If a change is detected,
    they trigger an alarm.
    """

    def __init__(
        self,
        name: str,
        url: str,
        check_interval: int = 3600,
        max_retries: int = 3,
        retry_delay: int = 5,
    ):
        """Initialize the base watcher.

        Args:
            name: Unique name for this watcher
            url: URL to watch for changes
            check_interval: Time in seconds between checks (default: 1 hour)
            max_retries: Maximum number of retry attempts for network operations
            retry_delay: Initial delay in seconds between retries (exponential backoff)
        """
        self.name = name
        self.url = url
        self.check_interval = check_interval
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.logger = get_logger(f"{type(self).__module__}.{name}")  # the path of the module of the watcher and its name (T-497)

        # Initialize paths using pathlib
        self.project_root = Path(get_project_root())
        self.data_dir = self.project_root / "data" / "watchers" / self.name
        ensure_directories([f"data/watchers/{self.name}"])

        # Path to store the state file
        self.state_file = self.data_dir / "state.json"

        # Path to store events
        self.events_dir = self.data_dir / "events"
        ensure_directories([f"data/watchers/{self.name}/events"])

        self.proxy_manager = ProxyManager()

        # Load previous state if exists
        self.previous_state = self._load_state()

    def _load_state(self) -> dict[str, Any]:
        """Load the previous state from the state file.

        Returns:
            Dictionary containing the previous state
        """
        if self.state_file.exists():
            try:
                state_data = self.state_file.read_text(encoding="utf-8")
                return json.loads(state_data)
            except Exception as e:
                self.logger.error(f"Error loading state file: {e!s}")

        # Return empty state if file doesn't exist or can't be loaded
        return {
            "last_check": None,
            "last_value": None,
            "first_seen": datetime.now(UTC).isoformat(),
        }

    def _save_state(self, state: dict[str, Any]) -> None:
        """Save the current state to the state file.

        The check that led here already gave its verdict: a state that cannot be saved never takes one back (T-506). What is
        lost is the state alone, and a watcher that starts again reads none and runs a first check, so one change event can be
        lost with it; a record never is (the events are files of their own).

        Args:
            state: State dictionary to save
        """
        try:
            state_json = json.dumps(state, indent=2, ensure_ascii=False)
            self.state_file.write_text(state_json, encoding="utf-8")
        except Exception as e:
            lost = "the verdict of this check stands and its events stay; only the state is lost, and a watcher that starts again runs a first check, so one change event can be lost — never a record"
            self.logger.error(f"Error saving state file: {e!s} — {lost}")

    def _record_event(
        self,
        event_type: str,
        old_value: Any,
        new_value: Any,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a change event.

        Args:
            event_type: Type of event (e.g., 'change_detected')
            old_value: Previous value
            new_value: Current value
            details: Additional details about the event

        Returns:
            Dictionary containing the recorded event
        """
        timestamp = datetime.now(UTC)
        event_id = f"{timestamp.strftime('%Y%m%d%H%M%S')}_{event_type}"

        event = {
            "id": event_id,
            "type": event_type,
            "timestamp": timestamp.isoformat(),
            "watcher": self.name,
            "url": self.url,
            "old_value": old_value,
            "new_value": new_value,
            "details": details or {},
        }

        # Save event to file
        event_file = self.events_dir / f"{event_id}.json"
        try:
            event_json = json.dumps(event, indent=2, ensure_ascii=False)
            event_file.write_text(event_json, encoding="utf-8")
            self.logger.info(f"Event recorded: {event_id}")
        except Exception as e:
            self.logger.error(f"Error recording event: {e!s}")

        return event

    def fetch_page(self) -> str:
        """Fetch the page content with retry logic.

        Returns:
            HTML content of the page

        Raises:
            Exception: If the page cannot be fetched after all retries
        """
        last_exception = None

        session = self.proxy_manager.get_session()

        # The watcher is named by its name and an error by what ``error_text`` keeps: the message of a request error repeats
        # the whole address of the page, key included. The address itself is said at INFO alone (T-410, T-446).
        for attempt in range(self.max_retries):
            try:
                self.logger.info(f"Fetching {self.url} (attempt {attempt + 1}/{self.max_retries})")
                response = session.get(self.url, timeout=30)
                response.raise_for_status()
                return response.text

            except Exception as e:
                last_exception = e
                if attempt < self.max_retries - 1:
                    delay = self.retry_delay * (2**attempt)  # Exponential backoff
                    self.logger.warning(f"Error fetching URL for {self.name}: {error_text(e)}. Retrying in {delay}s... (attempt {attempt + 1}/{self.max_retries})")
                    time.sleep(delay)
                else:
                    self.logger.error(f"Failed to fetch URL for {self.name} after {self.max_retries} attempts: {error_text(e)}")

        if last_exception:
            raise last_exception

        raise RuntimeError(f"Failed to fetch {self.url} after {self.max_retries} retries")

    @abstractmethod
    def extract_value(self, html_content: str) -> Any:
        """Extract the value to watch from the HTML content.

        Must be implemented by subclasses.

        Args:
            html_content: HTML content of the page

        Returns:
            The extracted value
        """
        pass

    @abstractmethod
    def has_changed(self, old_value: Any, new_value: Any) -> bool:
        """Determine if the value has changed enough to trigger an alarm.

        Must be implemented by subclasses.

        Args:
            old_value: Previously extracted value
            new_value: Current extracted value

        Returns:
            True if the change should trigger an alarm, False otherwise
        """
        pass

    def trigger_alarm(self, old_value: Any, new_value: Any) -> None:
        """Trigger an alarm when a change is detected.

        Args:
            old_value: Previous value
            new_value: Current value
        """
        self.logger.warning(f"CHANGE DETECTED in {self.name}: {old_value} -> {new_value}")

        # Record the event
        self._record_event(event_type="change_detected", old_value=old_value, new_value=new_value)

    def check(self) -> None:
        """Check if the watched value has changed."""
        try:
            # Fetch the page
            html_content = self.fetch_page()

            # Extract the value
            current_value = self.extract_value(html_content)

            now = datetime.now(UTC).isoformat()

            # Initialize state if first run
            if self.previous_state["last_value"] is None:
                self.logger.info(f"First check for {self.name}, value: {current_value}")
                new_state = {
                    "last_check": now,
                    "last_value": current_value,
                    "first_seen": self.previous_state["first_seen"],
                }
                self._save_state(new_state)
                # Advance in-memory state too — without this every check kept
                # taking the first-run branch and trigger_alarm could never fire
                self.previous_state = new_state
                return

            # Check if value has changed
            old_value = self.previous_state["last_value"]
            if self.has_changed(old_value, current_value):
                self.trigger_alarm(old_value, current_value)

            # Update state
            new_state = {
                "last_check": now,
                "last_value": current_value,
                "first_seen": self.previous_state["first_seen"],
            }
            self._save_state(new_state)
            self.previous_state = new_state

        except Exception as e:
            self.logger.error(f"Error checking watcher {self.name}: {error_text(e)}")

    def run(self, continuous: bool = True, max_runs: int | None = None) -> None:
        """Run the watcher, either continuously or for a specified number of runs.

        Args:
            continuous: Whether to run continuously
            max_runs: Maximum number of runs if not continuous
        """
        self.logger.info(f"Starting watcher for {self.name} ({self.url})")

        run_count = 0

        try:
            while True:
                self.check()

                run_count += 1
                if not continuous or (max_runs is not None and run_count >= max_runs):
                    break

                self.logger.info(f"Sleeping for {self.check_interval} seconds")
                time.sleep(self.check_interval)

        except KeyboardInterrupt:
            self.logger.info("Watcher stopped by user")
        except Exception as e:
            self.logger.error(f"Watcher failed: {error_text(e)}")

        self.logger.info(f"Watcher {self.name} finished after {run_count} runs")
