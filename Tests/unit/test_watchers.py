"""Comprehensive unit tests for the watcher system.
Tests base watcher functionality and specialized watchers.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.watchers import base_watcher
from src.watchers.base_watcher import BaseWatcher


class TestBaseWatcher(unittest.TestCase):
    """Test BaseWatcher functionality."""

    def setUp(self):
        """Set up test environment."""
        self.test_dir = Path(tempfile.mkdtemp())
        self.state_file = self.test_dir / "test_watcher_state.json"

        class TestWatcher(BaseWatcher):
            """Test implementation of BaseWatcher."""

            def extract_value(self, html_content):
                """Mock implementation."""
                return "test_value"

            def has_changed(self, old_value, new_value):
                """Mock implementation."""
                return old_value != new_value

        # The constructor anchors to the project root and creates its folders there: pointed at the temporary
        # directory, and with the folder helper neutralized (it resolves relative paths against the checkout's
        # own root, as in Tests/unit/test_data_freshness_watcher.py), nothing stays under data/ (T-218).
        for patcher in (patch.object(base_watcher, "get_project_root", return_value=self.test_dir), patch.object(base_watcher, "ensure_directories")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.test_watcher = TestWatcher(name="test_watcher", url="https://example.com", check_interval=60)

    def tearDown(self):
        """Clean up test environment."""
        import shutil

        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_base_watcher_initialization(self):
        """Test BaseWatcher initialization."""
        self.assertEqual(self.test_watcher.name, "test_watcher")
        self.assertEqual(self.test_watcher.url, "https://example.com")
        self.assertEqual(self.test_watcher.check_interval, 60)

    def test_extract_value_implementation(self):
        """Test extract_value method implementation."""
        html_content = "<html><body>Test</body></html>"
        value = self.test_watcher.extract_value(html_content)

        self.assertEqual(value, "test_value")

    def test_has_changed_implementation(self):
        """Test has_changed method implementation."""
        # Same values should not be changed
        self.assertFalse(self.test_watcher.has_changed("same", "same"))

        # Different values should be changed
        self.assertTrue(self.test_watcher.has_changed("old", "new"))

    def test_state_file_path(self):
        """Test state file path is set correctly."""
        expected_path = str(self.test_watcher.data_dir / "state.json")
        self.assertEqual(str(self.test_watcher.state_file), expected_path)

    def test_the_state_and_the_events_carry_one_clock_utc(self):
        """T-334: ``first_seen``, ``last_check`` and the events are aware UTC, whatever the local clock says.

        Until 2026-12-02 the three were read from the local clock, naive, next to the aware UTC of the constructors.
        """
        from datetime import UTC, datetime, timedelta

        # The folder helper is neutralized in setUp: the files need their folders under the temporary root.
        self.test_watcher.events_dir.mkdir(parents=True, exist_ok=True)
        utc_evening = datetime(2026, 12, 2, 23, 30, 0, tzinfo=UTC)

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return utc_evening

        with patch.object(base_watcher, "datetime", Frozen):
            frozen = self.test_watcher.__class__(name="frozen_watcher", url="https://example.com")  # its state starts under the frozen clock
            self.test_watcher.fetch_page = lambda: "<html></html>"
            self.test_watcher.check()
            event = self.test_watcher._record_event("change_detected", "a", "b")

        self.assertEqual(frozen.previous_state["first_seen"], "2026-12-02T23:30:00+00:00")
        self.assertEqual(self.test_watcher.previous_state["last_check"], "2026-12-02T23:30:00+00:00")
        written = json.loads(self.test_watcher.state_file.read_text(encoding="utf-8"))
        self.assertEqual(written["last_check"], "2026-12-02T23:30:00+00:00")
        self.assertEqual(event["id"], "20261202233000_change_detected")
        self.assertEqual(event["timestamp"], "2026-12-02T23:30:00+00:00")
        self.assertTrue((self.test_watcher.events_dir / "20261202233000_change_detected.json").is_file())

        # On the real clock the marks are aware UTC too: the same reading, with its offset, in the state file.
        real = self.test_watcher.__class__(name="real_watcher", url="https://example.com")
        real.events_dir.mkdir(parents=True, exist_ok=True)
        before = datetime.now(UTC).replace(microsecond=0)
        real.fetch_page = lambda: "<html></html>"
        real.check()
        written = json.loads(real.state_file.read_text(encoding="utf-8"))
        for mark in (written["first_seen"], written["last_check"]):
            parsed = datetime.fromisoformat(mark)
            self.assertEqual(parsed.utcoffset(), timedelta(0))
            self.assertTrue(before <= parsed)

    def test_the_id_of_an_event_is_taken_from_a_clock_that_names_its_zone(self):
        """T-428: ``WatcherEvent`` builds the id of an event from the epoch of its moment.

        The moment is ``datetime.now(UTC)``, aware: its epoch is the same whatever the zone of the machine, and the line
        reads no date. Nothing builds a ``WatcherEvent`` today (``check()`` names its events by their wall clock in
        UTC); the class stays, and so does the line.
        """
        from datetime import UTC, datetime

        from Tests.etl.clocks import madrid_clock, utc_clock

        evening = datetime(2026, 12, 2, 23, 30, tzinfo=UTC)
        ids = []
        for clock in (madrid_clock, utc_clock):
            with patch.object(base_watcher, "datetime", clock(evening)):
                ids.append(base_watcher.WatcherEvent("change_detected", {}).event_id)

        self.assertEqual(ids, [f"{evening.timestamp()}_change_detected"] * 2)


if __name__ == "__main__":
    unittest.main()
