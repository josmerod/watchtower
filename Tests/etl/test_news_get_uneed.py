"""Uneed (T-362): the scraper reads with the image's own browser, waits for the links and fails loudly without them.

Until T-362 the scraper tried a remote browser first, an old Chromium that the site answers with its challenge page
in most cycles; it came back empty, kept the previous file and exited 0, so the cycle said ``SUCCESS``.

The tests never touch the network and never launch a browser: ``sync_playwright`` is faked. They read no real
``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.etl.news import news_get_uneed as etl

ENDPOINT = "ws://browserless.test:3000"  # a fake browserless; nothing listens there
LAUNCH_ERROR = PlaywrightError("Executable doesn't exist at /nowhere/chrome.exe")  # what a failed launch of the image's browser says
GOOD = (200, "Daily Product Launches: Discover the Best New Tools | Uneed")
CHALLENGE = (403, "Just a moment...")
PAGE_HTML = "<!doctype html><html><body>what the browser got</body></html>"
DESCRIPTION = "A description long enough to be kept, well above ten characters"


# --- Fakes of the browser the ETL drives. ---


class _FakeText:
    """A paragraph of a card: only its text is read."""

    def __init__(self, text: str) -> None:
        self.text = text

    def inner_text(self) -> str:
        return self.text


class _FakeCard:
    """A node above a link: the node above it and the paragraphs it holds."""

    def __init__(self, parent: _FakeCard | None = None, paragraphs: tuple[str, ...] = ()) -> None:
        self.parent, self.paragraphs = parent, tuple(_FakeText(text) for text in paragraphs)

    def query_selector(self, selector: str) -> _FakeCard | None:
        return self.parent if selector == "xpath=.." else None

    def query_selector_all(self, selector: str) -> list[_FakeText]:
        return list(self.paragraphs) if selector == "p" else []


class _FakeLink:
    """An ``<a>`` of the page: where it points, where its name can be read and the cards above it.

    ``description_at`` is how many levels up the card with a paragraph sits (None: no paragraph anywhere); ``detached``
    is the error reading the link raises, for a link that left the page.
    """

    def __init__(self, href: str | None, text: str = "", aria_label: str | None = None, title: str | None = None, description_at: int | None = None, detached: Exception | None = None) -> None:
        self.href, self.text, self.aria_label, self.title, self.detached = href, text, aria_label, title, detached
        node: _FakeCard | None = None
        for level in range(3, 0, -1):  # built from the top down, so the link sits under the first level
            node = _FakeCard(node, (DESCRIPTION,) if description_at == level else ())
        self.card = node

    def get_attribute(self, name: str) -> str | None:
        return {"href": self.href, "aria-label": self.aria_label, "title": self.title}.get(name)

    def inner_text(self) -> str:
        if self.detached is not None:
            raise self.detached
        return self.text

    def query_selector(self, selector: str) -> _FakeCard | None:
        return self.card if selector == "xpath=.." else None

    def query_selector_all(self, selector: str) -> list[Any]:
        return []


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakePage:
    """What the site answers to one navigation after another: a status and a title each, then the links of its DOM."""

    def __init__(self, answers: list[tuple[int, str]], links: list[_FakeLink] | None = None, navigation_error: Exception | None = None) -> None:
        self.answers, self.links, self.navigation_error = answers, links or [], navigation_error
        self.navigations, self.waits, self.scripts = 0, [], []

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> _FakeResponse:
        self.navigations += 1
        if self.navigation_error is not None:
            raise self.navigation_error
        return _FakeResponse(self._answer()[0])

    def title(self) -> str:
        return self._answer()[1]

    def wait_for_selector(self, selector: str, state: str | None = None, timeout: int | None = None) -> None:
        self.waits.append((selector, state, timeout))
        if not self.links:
            raise PlaywrightTimeoutError("wait_for_selector: Timeout 20000ms exceeded.")

    def evaluate(self, script: str) -> None:
        self.scripts.append(script)

    def query_selector_all(self, selector: str) -> list[_FakeLink]:
        """What a browser answers for the selectors the ETL uses: a prefix on the href, and ``[aria-label]`` when asked."""
        prefixes = [prefix for prefix in ("/tool/", "/tools/") if f'href^="{prefix}"' in selector]
        links = [link for link in self.links if any((link.href or "").startswith(prefix) for prefix in prefixes)]
        if "[aria-label]" in selector:
            links = [link for link in links if link.aria_label is not None]
        return links

    def content(self) -> str:
        return PAGE_HTML

    def _answer(self) -> tuple[int, str]:
        return self.answers[min(self.navigations, len(self.answers)) - 1]  # the last answer repeats


class _FakeContext:
    def __init__(self, page: _FakePage, **options: Any) -> None:
        self.page, self.options = page, options

    def new_page(self) -> _FakePage:
        return self.page


class _FakeBrowser:
    """``p.chromium``: it launches unless ``launch_error`` is set, and answers over CDP unless ``remote_error`` is."""

    def __init__(self, page: _FakePage, launch_error: Exception | None = None, remote_error: Exception | None = None) -> None:
        self.page, self.launch_error, self.remote_error = page, launch_error, remote_error
        self.launches: list[bool] = []
        self.endpoints: list[str] = []
        self.contexts: list[dict[str, Any]] = []
        self.closed = False

    def launch(self, headless: bool = False) -> _FakeBrowser:
        self.launches.append(headless)
        if self.launch_error is not None:
            raise self.launch_error
        return self

    def connect_over_cdp(self, endpoint: str) -> _FakeBrowser:
        self.endpoints.append(endpoint)
        if self.remote_error is not None:
            raise self.remote_error
        return self

    def new_context(self, **options: Any) -> _FakeContext:
        self.contexts.append(options)
        return _FakeContext(self.page, **options)

    def close(self) -> None:
        self.closed = True


class _LoosePage(_FakePage):
    """A page that answers every selector with all its links: what the scraper does with whatever it is given."""

    def query_selector_all(self, selector: str) -> list[_FakeLink]:
        return list(self.links)


class _FakePlaywright:
    """``sync_playwright()`` as the ETL uses it."""

    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser = browser

    def __enter__(self) -> _FakePlaywright:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    @property
    def chromium(self) -> _FakeBrowser:
        return self.browser


# --- Fixtures and helpers ---


@pytest.fixture(autouse=True)
def _no_remote_browser(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No browserless of this machine can leak into a test; the tests of the fallback set one of their own."""
    monkeypatch.delenv("BROWSERLESS_ENDPOINT", raising=False)
    yield


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Every pause the ETL asks for, in order, without waiting."""
    sleeps: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", sleeps.append)
    yield sleeps


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    return tmp_path


def _browser(monkeypatch: pytest.MonkeyPatch, page: _FakePage, **options: Any) -> _FakeBrowser:
    """Make ``sync_playwright()`` answer a browser that serves ``page``."""
    browser = _FakeBrowser(page, **options)
    monkeypatch.setattr(etl, "sync_playwright", lambda: _FakePlaywright(browser))
    return browser


def _links() -> list[_FakeLink]:
    """Two launches (one named by its text, one by its ``aria-label`` and described two cards up), a repeat and a card with no name."""
    return [
        _FakeLink("/tool/alpha", text="Alpha\nLaunches today", aria_label="Alpha", description_at=1),
        _FakeLink("/tool/beta", aria_label="Beta", description_at=2),
        _FakeLink("/tool/alpha", text="Alpha\nLaunches today", aria_label="Alpha"),
        _FakeLink("/tool/nameless", aria_label="  ", text=""),
    ]


def _saved(root: Path) -> list[dict[str, Any]]:
    return json.loads((root / "data" / "uneed" / "uneed_latest.json").read_text(encoding="utf-8"))


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every line the ETL's logger wrote, whatever its level."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name]


# --- The run ---


def test_reads_with_the_image_browser_and_waits_for_the_links(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float]) -> None:
    page = _FakePage([GOOD], _links())
    browser = _browser(monkeypatch, page)

    etl.main()

    assert browser.launches == [True] and browser.endpoints == [] and browser.contexts == [{}] and browser.closed
    assert page.navigations == 1
    assert page.waits == [(etl.ANY_TOOL_LINK_SELECTOR, "attached", etl.LINK_TIMEOUT_MS)]
    assert page.scripts == ["window.scrollBy(0, 1000)"] * 3
    assert _no_wait == [2, 2, 2]  # the scrolls: the fixed five seconds before them are gone
    saved = _saved(root)
    assert [(item["name"], item["url"], item["tagline"]) for item in saved] == [
        ("Alpha", "https://www.uneed.best/tool/alpha", DESCRIPTION),
        ("Beta", "https://www.uneed.best/tool/beta", DESCRIPTION),
    ]
    assert {key: value for key, value in saved[0].items() if key not in ("featured_at", "created_at")} == {
        "id": "uneed_product_0",
        "name": "Alpha",
        "tagline": DESCRIPTION,
        "description": DESCRIPTION,
        "url": "https://www.uneed.best/tool/alpha",
        "website": "https://www.uneed.best/tool/alpha",
        "votes_count": 0,
        "platform": "uneed.best",
        "data_source": "uneed_scrape_playwright",
        "topics": ["tech", "tools"],
    }
    dated = list((root / "data" / "uneed").glob("uneed_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved
    assert not (root / "logs" / etl.DEBUG_HTML_NAME).exists()


def test_tries_again_after_the_challenge_page(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float]) -> None:
    page = _FakePage([CHALLENGE, GOOD], _links())
    _browser(monkeypatch, page)

    etl.main()

    assert page.navigations == 2
    assert _no_wait[:1] == [etl.RETRY_PAUSE_SECONDS]
    assert [item["name"] for item in _saved(root)] == ["Alpha", "Beta"]


def test_fails_loudly_when_the_site_keeps_serving_its_challenge(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float]) -> None:
    previous = root / "data" / "uneed" / "uneed_latest.json"
    previous.parent.mkdir(parents=True)
    previous.write_text('[{"name": "yesterday"}]', encoding="utf-8")
    page = _FakePage([CHALLENGE], [])
    _browser(monkeypatch, page)

    with pytest.raises(RuntimeError, match="No products scraped"):
        etl.main()

    assert page.navigations == 2 and page.waits == [] and page.scripts == []  # nothing to wait for, nothing to scroll
    assert _no_wait == [etl.RETRY_PAUSE_SECONDS]
    assert previous.read_text(encoding="utf-8") == '[{"name": "yesterday"}]'
    assert [path.name for path in previous.parent.iterdir()] == ["uneed_latest.json"]  # no dated copy of a failure
    assert (root / "logs" / etl.DEBUG_HTML_NAME).read_text(encoding="utf-8") == PAGE_HTML  # what the browser got


def test_fails_loudly_when_a_served_page_holds_no_link(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float]) -> None:
    """The page came, but its markup changed: nothing to read, and the run says so instead of exiting 0."""
    page = _FakePage([GOOD], [])
    _browser(monkeypatch, page)

    with pytest.raises(RuntimeError, match="No products scraped"):
        etl.main()

    assert page.waits == [(etl.ANY_TOOL_LINK_SELECTOR, "attached", etl.LINK_TIMEOUT_MS)]
    assert not (root / "data" / "uneed").exists()
    assert (root / "logs" / etl.DEBUG_HTML_NAME).read_text(encoding="utf-8") == PAGE_HTML


def test_fails_loudly_when_the_links_are_no_launch_cards(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The page came with links to tools, but none is a launch card: the markup may have changed.

    Nothing is invented from the other links, and the log says what the page held.
    """
    page = _FakePage([GOOD], [_FakeLink("/tool/animatedwebs", text="#AnimatedWebs", description_at=1), _FakeLink("/tool/directorylaunch", text="#DirectoryLaunch", description_at=1)])
    _browser(monkeypatch, page)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="No products scraped"):
        etl.main()

    warnings = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING]
    assert any("2 links to a tool but not one launch card" in line for line in warnings)
    assert not (root / "data" / "uneed").exists()
    assert (root / "logs" / etl.DEBUG_HTML_NAME).read_text(encoding="utf-8") == PAGE_HTML


def test_falls_back_to_the_remote_browser_when_the_image_browser_cannot_launch(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """A machine without the image's Chromium: the remote browser, with the context the ETL always gave it."""
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    page = _FakePage([GOOD], _links())
    browser = _browser(monkeypatch, page, launch_error=LAUNCH_ERROR)

    etl.main()

    assert browser.endpoints == [ENDPOINT] and browser.closed
    assert browser.contexts == [{"viewport": {"width": 1920, "height": 1080}, "user_agent": etl.SCRAPER_DEFAULT_USER_AGENT}]
    assert [item["name"] for item in _saved(root)] == ["Alpha", "Beta"]
    assert f"Could not launch the local browser (Error: {LAUNCH_ERROR}). Falling back to the remote one." in _lines(caplog)  # the first line of the error: why the run went elsewhere
    assert ENDPOINT not in caplog.text


@pytest.mark.parametrize(("launch_error", "named"), [(PlaywrightError(f"{LAUNCH_ERROR}\nLooks like Playwright was just installed or updated."), f"Error: {LAUNCH_ERROR}"), (PlaywrightError(""), "Error")], ids=["two_lines", "no_message"])
def test_the_launch_warning_holds_the_first_line_of_the_local_error_and_no_more(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture, launch_error: Exception, named: str) -> None:
    """What a failed local launch says reaches the log on its first line alone.

    That line names an executable of this machine. The rest of Playwright's message is a box of advice, and nothing is read from a
    remote browser at that point, whose address is what must not reach the log.
    """
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    browser = _browser(monkeypatch, _FakePage([GOOD], _links()), launch_error=launch_error)

    etl.main()

    assert f"Could not launch the local browser ({named}). Falling back to the remote one." in _lines(caplog)
    assert "Looks like Playwright" not in caplog.text and ENDPOINT not in caplog.text
    assert browser.endpoints == [ENDPOINT] and browser.closed


def test_an_unreachable_remote_browser_ends_the_run_without_its_address(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    _browser(monkeypatch, _FakePage([GOOD], _links()), launch_error=LAUNCH_ERROR, remote_error=PlaywrightError(f"connect_over_cdp: {ENDPOINT} refused"))

    with pytest.raises(RuntimeError, match="remote browser could not be reached") as caught:
        etl.main()

    assert ENDPOINT not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__
    assert f"Could not launch the local browser (Error: {LAUNCH_ERROR}). Falling back to the remote one." in _lines(caplog)  # said before the remote browser was asked
    assert ENDPOINT not in caplog.text
    assert not (root / "data" / "uneed").exists()


def test_a_failed_navigation_ends_the_run_with_an_error(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float]) -> None:
    """A navigation that raises is a failed run, not an empty one."""
    page = _FakePage([GOOD], _links(), navigation_error=PlaywrightError("Page.goto: Timeout 60000ms exceeded."))
    browser = _browser(monkeypatch, page)

    with pytest.raises(PlaywrightError, match="Timeout 60000ms"):
        etl.main()

    assert browser.closed and not (root / "data" / "uneed").exists()


# --- What a page yields ---


def test_only_the_launch_cards_are_products(monkeypatch: pytest.MonkeyPatch, _no_wait: list[float]) -> None:
    """What else links to a tool is not a launch.

    The home page also links ``/tool/<slug>`` from the tags inside the community posts of its sidebar (the post's own
    text would pass for a description) and from a second link some cards carry. Until T-362 both came out as products.
    """
    post_tag = _FakeLink("/tool/animatedwebs", text="#AnimatedWebs", description_at=1)
    page = _FakePage(
        [GOOD],
        [
            post_tag,
            _FakeLink("/tool/jubs", aria_label="Jubs", description_at=1),
            _FakeLink("/tool/jubs"),  # the second link of the card of Jubs, with no label of its own
            _FakeLink("/tool/mileseat", aria_label="MileSeat", description_at=1),
        ],
    )
    _browser(monkeypatch, page)

    assert etl.UneedScraper().scrape() == [
        {"name": "Jubs", "url": "https://www.uneed.best/tool/jubs", "description": DESCRIPTION, "source": "uneed.best"},
        {"name": "MileSeat", "url": "https://www.uneed.best/tool/mileseat", "description": DESCRIPTION, "source": "uneed.best"},
    ]


def test_extraction_reads_the_name_from_the_link_and_the_description_from_the_cards_above(monkeypatch: pytest.MonkeyPatch, _no_wait: list[float]) -> None:
    """A card's name: its text, else its ``aria-label``, else its title; a card with none of the three is left out."""
    page = _FakePage(
        [GOOD],
        [
            _FakeLink("/tool/by-text", text="By text\nsecond line", aria_label="Not read while the link has text", description_at=3),
            _FakeLink("/tool/by-aria", aria_label="By aria"),
            _FakeLink("/tool/by-title", aria_label="", title="By title"),
            _FakeLink("/tool/nameless", aria_label="   "),
            _FakeLink("/tool/by-text", text="By text\nsecond line", aria_label="Not read while the link has text"),
        ],
    )
    _browser(monkeypatch, page)

    assert etl.UneedScraper().scrape(max_products=50) == [
        {"name": "By text", "url": "https://www.uneed.best/tool/by-text", "description": DESCRIPTION, "source": "uneed.best"},
        {"name": "By aria", "url": "https://www.uneed.best/tool/by-aria", "description": "", "source": "uneed.best"},
        {"name": "By title", "url": "https://www.uneed.best/tool/by-title", "description": "", "source": "uneed.best"},
    ]


def test_extraction_stops_at_the_limit_and_reads_the_older_link_pattern(monkeypatch: pytest.MonkeyPatch, _no_wait: list[float]) -> None:
    three = ["/tool/one", "/tool/two", "/tool/three"]
    _browser(monkeypatch, _FakePage([GOOD], [_FakeLink(href, aria_label=href.rsplit("/", 1)[-1].title()) for href in three]))
    assert [product["name"] for product in etl.UneedScraper().scrape(max_products=2)] == ["One", "Two"]

    _browser(monkeypatch, _FakePage([GOOD], [_FakeLink("/tools/old", aria_label="Old", description_at=1)]))
    assert [product["url"] for product in etl.UneedScraper().scrape()] == ["https://www.uneed.best/tools/old"]


def test_a_link_that_leaves_the_page_costs_only_that_link(monkeypatch: pytest.MonkeyPatch, _no_wait: list[float]) -> None:
    """A link the page changed under the scraper, and one without an address: the rest of the page is still read."""
    page = _LoosePage([GOOD], [_FakeLink("/tool/first", aria_label="First"), _FakeLink("/tool/gone", aria_label="Gone", detached=PlaywrightError("Element is not attached to the DOM")), _FakeLink(None, aria_label="No address"), _FakeLink("/tool/last", aria_label="Last")])
    _browser(monkeypatch, page)

    assert [product["name"] for product in etl.UneedScraper().scrape()] == ["First", "Last"]


def test_process_data_drops_a_record_it_cannot_read() -> None:
    processed = etl.process_data([{"name": "Kept", "url": "https://www.uneed.best/tool/kept", "description": ""}, {"url": "https://www.uneed.best/tool/nameless"}])

    (record,) = processed
    assert record["featured_at"] == record["created_at"] and record["created_at"].endswith("+00:00")  # one time for the whole run
    assert {key: value for key, value in record.items() if key not in ("featured_at", "created_at")} == {
        "id": "uneed_product_0",
        "name": "Kept",
        "tagline": "",
        "description": "",
        "url": "https://www.uneed.best/tool/kept",
        "website": "https://www.uneed.best/tool/kept",
        "votes_count": 0,
        "platform": "uneed.best",
        "data_source": "uneed_scrape_playwright",
        "topics": ["tech", "tools"],
    }


# --- What the log says when something fails: the type of the error, never its message, which may quote an address (T-397) ---


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


class _Unreadable(dict):
    """A record no reader can look at: every lookup raises, with the address in the message."""

    def __getitem__(self, key: str) -> Any:
        raise KeyError(MARK)


def test_the_line_of_a_product_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """The line interpolated the error of the record. It names its type: the message quotes what the page carried."""
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    processed = etl.process_data([{"name": "Kept", "url": "https://example.test/tool/kept", "description": ""}, _Unreadable(name="Lost")])

    assert [record["name"] for record in processed] == ["Kept"]
    assert _lines(caplog) == ["Error processing item 1: KeyError"]
    assert MARK not in caplog.text


def test_the_lines_of_a_run_that_reads_nothing_and_cannot_keep_the_page_name_the_types_of_the_errors_and_never_their_messages(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The page cannot be kept for the next look: the line of the dump and the line of the run name the type of each error."""

    def refusing_open(*_: Any, **__: Any) -> Any:
        raise OSError(MARK)

    _browser(monkeypatch, _FakePage([GOOD], []))
    monkeypatch.setattr(etl, "open", refusing_open, raising=False)  # the ``open`` the module calls is the builtin
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(RuntimeError, match="No products scraped"):
        etl.main()

    assert _lines(caplog) == [f"No product link in the page after {etl.LINK_TIMEOUT_MS // 1000} s", "No products scraped.", "Debug HTML dump failed: OSError", "ETL failed: RuntimeError"]
    assert MARK not in caplog.text


def test_the_line_of_the_run_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: list[float], caplog: pytest.LogCaptureFixture) -> None:
    """The navigation fails with the address in the message of its error: the line of the run names the type alone."""
    _browser(monkeypatch, _FakePage([GOOD], _links(), navigation_error=PlaywrightError(MARK)))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(PlaywrightError):
        etl.main()

    assert _lines(caplog) == ["ETL failed: Error"]
    assert MARK not in caplog.text
