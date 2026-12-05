"""Replicate Explore (T-363): the scraper reads with the image's own browser, waits for the model links and fails loudly without them.

Until T-363 the scraper went to a remote browser first, an old Chromium with which the page reached ``networkidle`` one load in two: the other load timed
out at 60 s, the script logged the error, returned an empty list, kept the previous file and exited 0, so the cycle said ``SUCCESS``. It also printed the
address of that browser into the common log.

The tests never touch the network and never launch a browser: ``sync_playwright`` is faked. They read no real ``data/``: the project root is ``tmp_path``.
The ETL waits through the page (``wait_for_timeout``), which the fake records, so there is no sleep to replace.
"""

from __future__ import annotations

import json
import logging
import traceback
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.etl.ai_platforms import replicate_explore_playwright_etl as etl

ENDPOINT = "ws://browserless.test:3000"  # a fake browserless; nothing listens there
EXPLORE_URL = "https://replicate.com/explore"
# A model link points to /<owner>/<model>: root-relative, with a second "/" after the first. The links of the header (/explore, /blog, /docs) have one
# segment, and CSS cannot count segments, so the wait is an XPath.
MODEL_LINK_SELECTOR = 'xpath=.//a[starts-with(@href, "/") and contains(substring-after(@href, "/"), "/")]'
NO_MODELS = "No Replicate models found: nothing was saved and the previous file is kept"
GOTO = ("goto", EXPLORE_URL, "domcontentloaded", 60000)
WAIT = ("wait_for_selector", MODEL_LINK_SELECTOR, "attached", 20000)
SCROLLS = [("wheel", 0, 1000), ("wait_for_timeout", 800)] * 6  # six scrolls of 1000 px, 800 ms apart
QUERY = ("query_selector_all", "a[href*='/']")
NO_LINK_WARNING = "No model link in the page after 20 s"
LAUNCH_ERROR = PlaywrightError("Executable doesn't exist at /nowhere/chrome.exe")


# --- Fakes of the browser the ETL drives. ---


class _FakeLink:
    """An ``<a>`` of the page: where it points and its text. ``detached`` is the error reading it raises, for a link that left the page."""

    def __init__(self, href: str | None, text: str = "", detached: Exception | None = None) -> None:
        self.href, self.text, self.detached = href, text, detached

    def get_attribute(self, name: str) -> str | None:
        return self.href if name == "href" else None

    def inner_text(self) -> str:
        if self.detached is not None:
            raise self.detached
        return self.text


def _matching(selector: str, links: list[_FakeLink]) -> list[_FakeLink]:
    """What a browser answers for the two selectors the ETL uses; any other is refused, so one nobody checked cannot pass.

    A model link points to ``/<owner>/<model>``: root-relative, with a second ``/`` after the first. The links of the header (``/explore``, ``/blog``) have none.
    """
    if selector == "a[href*='/']":
        return [link for link in links if "/" in (link.href or "")]
    if selector == MODEL_LINK_SELECTOR:
        return [link for link in links if (href := link.href or "").startswith("/") and "/" in href[1:]]
    raise AssertionError(f"the fake browser knows no selector {selector!r}")


class _FakeMouse:
    """The mouse of the page: the wheel scrolls it."""

    def __init__(self, events: list[tuple[Any, ...]]) -> None:
        self._events = events

    def wheel(self, dx: int, dy: int) -> None:
        self._events.append(("wheel", dx, dy))


class _FakePage:
    """What the site answers: its links, a navigation that raises, a wait for the links that times out. Every call is recorded, in order."""

    def __init__(self, links: list[_FakeLink], navigation_error: Exception | None = None, wait_times_out: bool = False) -> None:
        self.links, self.navigation_error, self.wait_times_out = links, navigation_error, wait_times_out
        self.events: list[tuple[Any, ...]] = []
        self.mouse = _FakeMouse(self.events)
        self.closed = False

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> None:
        self.events.append(("goto", url, wait_until, timeout))
        if self.navigation_error is not None:
            raise self.navigation_error

    def wait_for_selector(self, selector: str, state: str | None = None, timeout: int | None = None) -> None:
        self.events.append(("wait_for_selector", selector, state, timeout))
        if self.wait_times_out or not _matching(selector, self.links):
            raise PlaywrightTimeoutError("wait_for_selector: Timeout 20000ms exceeded.")

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.events.append(("wait_for_timeout", milliseconds))

    def query_selector_all(self, selector: str) -> list[_FakeLink]:
        self.events.append(("query_selector_all", selector))
        return _matching(selector, self.links)

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self.page = page

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        pass


class _FakeBrowser:
    """``p.chromium`` and the browser it gives: it launches unless ``launch_error`` is set, and answers over CDP unless ``remote_error`` is."""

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
        return _FakeContext(self.page)

    def close(self) -> None:
        self.closed = True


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
def _every_line(caplog: pytest.LogCaptureFixture) -> None:
    """Capture the ETL's logger from DEBUG up: an address printed at any level is caught."""
    caplog.set_level(logging.DEBUG, logger="ReplicateExploreETL")


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    return tmp_path


def _browser(monkeypatch: pytest.MonkeyPatch, page: _FakePage, **options: Any) -> _FakeBrowser:
    """Make ``sync_playwright()`` answer a browser that serves ``page``."""
    browser = _FakeBrowser(page, **options)
    monkeypatch.setattr(etl, "sync_playwright", lambda: _FakePlaywright(browser))
    return browser


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every line the ETL's logger wrote, whatever its level."""
    return [record.getMessage() for record in caplog.records if record.name == "ReplicateExploreETL"]


def _model(qualified_name: str, text: str | None = None, **kwargs: Any) -> _FakeLink:
    """A link to a model, ``/<owner>/<model>``, named after the model unless ``text`` says otherwise."""
    return _FakeLink(f"/{qualified_name}", qualified_name.rsplit("/", 1)[-1] if text is None else text, **kwargs)


# What the header and the footer of the page link (as served on 2026-12-05): one segment each, or another site. None is a model.
HEADER = [
    _FakeLink("/", text="Replicate"),
    _FakeLink("/explore", text="Explore"),
    _FakeLink("/collections", text="Collections"),
    _FakeLink("/docs", text="Docs"),
    _FakeLink("/blog", text="Blog"),
    _FakeLink("/pricing", text="Pricing"),
    _FakeLink("/signin", text="Sign in"),
    _FakeLink("/about#join-us", text="About"),
    _FakeLink("https://github.com/replicate", text="GitHub"),
    _FakeLink(None, text="No address"),
]


def _latest(root: Path) -> Path:
    return root / "data" / "ai_platforms" / "replicate_explore_latest.json"


def _saved(root: Path) -> list[dict[str, Any]]:
    """What the run wrote to its latest file."""
    return json.loads(_latest(root).read_text(encoding="utf-8"))


def _names(root: Path) -> list[str]:
    return [item["qualified_name"] for item in _saved(root)]


def _items(*models: tuple[str, str]) -> list[dict[str, Any]]:
    """The items the ETL writes for ``(qualified name, display)`` pairs, without ``fetched_at``."""
    return [{"qualified_name": name, "display": text, "url": f"https://replicate.com/{name}", "platform": "replicate", "content_type": "model"} for name, text in models]


def _without_time(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in item.items() if key != "fetched_at"} for item in items]


# --- The run ---


def test_reads_with_the_image_browser_and_waits_for_the_links(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    page = _FakePage([*HEADER, _model("black-forest-labs/flux-3", text="Flux 3"), _model("prunaai/p-image-upscale", text="P-Image Upscale")])
    browser = _browser(monkeypatch, page)

    etl.main()

    assert browser.launches == [True] and browser.endpoints == [] and browser.contexts == [{}] and browser.closed
    assert page.events == [GOTO, WAIT, *SCROLLS, QUERY]
    assert NO_LINK_WARNING not in _lines(caplog)  # a model link satisfied the wait
    saved = _saved(root)
    assert _without_time(saved) == _items(("black-forest-labs/flux-3", "Flux 3"), ("prunaai/p-image-upscale", "P-Image Upscale"))
    assert "fetched_at" in saved[0] and saved[1]["fetched_at"].endswith("+00:00")  # one field of today's item, kept
    assert all(datetime.fromisoformat(item["fetched_at"]).utcoffset() == timedelta(0) for item in saved)
    dated = list(_latest(root).parent.glob("replicate_explore_2*.json"))
    assert len(dated) == 1 and dated[0].read_bytes() == _latest(root).read_bytes()  # the dated copy says what the latest file says


def test_the_image_browser_comes_first_even_when_a_remote_one_is_configured(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The remote browser is configured on this machine: the local one is still the one that reads, and the run never goes to it."""
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    page = _FakePage([_model("minimax/h3-lite")])
    browser = _browser(monkeypatch, page)

    etl.main()

    assert browser.launches == [True] and browser.endpoints == [] and browser.contexts == [{}] and browser.closed
    assert _names(root) == ["minimax/h3-lite"]
    assert ENDPOINT not in caplog.text


def test_falls_back_to_the_remote_browser_when_the_image_browser_cannot_launch(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A machine without the image's Chromium: the remote browser, with the same default context the local one gets."""
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    page = _FakePage([_model("minimax/h3-lite"), _model("minimax/h3-highspeed")])
    browser = _browser(monkeypatch, page, launch_error=LAUNCH_ERROR)

    etl.main()

    assert browser.launches == [True] and browser.endpoints == [ENDPOINT] and browser.contexts == [{}] and browser.closed
    assert page.events == [GOTO, WAIT, *SCROLLS, QUERY]
    assert _names(root) == ["minimax/h3-lite", "minimax/h3-highspeed"]
    assert f"Could not launch the local browser (Error: {LAUNCH_ERROR})" in _lines(caplog)  # the first line of the error: why the run went elsewhere
    assert ENDPOINT not in caplog.text


@pytest.mark.parametrize(("launch_error", "named"), [(PlaywrightError(f"{LAUNCH_ERROR}\nLooks like Playwright was just installed or updated."), f"Error: {LAUNCH_ERROR}"), (PlaywrightError(""), "Error")], ids=["two_lines", "no_message"])
def test_the_launch_warning_holds_the_first_line_of_the_local_error_and_no_more(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, launch_error: Exception, named: str) -> None:
    """What a failed local launch says reaches the log on its first line alone.

    That line names an executable of this machine. The rest of Playwright's message is a box of advice, and nothing is read from a
    remote browser at that point, whose address is what must not reach the log.
    """
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    browser = _browser(monkeypatch, _FakePage([_model("minimax/h3-lite")]), launch_error=launch_error)

    etl.main()

    assert f"Could not launch the local browser ({named})" in _lines(caplog)
    assert "Looks like Playwright" not in caplog.text and ENDPOINT not in caplog.text
    assert browser.endpoints == [ENDPOINT] and browser.closed


def test_an_unreachable_remote_browser_ends_the_run_without_its_address(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    remote_error = PlaywrightError(f"connect_over_cdp: {ENDPOINT} refused")  # what Playwright says: the address is in its message
    browser = _browser(monkeypatch, _FakePage([_model("minimax/h3-lite")]), launch_error=LAUNCH_ERROR, remote_error=remote_error)

    with pytest.raises(RuntimeError, match="remote browser could not be reached") as caught:
        etl.main()

    assert str(caught.value) == f"The local browser could not be launched ({type(LAUNCH_ERROR).__name__}) and the remote browser could not be reached ({type(remote_error).__name__})"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__  # the error it wraps travels nowhere
    assert ENDPOINT not in "".join(traceback.format_exception(caught.value))  # not even in what the failing run prints
    assert ENDPOINT not in caplog.text
    assert browser.endpoints == [ENDPOINT] and not browser.closed  # asked once; there was never a browser to close
    assert not (root / "data").exists()


def test_without_a_remote_browser_a_launch_that_fails_ends_the_run_naming_the_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """No browserless configured and no Chromium to launch: the run ends, and it says which error it was."""
    browser = _browser(monkeypatch, _FakePage([_model("minimax/h3-lite")]), launch_error=LAUNCH_ERROR)

    with pytest.raises(RuntimeError) as caught:
        etl.main()

    assert str(caught.value) == f"The local browser could not be launched ({type(LAUNCH_ERROR).__name__}) and BROWSERLESS_ENDPOINT is not set: no remote browser to fall back to"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert f"Could not launch the local browser (Error: {LAUNCH_ERROR})" in _lines(caplog)  # the warning said what is missing before the run ended
    assert browser.launches == [True] and browser.endpoints == [] and not browser.closed
    assert not (root / "data").exists()


def test_a_failed_navigation_ends_the_run_with_an_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A navigation that raises is a failed run, not an empty one."""
    navigation_error = PlaywrightError("Page.goto: Timeout 60000ms exceeded.")
    page = _FakePage([_model("minimax/h3-lite")], navigation_error=navigation_error)
    browser = _browser(monkeypatch, page)

    with pytest.raises(PlaywrightError, match="Timeout 60000ms") as caught:
        etl.main()

    assert caught.value is navigation_error
    assert page.events == [GOTO] and browser.closed  # nothing to wait for, nothing to scroll
    assert f"Replicate Explore ETL failed ({type(navigation_error).__name__})" in _lines(caplog)  # the common log gets the failure, with the type
    assert not (root / "data").exists()


def test_fails_loudly_when_a_served_page_holds_no_model_link_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The page came, and its header with it, but not one link to a model: the run says so instead of exiting 0, and writes nothing.

    The previous file stays as it was, byte for byte, and no dated copy records the failure.
    """
    previous = _latest(root)
    previous.parent.mkdir(parents=True)
    before = b'[{"qualified_name": "yesterday/model",  "display":"Model"}]\r\n\xe9'  # not what this ETL would write
    previous.write_bytes(before)
    older_copy = previous.parent / "replicate_explore_20261204_101500.json"
    older_copy.write_bytes(b"[]")
    page = _FakePage(list(HEADER))
    browser = _browser(monkeypatch, page)

    with pytest.raises(RuntimeError) as caught:
        etl.main()

    assert str(caught.value) == NO_MODELS
    assert page.events == [GOTO, WAIT, *SCROLLS, QUERY] and browser.closed  # waited for and read before the run said so
    assert previous.read_bytes() == before
    assert sorted(path.name for path in previous.parent.iterdir()) == sorted([previous.name, older_copy.name])
    lines = _lines(caplog)
    assert NO_LINK_WARNING in lines and NO_MODELS in lines  # the header alone does not satisfy the wait
    assert "Replicate Explore ETL failed (RuntimeError)" in lines


def test_a_wait_for_the_links_that_times_out_is_a_warning_not_a_failure(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The wait gave up and the page still lists its models: the run reads them and ends well, with a warning."""
    page = _FakePage([_model("minimax/h3-lite")], wait_times_out=True)
    browser = _browser(monkeypatch, page)

    etl.main()

    assert page.events == [GOTO, WAIT, *SCROLLS, QUERY] and browser.closed
    assert _names(root) == ["minimax/h3-lite"]
    assert NO_LINK_WARNING in _lines(caplog) and not [line for line in _lines(caplog) if line.startswith("Replicate Explore ETL failed")]


def test_an_empty_list_saves_nothing(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    etl.save_replicate_explore([])

    assert not (root / "data").exists()
    assert "No Replicate explore items to save" in _lines(caplog)


# --- What a page yields ---


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/black-forest-labs/flux-3", "black-forest-labs/flux-3"),
        ("/minimax/h3-lite/", "minimax/h3-lite"),  # a trailing slash
        ("//minimax/h3-lite", "minimax/h3-lite"),  # every leading slash
        ("/black-forest-labs/flux-3/versions/abc", "black-forest-labs/flux-3"),  # a version: the model is the link
        ("/minimax/h3-lite?ref=explore", "minimax/h3-lite?ref=explore"),  # today's rule keeps a query string, and it stays unchanged (T-363)
        ("/explore", None),  # one segment: the header
        ("/", None),
        ("//minimax", None),
        ("/minimax//", None),  # no model
        ("", None),
        ("minimax/h3-lite", None),  # not root-relative
        ("https://replicate.com/minimax/h3-lite", None),
    ],
)
def test_normalize_model_link(href: str, expected: str | None) -> None:
    assert etl._normalize_model_link(href) == expected


def test_the_links_that_are_not_a_model_are_left_out(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The header (one segment, or another site), a page under /explore, and a two-segment link whose card only says a word of the menu."""
    page = _FakePage(
        [
            *HEADER,
            _FakeLink("/explore/trending", text="Trending"),
            _model("black-forest-labs/flux-3"),
            *[_model(f"owner-{number}/model-{number}", text=word) for number, word in enumerate(["Explore", "BLOG", "Docs", "pricing"])],
        ]
    )
    _browser(monkeypatch, page)

    etl.main()

    assert _names(root) == ["black-forest-labs/flux-3"]


def test_a_model_linked_twice_is_listed_once(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A card links its model and the page links it again under another text: one item, the first one read."""
    page = _FakePage([_model("black-forest-labs/flux-3", text="Flux 3\nblack-forest-labs"), _model("black-forest-labs/flux-3/", text="black-forest-labs"), _model("minimax/h3-lite")])
    _browser(monkeypatch, page)

    etl.main()

    assert [(item["qualified_name"], item["display"]) for item in _saved(root)] == [("black-forest-labs/flux-3", "Flux 3\nblack-forest-labs"), ("minimax/h3-lite", "h3-lite")]


def test_stops_at_the_limit(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    many = [_model(f"owner-{index // 20}/model-{index:03d}") for index in range(103)]
    _browser(monkeypatch, _FakePage(many))

    assert len(etl.fetch_replicate_explore(max_items=2)) == 2

    etl.main()  # the run keeps a hundred, the first ones the page lists

    saved = _saved(root)
    assert len(saved) == 100 and [saved[0]["qualified_name"], saved[-1]["qualified_name"]] == ["owner-0/model-000", "owner-4/model-099"]


def test_a_link_that_leaves_the_page_costs_only_that_link(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A link the page changed under the scraper: only that one is lost, and the rest of the page is still read."""
    page = _FakePage([_model("minimax/h3-lite"), _model("black-forest-labs/flux-3", detached=PlaywrightError("Element is not attached to the DOM")), _model("prunaai/p-image-upscale")])
    _browser(monkeypatch, page)

    etl.main()

    assert _names(root) == ["minimax/h3-lite", "prunaai/p-image-upscale"]
