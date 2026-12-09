"""What the base watcher says of an error (T-479): the class of a request error, the watcher named by its name, and the message of
a local error.

``fetch_page()`` asks the page of the watcher, and its two lines wrote the error as it was (a request error repeats the whole
address, key included) and next to it the address itself, at WARNING and at ERROR. The handlers that close ``check()`` and ``run()``
wrote it as it was too. All four say ``error_text(e)`` now, and the two of the page name the watcher by its name: the address of its
page stays at INFO alone (T-446). The three lines of the state and of the events quote local errors of files, in handlers that hold
no request: they stay, and a test pins each; the line of the saving says also what is lost and what happens next (T-506).

Every watcher is built under ``tmp_path``, and its session is a double that fails as a test says: no request, nothing under the
checkout's ``data/``. The address and the key below are made up.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from src.watchers import base_watcher
from src.watchers.base_watcher import BaseWatcher

HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/page?key={KEY}"  # the page of the watcher, as its address comes in the message of a request error
NAME = "made_up"


class Page(BaseWatcher):
    """A watcher of one value of a page."""

    def extract_value(self, html_content: str) -> str:
        return "a value"

    def has_changed(self, old_value: Any, new_value: Any) -> bool:
        return old_value != new_value


LOGGER = f"{Page.__module__}.{NAME}"  # read off the class of the double, as the base reads it: the path of its module and the name (T-497)


class Proxies:
    """The proxy manager of the watcher, as a double: its session fails every request with the error a test gives."""

    def __init__(self, failure: Exception) -> None:
        self.failure = failure
        self.asked = 0

    def get_session(self) -> "Proxies":
        return self

    def get(self, url: str, timeout: int | None = None) -> None:
        self.asked += 1
        raise self.failure


def refused(what: str = "ConnectionError") -> requests.RequestException:
    """A request error whose message repeats the whole address of the page, the way a client writes it (made up)."""
    return requests.ConnectionError(f"Name or service not known for url: {KEYED}") if what == "ConnectionError" else requests.Timeout(f"Read timed out. (read timeout={30}): {KEYED}")


def loud(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """What the logger of the watcher said at WARNING or above: level and message."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the logger of the watcher said at ERROR."""
    return [text for level, text in loud(caplog) if level == logging.ERROR]


def nothing_of_the_page(caplog: pytest.LogCaptureFixture) -> None:
    """No line at WARNING or above holds the address of the page or its key."""
    for _, text in loud(caplog):
        assert HOST not in text and KEY not in text, text


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """Builds a watcher of the made-up page under ``tmp_path``, with no wait between two retries; its state file may be given."""

    def folders(asked: list[str]) -> None:
        for relative in asked:
            (tmp_path / relative).mkdir(parents=True, exist_ok=True)

    def build(state: str | None = None, **keywords: Any) -> Page:
        caplog.set_level(logging.DEBUG, logger=LOGGER)
        monkeypatch.setattr(base_watcher, "get_project_root", lambda: tmp_path)
        monkeypatch.setattr(base_watcher, "ensure_directories", folders)
        monkeypatch.setattr(base_watcher.time, "sleep", lambda seconds: None)
        if state is not None:
            folder = tmp_path / "data" / "watchers" / NAME
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state.json").write_text(state, encoding="utf-8")
        return Page(name=NAME, url=KEYED, max_retries=3, retry_delay=5, **keywords)

    return build


@pytest.fixture
def watcher(make) -> Page:
    """A watcher that has seen nothing yet."""
    return make()


def test_a_page_that_cannot_be_fetched_is_said_by_its_class_on_every_retry(watcher: Page, caplog: pytest.LogCaptureFixture) -> None:
    """The request fails three times and its error repeats the whole address: each retry says the class, the watcher by its name,
    and the error still propagates."""
    proxies = Proxies(refused())
    watcher.proxy_manager = proxies

    with pytest.raises(requests.ConnectionError):
        watcher.fetch_page()

    assert proxies.asked == 3
    assert loud(caplog) == [
        (logging.WARNING, "Error fetching URL for made_up: ConnectionError. Retrying in 5s... (attempt 1/3)"),
        (logging.WARNING, "Error fetching URL for made_up: ConnectionError. Retrying in 10s... (attempt 2/3)"),
        (logging.ERROR, "Failed to fetch URL for made_up after 3 attempts: ConnectionError"),
    ]
    nothing_of_the_page(caplog)
    # The address of the page stays at INFO alone, where it was (T-446).
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER and KEY in record.getMessage()] == [f"Fetching {KEYED} (attempt {number}/3)" for number in (1, 2, 3)]


def test_a_check_whose_page_cannot_be_fetched_says_the_class_alone(watcher: Page, caplog: pytest.LogCaptureFixture) -> None:
    """The handler that closes ``check()``: the page is not fetched, the previous state stays, and both lines say the class: the
    one of the page and the one of the check."""
    watcher.proxy_manager = Proxies(refused("Timeout"))

    watcher.check()

    assert errors(caplog) == ["Failed to fetch URL for made_up after 3 attempts: Timeout", "Error checking watcher made_up: Timeout"]
    assert watcher.previous_state["last_value"] is None
    nothing_of_the_page(caplog)


def test_a_run_whose_check_raises_says_the_class_alone(watcher: Page, caplog: pytest.LogCaptureFixture) -> None:
    """The handler that closes ``run()``: ``check()`` catches everything today, so it is a double that raises, as an override may."""
    failure = refused()

    def raises() -> None:
        raise failure

    watcher.check = raises  # type: ignore[method-assign]

    watcher.run(continuous=False)

    assert errors(caplog) == ["Watcher failed: ConnectionError"]
    assert "Watcher made_up finished after 0 runs" in [record.getMessage() for record in caplog.records if record.name == LOGGER]


def test_a_local_error_of_the_extraction_keeps_its_message(watcher: Page, caplog: pytest.LogCaptureFixture) -> None:
    """The page is fetched and the extraction raises a local error: the handler of ``check()`` keeps its message, with the class."""
    watcher.fetch_page = lambda: "<html><body>Made up</body></html>"  # type: ignore[method-assign]

    def refuses(html_content: str) -> str:
        raise ValueError("no such section")

    watcher.extract_value = refuses  # type: ignore[method-assign]

    watcher.check()

    assert errors(caplog) == ["Error checking watcher made_up: ValueError: no such section"]


def test_a_local_error_of_the_page_keeps_its_message_on_every_retry(watcher: Page, caplog: pytest.LogCaptureFixture) -> None:
    """The session fails with an error whose message is a local one (a double: a client writes the address): the three lines keep it."""
    watcher.proxy_manager = Proxies(OSError("no such section"))

    with pytest.raises(OSError):
        watcher.fetch_page()

    assert loud(caplog) == [
        (logging.WARNING, "Error fetching URL for made_up: OSError: no such section. Retrying in 5s... (attempt 1/3)"),
        (logging.WARNING, "Error fetching URL for made_up: OSError: no such section. Retrying in 10s... (attempt 2/3)"),
        (logging.ERROR, "Failed to fetch URL for made_up after 3 attempts: OSError: no such section"),
    ]


def test_the_lines_of_the_state_and_of_the_events_quote_a_local_error_alone(make, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three lines that stay: the state file, its saving and the record of an event quote a local error of a file, in a handler
    that holds no request. The line of the saving says besides what is lost and what happens next (T-506): the verdict of the check
    already happened, only the state is lost, and a watcher that starts again runs a first check — one change event can be lost,
    never a record."""
    cut = "{not json"
    try:
        json.loads(cut)
    except json.JSONDecodeError as error:
        said = str(error)
    fresh = make(state=cut)

    def refuses(this_path: Path, *args: Any, **keywords: Any) -> int:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "write_text", refuses)
    fresh._save_state({"last_value": "a value"})
    fresh.events_dir.mkdir(parents=True, exist_ok=True)
    fresh._record_event("change_detected", "a", "b")

    assert fresh.previous_state["last_value"] is None
    lost = "the verdict of this check stands and its events stay; only the state is lost, and a watcher that starts again runs a first check, so one change event can be lost — never a record"
    assert errors(caplog) == [f"Error loading state file: {said}", f"Error saving state file: denied — {lost}", "Error recording event: denied"]
