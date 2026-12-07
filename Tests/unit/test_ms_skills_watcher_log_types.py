"""What the Microsoft skills watcher says of an error (T-474): the class of the error, never a message that can carry an address.

The watcher reads the catalog of Applied Skills with a browser, page by page and then skill by skill. The error a browser
raises repeats the address of the page it could not read, and the address of a page can carry a key in its query. Sixteen
lines wrote the exception as it was, four put it into the result, and ten named the skill by the address of its page.

Each handler is made to fail the way the code reaches it: doubles of the page, of the browser, of the HTTP client and of
the parsed page, all in Tests/unit/ms_skills_watcher_support.py. Never a real browser, never a request. A local error keeps
its message. The lines at INFO and DEBUG that name a skill by its address are not read here: the walker reads addresses at
WARNING and above alone.
"""

import logging
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.watchers import ms_skills_watcher
from src.watchers.ms_skills_watcher import MSAppliedSkillsWatcher
from Tests.conftest import run_coroutine
from Tests.unit.ms_skills_watcher_support import (
    HOST,
    KEY,
    KEYED_PAGE,
    NO_CARDS,
    ONE_CARD,
    SKILL_KEY,
    SKILL_TITLE,
    Button,
    Card,
    Client,
    Page,
    Parsed,
    Playwright,
    client,
    every_line,
    extract,
    holds_the_class_alone,
    loads_the_container_alone,
    no_waits,
    nothing_loud_of_the_address,
    page_refused,
    said,
    watcher,
)

__all__ = ["every_line"]  # the autouse fixture of the support module reaches this module by its import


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
