"""What the Microsoft skills watcher says of an error (T-474): the class of the error, never a message that can carry an address.

The watcher reads the catalog of Applied Skills with a browser, page by page and then skill by skill. The error a browser
raises repeats the address of the page it could not read, and the address of a page can carry a key in its query. Sixteen
lines wrote the exception as it was, four put it into the result, and ten named the skill by the address of its page.

Each handler is made to fail the way the code reaches it: doubles of the page, of the browser, of the HTTP client and of
the parsed page. Never a real browser, never a request. The error is built with the whole address, key included, and the
double raises it through a name, so that no frame of it prints the address from a line of this file. A local error keeps its
message. The lines at INFO and DEBUG that name a skill by its address are not read here: the walker reads addresses at
WARNING and above alone.
"""

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.watchers import base_watcher, ms_skills_watcher
from src.watchers.ms_skills_watcher import MSAppliedSkillsWatcher
from Tests.conftest import run_coroutine

LOGGER = "Watcher_ms_applied_skills"

# Made up for this file: the host, the key and the address of the page of one skill of the catalog, with the key in its query.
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
    """A page of the browser. Every method is a coroutine. What ``rules`` holds for it is raised when it is an error, called with
    the arguments when it is a function, and returned otherwise; a method with no rule answers None."""

    def __init__(self, **rules: Any):
        self.rules = rules

    def __getattr__(self, method: str) -> Any:
        if method.startswith("_"):
            raise AttributeError(method)

        async def answer(*args: Any, **keywords: Any) -> Any:
            rule = self.rules.get(method)
            if isinstance(rule, BaseException):
                raise rule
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
    """A watcher anchored to the temporary folder, as Tests/unit/test_watchers.py builds one: nothing stays under data/."""
    monkeypatch.setattr(base_watcher, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(base_watcher, "ensure_directories", lambda folders: None)
    return MSAppliedSkillsWatcher()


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


def test_the_blocks_of_a_detail_page_that_refuse_say_the_class_and_the_key_of_the_skill(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """The five blocks of the detail page each catch what the page raises: description, tasks, modules, roles and date."""
    failure = page_refused("Page.query_selector")
    page = Page(query_selector=failure, query_selector_all=failure)

    details = run_coroutine(watcher._fetch_skill_details(KEYED_PAGE, page))

    for start in ("Error extracting description for", "Error extracting evaluated tasks for", "Error extracting learning modules for", "Error extracting roles for", "Error extracting last updated date for"):
        (record,) = said(caplog, logging.WARNING, start)
        assert holds_the_class_alone(record, failure) == f"{start} {SKILL_KEY}: RuntimeError"
    assert details["error"] is None


def test_a_detail_page_that_answers_nothing_is_named_by_its_key(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """The page loads and holds no section: the watcher says which skill it read, by its key and never by the address of its page."""
    details = run_coroutine(watcher._fetch_skill_details(KEYED_PAGE, Page()))

    for start in ("Could not extract detailed description for", "Could not find 'Skills measured' list for", "Could not find learning module section for"):
        (record,) = said(caplog, logging.WARNING, start)
        text = record.getMessage()
        assert HOST not in text and KEY not in text, text
        assert text == f"{start} {SKILL_KEY}"
    assert details["error"] is None


def test_a_detail_page_that_times_out_is_named_by_its_key(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """A page that times out: the line names the skill by its key, and quotes nothing, as it always did."""
    page = Page(goto=PlaywrightTimeoutError(f'Page.goto: Timeout 60000ms exceeded.\nnavigating to "{KEYED_PAGE}"'))

    details = run_coroutine(watcher._fetch_skill_details(KEYED_PAGE, page))

    (record,) = said(caplog, logging.ERROR, "Timeout error fetching skill details for")
    text = record.getMessage()
    assert HOST not in text and KEY not in text, text
    assert text == f"Timeout error fetching skill details for {SKILL_KEY}"
    assert details == {"error": "Timeout fetching details"}


def test_a_detail_page_that_fails_gives_its_class_to_the_log_and_to_the_result(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """The page fails in any other way: the line and the ``error`` of the result say the class of what the page raised."""
    failure = page_refused("Page.goto")

    details = run_coroutine(watcher._fetch_skill_details(KEYED_PAGE, Page(goto=failure)))

    (record,) = said(caplog, logging.ERROR, "Error fetching skill details for")
    assert holds_the_class_alone(record, failure) == f"Error fetching skill details for {SKILL_KEY}: RuntimeError"
    assert details == {"error": "RuntimeError"}


def test_a_local_error_of_the_detail_page_keeps_its_message(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """A local error keeps its message: nothing of it names an address."""
    page = Page(query_selector=ValueError("no such section"))

    run_coroutine(watcher._fetch_skill_details(KEYED_PAGE, page))

    (record,) = said(caplog, logging.WARNING, "Error extracting description for")
    assert record.getMessage() == f"Error extracting description for {SKILL_KEY}: ValueError: no such section"


def test_the_selectors_of_the_cards_that_never_load_say_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The four selectors of the cards fail, and the page that loaded holds no card: the extraction ends saying it found nothing."""
    page = Page(wait_for_selector=loads_the_container_alone, content=NO_CARDS)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    records = said(caplog, logging.DEBUG, "Selector '")
    assert len(records) == 4
    for record in records:
        text = record.getMessage()
        assert HOST not in text and KEY not in text, text
        assert text.startswith("Selector '") and text.endswith("' not found: RuntimeError")
    assert result == {"skills_count": 0, "skills": [], "error": "No Applied Skills found on any page"}
    nothing_loud_of_the_address(caplog)


def test_a_skill_whose_detail_page_refuses_is_named_by_its_title(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """Through the whole extraction the caller knows the title of the skill, and the lines of its detail page name it by that title."""
    failure = page_refused("Page.query_selector")
    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD, query_selector=failure, query_selector_all=failure)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["skills_count"] == 1
    (record,) = said(caplog, logging.WARNING, "Error extracting description for")
    assert holds_the_class_alone(record, failure) == f"Error extracting description for {SKILL_TITLE}: RuntimeError"
    nothing_loud_of_the_address(caplog)


def test_the_selectors_of_a_next_button_that_refuse_say_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """The six selectors of the next button fail one by one, and then the search for the next page fails as a whole."""
    failure = page_refused("Page.query_selector")
    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD, query_selector=failure)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["skills_count"] == 1
    records = said(caplog, logging.DEBUG, "Next button selector '")
    assert len(records) == 6
    for record in records:
        text = record.getMessage()
        assert HOST not in text and KEY not in text, text
        assert text.startswith("Next button selector '") and text.endswith("' failed: RuntimeError")
    (record,) = said(caplog, logging.WARNING, "Error checking for next page")
    assert holds_the_class_alone(record, failure) == "Error checking for next page: RuntimeError"
    nothing_loud_of_the_address(caplog)


def test_the_navigation_the_watcher_cannot_confirm_says_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """The next button is found and clicked, and the page never confirms the navigation."""
    asked: list[str] = []

    def a_next_button_once(selector: str, *args: Any, **keywords: Any) -> Button | None:
        """``query_selector`` of a page that shows its next button the first time it is asked, and no button after that."""
        asked.append(selector)
        return Button() if len(asked) == 1 else None

    failure = page_refused("Page.wait_for_function")
    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD, query_selector=a_next_button_once, wait_for_function=failure)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    assert result["skills_count"] == 1
    (record,) = said(caplog, logging.WARNING, "Could not confirm page navigation")
    assert holds_the_class_alone(record, failure) == "Could not confirm page navigation: RuntimeError"
    nothing_loud_of_the_address(caplog)


def test_a_skill_whose_details_cannot_be_read_says_its_title_and_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch, no_waits: None) -> None:
    """The handler of the loop over the skills. It is reached when the detail page lets an error through, so the method is doubled
    to raise: the line names the skill by its title, and the skill of the result carries the class of the error."""
    failure = page_refused("Page.goto")

    async def refuses(url: str, page: Page, **keywords: Any) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(watcher, "_fetch_skill_details", refuses)
    page = Page(wait_for_selector=loads_the_container_alone, content=ONE_CARD)

    result = extract(watcher, monkeypatch, Playwright(page=page))

    (record,) = said(caplog, logging.ERROR, "Error fetching details for")
    assert holds_the_class_alone(record, failure) == f"Error fetching details for {SKILL_TITLE}: RuntimeError"
    (skill,) = result["skills"]
    assert skill["name"] == SKILL_TITLE and skill["error"] == "RuntimeError"
    nothing_loud_of_the_address(caplog)


def test_the_handler_that_closes_the_extraction_prints_the_frames_and_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The browse page does not load: the line says the class, then the frames of the error instead of a traceback, and the result
    of the extraction carries the class under ``error``."""
    failure = page_refused("Page.goto")

    result = extract(watcher, monkeypatch, Playwright(page=Page(goto=failure)))

    (record,) = said(caplog, logging.ERROR, "General error in _fetch_and_extract_all_skill_data")
    text = holds_the_class_alone(record, failure)
    lines = text.split("\n")
    assert lines[0] == "General error in _fetch_and_extract_all_skill_data: RuntimeError"
    assert lines[1] == "Traceback (most recent call last):"
    assert any("_fetch_and_extract_all_skill_data" in line for line in lines)
    assert result["error"] == "RuntimeError"
    nothing_loud_of_the_address(caplog)


def test_the_handler_of_extract_value_prints_the_frames_and_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser cannot be launched, which no handler inside the coroutine catches: ``extract_value()`` catches it."""
    failure = page_refused("Browser.launch")

    result = extract(watcher, monkeypatch, Playwright(launch=failure))

    (record,) = said(caplog, logging.ERROR, "Error in extract_value for MSAppliedSkills")
    text = holds_the_class_alone(record, failure)
    lines = text.split("\n")
    assert lines[0] == "Error in extract_value for MSAppliedSkills: RuntimeError"
    assert lines[1] == "Traceback (most recent call last):"
    assert result == {"skills_count": 0, "skills": [], "error": "RuntimeError"}
    nothing_loud_of_the_address(caplog)


def test_a_card_that_refuses_to_be_read_says_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """The handler of one card of the parsed page."""
    failure = page_refused("Card.select_one")

    assert watcher._extract_skills_with_urls_from_html(Parsed(Card(failure))) == []

    (record,) = said(caplog, logging.WARNING, "Error processing card")
    assert holds_the_class_alone(record, failure) == "Error processing card: RuntimeError"


def test_the_sample_links_of_a_page_that_gave_no_skill_are_named_by_their_key(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher) -> None:
    """The page holds cards that give no Applied Skill, and links to skills elsewhere: the watcher shows three of those links.

    It names each by the key of its address, never by the address, which can carry a key in its query.
    """
    page = BeautifulSoup(f'<nav><a href="{KEYED_PAGE}">A made-up skill</a></nav><div data-bi-name="card"><a href="/credentials/x/">Too short</a></div>', "html.parser")

    assert watcher._extract_skills_with_urls_from_html(page) == []

    (record,) = said(caplog, logging.WARNING, "Sample Applied Skills link 1:")
    text = record.getMessage()
    assert HOST not in text and KEY not in text, text
    assert text == f"Sample Applied Skills link 1: {SKILL_KEY} - Text: 'A made-up skill'"
    nothing_loud_of_the_address(caplog)


def test_a_browse_page_the_client_cannot_read_says_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, client: Client) -> None:
    """The HTTP client raises on each of its three attempts: the error came out of an HTTP library, and each line says its class."""
    client.failure = requests.exceptions.HTTPError(f"503 Server Error: Service Unavailable for url: {KEYED_PAGE}")

    assert watcher._get_browse_page_html(KEYED_PAGE) is None

    records = said(caplog, logging.ERROR, "Unexpected error fetching browse page")
    assert len(records) == 3
    for record, attempt in zip(records, (1, 2, 3), strict=True):
        assert record.getMessage() == f"Unexpected error fetching browse page (attempt {attempt}): HTTPError"
    nothing_loud_of_the_address(caplog)


def test_a_client_that_cannot_be_built_says_the_class(caplog: pytest.LogCaptureFixture, watcher: MSAppliedSkillsWatcher, monkeypatch: pytest.MonkeyPatch) -> None:
    """The client itself cannot be built inside the handler's ``try``, whose body holds a request."""
    failure = page_refused("Session")

    def no_client() -> Client:
        raise failure

    monkeypatch.setattr(ms_skills_watcher, "requests", SimpleNamespace(Session=no_client, exceptions=requests.exceptions))

    assert watcher._get_browse_page_html(KEYED_PAGE) is None

    (record,) = said(caplog, logging.ERROR, "Critical error in _get_browse_page_html")
    assert holds_the_class_alone(record, failure) == "Critical error in _get_browse_page_html: RuntimeError"
    assert said(caplog, logging.ERROR, "Failed to fetch browse page") == []
