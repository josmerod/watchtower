"""What the tests of the Microsoft skills watcher share: its doubles, its fixtures and the readers of its log.

Nothing here asks anything of a browser or of the network: a test puts a double in place of ``async_playwright`` in the
namespace of the watcher, and of ``requests`` when the watcher reads the browse page with a client. The address and the key
below are made up; an error built with them repeats the whole address, key included, as a browser library builds it, and the
double raises it through a name, so that no frame of it prints the address from a line of a test.
"""

import asyncio
import inspect
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.watchers import base_watcher, ms_skills_watcher
from src.watchers.ms_skills_watcher import MSAppliedSkillsWatcher
from Tests.conftest import run_coroutine

# Read off the class, as the base reads it (T-497): the path of the module of the watcher and its name. It has to be the name already
# when ``Tests/unit/test_ms_skills_watcher_failed_page.py`` imports ``LOGGER`` by name and compares ``record.name`` to it, and no
# watcher is built by then. The ``watcher`` fixture fails every test if the name parts ways with the logger the watcher gives itself.
NAME = "ms_applied_skills"  # the name the watcher takes when none is given
LOGGER = f"{MSAppliedSkillsWatcher.__module__}.{NAME}"

# Made up for the tests of the watcher: the host, the key and the address of the page of one skill of the catalog.
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
SKILL_KEY = "a-made-up-skill"
SKILL_TITLE = "A made-up skill"
SKILL_PAGE = f"https://{HOST}/credentials/applied-skills/{SKILL_KEY}/"
KEYED_PAGE = f"{SKILL_PAGE}?key={KEY}"

# Made up as well: what the browse page holds once its cards loaded, and what it holds when it loaded and there is nothing to read.
CONTAINER = "content-browser-container"
ONE_CARD = f'<div id="{CONTAINER}"><div data-bi-name="card"><a href="{SKILL_PAGE}">Microsoft Applied Skills: {SKILL_TITLE}</a></div></div>'
NO_CARDS = "<html><body><p>A page that loaded and holds no card.</p></body></html>"


def page_refused(what: str = "Page.goto") -> RuntimeError:
    """The error a browser library raises when a page does not load: its message repeats the whole address asked for, key included.

    ``what`` names the call that failed, as the library does.
    """
    return RuntimeError(f'{what}: Timeout 60000ms exceeded.\nnavigating to "{KEYED_PAGE}", waiting until "networkidle"')


def loads_the_container_alone(selector: str, **keywords: Any) -> None:
    """``wait_for_selector`` of a page whose container loads and whose cards never do."""
    if selector != f"#{CONTAINER}":
        raise page_refused("Page.wait_for_selector")


class Page:
    """A page of the browser. Every method is a coroutine. What ``rules`` holds for it is raised when it is an error, awaited when
    it is a coroutine function, called with the arguments when it is any other function, and returned otherwise; a method with no
    rule answers None."""

    def __init__(self, **rules: Any):
        self.rules = rules

    def __getattr__(self, method: str) -> Any:
        if method.startswith("_"):
            raise AttributeError(method)

        async def answer(*args: Any, **keywords: Any) -> Any:
            rule = self.rules.get(method)
            if isinstance(rule, BaseException):
                raise rule
            if inspect.iscoroutinefunction(rule):
                return await rule(*args, **keywords)
            return rule(*args, **keywords) if callable(rule) else rule

        return answer


class Browser:
    """The browser: it gives the page it was built with."""

    def __init__(self, page: Page):
        self.page = page

    async def new_page(self) -> Page:
        return self.page

    async def close(self) -> None:
        return None


class Playwright:
    """What ``async_playwright()`` gives back: a context manager whose chromium launches the browser, or raises ``launch``."""

    def __init__(self, page: Page | None = None, launch: BaseException | None = None):
        self.page = page
        self.launch = launch

    async def __aenter__(self) -> "Playwright":
        return self

    async def __aexit__(self, *exception: Any) -> None:
        return None

    @property
    def chromium(self) -> SimpleNamespace:
        async def launch(**keywords: Any) -> Browser:
            if self.launch is not None:
                raise self.launch
            assert self.page is not None, "the double was built with neither a page nor an error of the launch"
            return Browser(self.page)

        return SimpleNamespace(launch=launch)


class Button:
    """A next button of the browse page: visible, enabled, and its click answers nothing."""

    async def is_visible(self) -> bool:
        return True

    async def is_enabled(self) -> bool:
        return True

    async def click(self) -> None:
        return None


class Container:
    """The container of the parsed page: it holds the cards it was built with."""

    def __init__(self, cards: list["Card"]):
        self.cards = cards

    def select(self, selector: str) -> list["Card"]:
        return self.cards


class Card:
    """A card of the parsed page that refuses to be read."""

    def __init__(self, failure: BaseException):
        self.failure = failure

    def select_one(self, selector: str) -> Any:
        raise self.failure


class Parsed:
    """A parsed page: the container the watcher looks for, holding the cards it was built with, and no link outside it."""

    def __init__(self, *cards: Card):
        self.cards = list(cards)

    def select_one(self, selector: str) -> Container:
        return Container(self.cards)

    def select(self, selector: str) -> list[Any]:
        return []


class Client:
    """The HTTP client of the watcher: ``get`` raises what it was given, and nothing is ever asked of the network."""

    def __init__(self, failure: BaseException | None = None):
        self.failure = failure
        self.headers: dict[str, str] = {}

    def get(self, url: str, **keywords: Any) -> Any:
        raise self.failure

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def every_line(caplog: pytest.LogCaptureFixture) -> None:
    """The watcher's logger is read at DEBUG too, as its own constructor asks: the tests read its DEBUG lines as well."""
    caplog.set_level(logging.DEBUG, logger=LOGGER)


@pytest.fixture
def watcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MSAppliedSkillsWatcher:
    """A watcher anchored to the temporary folder, as Tests/unit/test_watchers.py builds one: nothing stays under data/.

    The double of ``ensure_directories`` makes the folders it is asked for under the temporary folder, as the real one does
    under the project: the events of the watcher exist before the first run, as they do in production.
    """

    def make_the_folders(folders: list[str]) -> None:
        for folder in folders:
            (tmp_path / folder).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(base_watcher, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(base_watcher, "ensure_directories", make_the_folders)
    built = MSAppliedSkillsWatcher()
    # The two part ways: every reader of the watcher's lines, here and in the modules that import ``LOGGER``, would then read none.
    assert built.logger.name == LOGGER, (built.logger.name, LOGGER)
    return built


@pytest.fixture
def no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The waits of the watcher cost nothing here: the polite pause between two skills and the back-off of its HTTP client."""

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    """The HTTP client the watcher uses instead of the real one. Its attempts follow one another without a back-off."""
    client = Client()
    monkeypatch.setattr(ms_skills_watcher, "requests", SimpleNamespace(Session=lambda: client, exceptions=requests.exceptions))
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    return client


def extract(watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, playwright: Playwright) -> dict[str, Any]:
    """``extract_value()`` on the browser double: its coroutine runs through the helper of the suite, and no browser is launched."""
    monkeypatch.setattr(ms_skills_watcher, "async_playwright", lambda: playwright)
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    return watcher.extract_value()


def said(caplog: pytest.LogCaptureFixture, level: int, start: str) -> list[logging.LogRecord]:
    """The records of the watcher's logger at ``level`` whose message starts with ``start``."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno == level and record.getMessage().startswith(start)]


def loud(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """The records of the watcher's logger at WARNING, ERROR or CRITICAL."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


def holds_the_class_alone(record: logging.LogRecord, error: BaseException) -> str:
    """Fail unless ``record`` says the class of ``error`` and nothing else of it: no address, no key, no traceback."""
    text = record.getMessage()
    assert HOST not in text, text
    assert KEY not in text, text
    assert record.exc_info is None, text
    assert type(error).__name__ in text, text
    return text


def nothing_loud_of_the_address(caplog: pytest.LogCaptureFixture) -> None:
    """No record of the watcher at WARNING, ERROR or CRITICAL holds the address or the key, and none prints a traceback."""
    for record in loud(caplog):
        text = record.getMessage()
        assert HOST not in text and KEY not in text, text
        assert record.exc_info is None, text
