"""What the modules of ``src/etl/goldigging`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the request is
doubled: ``requests.get``, the browser or the scraper raises an error whose message holds a made-up address with a made-up
key. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line names
the class of the error; and the run ends as it ended before (the same exception, the same exit code). The line of a wrapper
that exits without raising the error again carries the frames of the error, where its traceback used to be printed.

The loop of Gumroad over the offsets is read here too (T-414): an offset that gives nothing is asked three times, with a second
of pause before each new ask, and the third ends the reading with an error that names the offset and what was read until then.

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
no browser is launched, and every file a module writes goes to tmp_path, never data/.
"""

import asyncio
import json
import logging
import os
import sys
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Callable, NamedTuple, NoReturn, TypeVar
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from yt_dlp.utils import DownloadError

import src.etl.base as etl_base
import src.etl.previous_file as previous_file
from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as s
from src.etl.goldigging import abtorrents_etl as abtorrents
from src.etl.goldigging import audible_releases_etl as audible
from src.etl.goldigging import epic_free_games_etl as epic
from src.etl.goldigging import goldigging_coursera_courses as coursera
from src.etl.goldigging import goldigging_deeplearningai_courses as deeplearningai
from src.etl.goldigging import goldigging_pluralsight_courses as pluralsight
from src.etl.goldigging import goldigging_scavenging_etl as scavenging
from src.etl.goldigging import goldigging_youtube_posts as youtube
from src.etl.goldigging import gumroad_scraper_etl as gumroad
from src.etl.goldigging import humble_books_etl as books_etl
from src.etl.goldigging import viajeros_piratas_etl as viajeros
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

_Mistake = TypeVar("_Mistake", bound=BaseException)


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer(address: str = ADDRESS) -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(address).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def refused(address: str = ADDRESS, status: int = 503) -> requests.exceptions.HTTPError:
    """The error ``raise_for_status`` leaves for a ``status``: its message repeats the whole address that was asked for."""
    answer = requests.Response()
    answer.status_code = status
    answer.reason = "Service Unavailable"
    answer.url = address
    with pytest.raises(requests.exceptions.HTTPError) as caught:
        answer.raise_for_status()
    return caught.value


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the outermost call first and the most recent call last, as a traceback prints them."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


def a_local_error() -> ValueError:
    """An error of the parser, whose message names no address."""
    return raised(ValueError("the answer holds no price"))


def an_error_naming_the_address() -> ValueError:
    """A local error whose message quotes the address that was asked for, the key included."""
    return raised(ValueError(f"the answer of {ADDRESS} is not a list"))


def over_a_request_error() -> KeyError:
    """A local error raised while the error of a request was being handled: the chain holds the two."""
    try:
        raise no_answer()
    except requests.exceptions.ConnectionError as request_error:
        with pytest.raises(KeyError) as caught:
            raise KeyError("prices") from request_error
        return caught.value


THREE_WAYS = pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])


# --- Humble books: a bundle whose page cannot be read costs that bundle alone ---#


def _two_bundles(_html: str) -> list[books_etl.HumbleBundle]:
    """Two active bundles whose pages live at made-up addresses that carry the key, in place of what the parser of the index reads."""
    return [
        books_etl.HumbleBundle(title="Tech Bundle A", url=ADDRESS, humble_url="", formats=["ebook"], starts_at=None, ends_at=None),
        books_etl.HumbleBundle(title="Book Bundle B", url=f"{ADDRESS}&page=2", humble_url="", formats=["ebook"], starts_at=None, ends_at=None),
    ]


def _etl(monkeypatch: pytest.MonkeyPatch, where: Path) -> books_etl.HumbleBooksETL:
    """The ETL as its class builds it, its folders under ``where`` (``_Settings``, below): the base class gives it its logger, and the tests
    read that name off the instance instead of typing it (T-491)."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(where))
    return books_etl.HumbleBooksETL()


def test_a_bundle_page_that_cannot_be_loaded_is_logged_by_its_title_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract`` named the bundle by its address, the key included, and quoted the error of the request. The other bundle is still read."""
    asked: list[str] = []

    def answering(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> requests.Response:
        asked.append(url)
        if url == ADDRESS:
            raise no_answer()
        answer = requests.Response()
        answer.status_code = 200
        answer._content = b"<h2>Active Bundles</h2>"
        return answer

    monkeypatch.setattr(books_etl.requests, "get", answering)
    monkeypatch.setattr(books_etl, "parse_active_bundles", _two_bundles)
    monkeypatch.setattr(books_etl.time, "sleep", lambda seconds: None)

    etl = _etl(monkeypatch, tmp_path)
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        pages = etl.extract()

    assert asked == [books_etl.INDEX_URL, ADDRESS, f"{ADDRESS}&page=2"]  # the request that failed was the page of the first bundle
    assert [page.bundle.title for page in pages] == ["Book Bundle B"]  # the run goes on: the failed bundle costs that bundle alone
    assert [line.message for line in s.loud(caplog, etl.logger.name)] == ["Failed to fetch bundle Tech Bundle A: ConnectionError"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_bundle_page_that_cannot_be_parsed_is_logged_by_its_title_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``transform`` says a local error of the parser by its class and its message; it printed the exception as it was, and named the bundle by its address."""
    first, second = _two_bundles("")
    real_parse = books_etl.parse_bundle_page

    def parsing(page: books_etl.HumbleBundlePage) -> tuple[books_etl.HumbleBundle, list[books_etl.HumbleBook]]:
        if page.bundle is first:
            raise ValueError("unrecognised page")
        return real_parse(page)

    monkeypatch.setattr(books_etl, "parse_bundle_page", parsing)
    pages = [books_etl.HumbleBundlePage(bundle=first, html="<html></html>"), books_etl.HumbleBundlePage(bundle=second, html="<html></html>")]

    etl = _etl(monkeypatch, tmp_path)
    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        books = etl.transform(pages)

    assert books == []  # the page that was read holds no book: the run goes on as before
    assert [line.message for line in s.loud(caplog, etl.logger.name)] == ["Failed to read bundle Tech Bundle A: ValueError: unrecognised page"]  # a local error keeps its message, after its class
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- The scrapers of a catalog: Class Central read in a browser ---#


class Catalog(NamedTuple):
    """A scraper of Class Central: its module, its class, the name of its logger, the words its last line starts with, what it says when it read nothing,
    and the lines it says of the dump of a page that could not be read (T-477), after the line of the page."""

    module: ModuleType
    scraper: type
    logger: str
    failed: str
    read_nothing: str
    evidence: tuple[str, ...] = ()


COURSERA = Catalog(coursera, coursera.CourseraScraper, coursera.logger.name, "Coursera courses ETL failed", "Coursera courses ETL read nothing: no course was read from the Class Central catalog; nothing was saved and the previous file is kept")
DEEPLEARNINGAI = Catalog(
    deeplearningai,
    deeplearningai.ClassCentralScraper,
    deeplearningai.logger.name,
    "Class Central courses ETL failed",
    "Class Central Coursera courses ETL read nothing: no course was read from the provider catalog; nothing was saved and the previous file is kept",
    evidence=("Page 1 could not be read: its HTML is kept as evidence in data/classcentral/debug/page_failed.html and its screenshot in data/classcentral/debug/page_failed.png",),
)
CATALOGS = [pytest.param(COURSERA, id="coursera"), pytest.param(DEEPLEARNINGAI, id="deeplearningai")]


def navigation_that_times_out() -> PlaywrightError:
    """What the browser raises when a page does not load, as Playwright writes it: its call log names the address, the key included."""
    return raised(PlaywrightError(f'Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "{ADDRESS}", waiting until "load"'))


class Browser:
    """The browser a scraper of a catalog drives, all of it: the manager, its chromium, the context and the one page.

    The first ``answered`` navigations answer an empty page; every one after them raises ``error``.
    """

    def __init__(self, error: BaseException | None, answered: int = 0) -> None:
        self.error = error
        self.answered = answered
        self.chromium = self
        self.visited: list[str] = []

    async def __aenter__(self) -> "Browser":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: Any) -> "Browser":
        return self

    async def new_context(self, **options: Any) -> "Browser":
        return self

    async def add_init_script(self, script: str) -> None:
        return None

    async def new_page(self) -> "Browser":
        return self

    async def goto(self, url: str, timeout: int | None = None) -> None:
        self.visited.append(url)
        if len(self.visited) > self.answered:
            raise self.error

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def wait_for_selector(self, selector: str, timeout: int | None = None, state: str | None = None) -> None:  # a real page has it, and the reading of Pluralsight waits for its selectors (T-477): a bare except used to hide that this double did not
        return None

    async def content(self) -> str:
        return "<html><body></body></html>"

    async def screenshot(self, path: str | None = None) -> None:
        return None

    async def close(self) -> None:
        return None


@pytest.fixture()
def catalog_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for the scrapers of a catalog: their folders land there, never under data/ of the checkout. No real browser: a test that reaches one forgot to install the browser of this file."""
    monkeypatch.setattr("playwright.async_api.async_playwright", no_browser)
    for module in (coursera, deeplearningai):
        monkeypatch.setattr(module, "get_project_root", lambda: str(tmp_path))
        monkeypatch.setattr(module, "ensure_directories", lambda directories: None)
    return tmp_path


def browser_that(monkeypatch: pytest.MonkeyPatch, error: BaseException, answered: int = 0) -> Browser:
    """Make ``async_playwright()`` answer a browser whose first ``answered`` navigations succeed and whose later ones raise ``error``."""
    browser = Browser(error, answered)
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: browser)
    return browser


def no_browser() -> NoReturn:
    """In place of the browser, for a test that forgot to install the one of this file: it must never launch a real one."""

    raise AssertionError("a real browser was about to be launched: the test must install the browser of this file")


def run_that(mistake: BaseException) -> Callable[..., Any]:
    """A ``run`` for a scraper that raises ``mistake``: what reaches the last handler of a run when a stage fails in another way than a request."""

    async def run(self: object) -> None:
        raise mistake

    return run


def fails_with(mistake: BaseException) -> Callable[..., Any]:
    """A stage that raises ``mistake``: what reaches the last handler of a run when a stage fails in another way than a request."""

    def stage(*args: object, **options: object) -> None:
        raise mistake

    return stage


@pytest.mark.parametrize("catalog", CATALOGS)
def test_a_page_that_cannot_be_loaded_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, catalog_root: Path, caplog: pytest.LogCaptureFixture, catalog: Catalog) -> None:
    """The line of a page quoted the error of the browser, whose call log names the address of the page. The crawl ends at that page, as before."""
    browser = browser_that(monkeypatch, navigation_that_times_out(), answered=1)  # the visit that establishes the cookies answers

    with caplog.at_level(logging.WARNING, logger=catalog.logger):
        courses = run_coroutine(catalog.scraper(max_pages=3).scrape_courses())

    assert courses == [] and len(browser.visited) == 2  # the visit that establishes the cookies, then the first page: the crawl ends there
    assert [line.message for line in s.loud(caplog, catalog.logger)] == ["Error processing page 1: Error", *catalog.evidence]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize("catalog", CATALOGS)
def test_a_visit_that_cannot_be_made_is_logged_by_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, catalog_root: Path, caplog: pytest.LogCaptureFixture, catalog: Catalog) -> None:
    """The visit that establishes the cookies is outside the loop of the pages: its error reaches the other handler, whose line quoted it too. The crawl reads nothing, as before."""
    browser = browser_that(monkeypatch, navigation_that_times_out())

    with caplog.at_level(logging.WARNING, logger=catalog.logger):
        courses = run_coroutine(catalog.scraper(max_pages=3).scrape_courses())

    assert courses == [] and len(browser.visited) == 1
    assert [line.message for line in s.loud(caplog, catalog.logger)] == ["Error in scrape_courses: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize("catalog", CATALOGS)
def test_a_run_whose_request_fails_names_the_type_keeps_the_frames_and_exits_one(monkeypatch: pytest.MonkeyPatch, catalog_root: Path, caplog: pytest.LogCaptureFixture, catalog: Catalog) -> None:
    """The run ends with ``sys.exit(1)``, as before. Its last line printed the message with a traceback next to it: it says now what ``error_text`` gives, and carries the frames of the error that ends the run."""
    browser_that(monkeypatch, navigation_that_times_out(), answered=1)  # the visit that establishes the cookies answers; the first page does not
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the helper, in a thread

    with caplog.at_level(logging.WARNING, logger=catalog.logger):
        with pytest.raises(SystemExit) as stopped:
            catalog.module.main(max_pages=1)

    assert stopped.value.code == 1
    said = s.loud(caplog, catalog.logger)
    assert [line.message.split("\n", 1)[0] for line in said] == ["Error processing page 1: Error", *catalog.evidence, f"{catalog.failed}: RuntimeError: {catalog.read_nothing}"]
    assert all(line.traceback is False for line in said)  # no traceback object on a record either: it quotes every message of the chain
    frames = said[-1].message
    assert frames.startswith(f"{catalog.failed}: RuntimeError: {catalog.read_nothing}\nTraceback (most recent call last):\n")
    # Through the entry point, to the stage that raised (the thread of the helper sits between the two, in a test)
    assert functions_in(frames)[0] == "main" and functions_in(frames)[-2:] == ["main_async", "run"]
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


@THREE_WAYS
@pytest.mark.parametrize("catalog", CATALOGS)
def test_a_scraper_whose_stage_fails_in_another_way_keeps_the_frames_and_exits_one(monkeypatch: pytest.MonkeyPatch, catalog_root: Path, caplog: pytest.LogCaptureFixture, catalog: Catalog, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(catalog.scraper, "run", run_that(failing()))
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    with caplog.at_level(logging.WARNING, logger=catalog.logger):
        with pytest.raises(SystemExit) as stopped:
            catalog.module.main(max_pages=1)

    assert stopped.value.code == 1
    said = s.loud(caplog, catalog.logger)
    assert [line.message.split("\n", 1)[0] for line in said] == [f"{catalog.failed}: {text}"]
    assert said[0].traceback is False
    frames = said[0].message
    assert frames.startswith(f"{catalog.failed}: {text}\nTraceback (most recent call last):\n")
    # Through the entry point, to the stage that raised (the thread of the helper sits between, in a test); a chain shows the error beneath first
    separator = "\nThe above exception was the direct cause of the following exception:\n"
    assert frames.count("\nTraceback (most recent call last):\n") == (2 if text == "KeyError" else 1)
    upper = frames.rsplit(separator, 1)[-1]
    assert functions_in(upper)[0] == "main" and functions_in(upper)[-3:-1] == ["main_async", "run"]
    assert functions_in(upper)[-1] == ("over_a_request_error" if text == "KeyError" else "raised")
    if text == "KeyError":
        below = frames.split(separator, 1)[0]
        assert functions_in(below) == ["over_a_request_error", "raised"]  # the error of the request first
        assert "requests.exceptions.ConnectionError: ConnectionError" in below  # its class, never its message
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


# --- YouTube videos by theme: yt-dlp over the channels of a theme ---#

YOUTUBE = youtube.logger.name
YOUTUBE_FAILED = "Error en el proceso ETL de YouTube"
THEME = {"toy": {"description": "a theme made for this file", "channels": ["toy-channel"]}}  # the theme table, in place of channels.json


def refused_by_youtube() -> DownloadError:
    """What yt-dlp raises when a page of YouTube cannot be read, as it writes it: the message names the address that was asked for, the key included."""
    return raised(DownloadError(f"ERROR: [youtube:tab] toy-channel: Unable to download webpage: HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /@toy-channel/videos?key={KEY}"))


class Downloader:
    """``yt_dlp.YoutubeDL`` as the module uses it: a context manager whose every call raises ``error``."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.asked: list[str] = []

    def __enter__(self) -> "Downloader":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def extract_info(self, url: str, download: bool = False) -> dict:
        self.asked.append(url)
        raise self.error


@pytest.fixture()
def youtube_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The project root is ``tmp_path``, the theme table is one theme with one channel, and none of the caches of the module is filled."""
    monkeypatch.setattr(youtube, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(youtube, "ensure_directories", lambda directories: [Path(tmp_path, directory).mkdir(parents=True, exist_ok=True) for directory in directories])
    monkeypatch.setattr(youtube, "CHANNEL_TOPICS", THEME)
    for cache in (youtube._FETCHED, youtube._CLAIMED, youtube.CHANNEL_CACHE, youtube.VIDEO_CACHE):
        cache.clear()
    yield tmp_path
    for cache in (youtube._FETCHED, youtube._CLAIMED, youtube.CHANNEL_CACHE, youtube.VIDEO_CACHE):
        cache.clear()


def test_youtube_a_channel_that_cannot_be_read_is_logged_at_debug_by_its_handle_and_the_type_of_the_error(youtube_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The three address forms of a channel are tried in turn, and each line at DEBUG quoted the error of yt-dlp, whose message names the address. The channel counts as not found, as before."""
    downloader = Downloader(refused_by_youtube())

    with caplog.at_level(logging.DEBUG, logger=YOUTUBE):
        assert youtube.get_cached_channel_info("toy-channel", downloader) is None

    assert len(downloader.asked) == 3
    debug = [record.getMessage() for record in caplog.records if record.levelno == logging.DEBUG]
    assert len(debug) == 3 and all(line.startswith("Failed URL ") and line.endswith(" for toy-channel: DownloadError") for line in debug)  # the address of the channel stays at DEBUG, the message goes
    assert [line.message for line in s.loud(caplog, YOUTUBE)] == ["No channel info found for toy-channel"]  # the channel by its handle
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_youtube_a_video_whose_details_cannot_be_read_is_logged_at_debug_by_its_type(youtube_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """An error of the details that yt-dlp does not raise for a video went to a line at DEBUG with its message, which can name the address asked for. No video is cached, as before."""
    downloader = Downloader(an_error_naming_the_address())

    with caplog.at_level(logging.DEBUG, logger=YOUTUBE):
        assert youtube.get_cached_video_info("abcdefghijk", downloader) is None

    assert downloader.asked == ["https://www.youtube.com/watch?v=abcdefghijk"]
    assert [record.getMessage() for record in caplog.records if record.levelno == logging.DEBUG] == ["Failed to fetch video info for abcdefghijk: ValueError"]
    assert s.loud(caplog, YOUTUBE) == []
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_youtube_a_channel_whose_reading_fails_is_logged_by_its_handle_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, youtube_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a channel whose processing failed quoted the error. The channel counts as not resolved, as before."""
    monkeypatch.setattr(youtube.yt_dlp, "YoutubeDL", lambda options: Downloader(refused_by_youtube()))
    monkeypatch.setattr(youtube, "get_cached_channel_info", fails_with(refused_by_youtube()))

    with caplog.at_level(logging.WARNING, logger=YOUTUBE):
        fetched = youtube.get_channel_videos_by_id("toy-channel", "2026-11-01T00:00:00+00:00")

    assert fetched == youtube.ChannelFetch([], resolved=False)
    assert [line.message for line in s.loud(caplog, YOUTUBE)] == ["Error al obtener videos para toy-channel: DownloadError"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(refused_by_youtube, "DownloadError"), (a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["request-error", "local-error", "naming-the-address", "over-a-request-error"])
def test_youtube_a_crash_ends_the_run_with_the_type_and_the_frames_of_the_error(monkeypatch: pytest.MonkeyPatch, youtube_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``return 1`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(youtube, "process_topic", fails_with(failing()))

    with caplog.at_level(logging.WARNING, logger=YOUTUBE):
        code = youtube.main(["toy"])

    assert code == 1
    said = s.loud(caplog, YOUTUBE)
    assert [line.message.split("\n", 1)[0] for line in said] == [f"{YOUTUBE_FAILED}: {text}"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    separator = "\nThe above exception was the direct cause of the following exception:\n"
    assert frames.startswith(f"{YOUTUBE_FAILED}: {text}\nTraceback (most recent call last):\n")
    assert frames.count("\nTraceback (most recent call last):\n") == (2 if text == "KeyError" else 1)
    upper = frames.rsplit(separator, 1)[-1]
    assert functions_in(upper) == ["main", "stage", "over_a_request_error" if text == "KeyError" else "raised"]  # through the entry point, from the stage that raised
    if text == "KeyError":
        below = frames.split(separator, 1)[0]
        assert functions_in(below) == ["over_a_request_error", "raised"]  # the error of the request first
        assert "requests.exceptions.ConnectionError: ConnectionError" in below  # its class, never its message
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


# --- Epic free games: the offers through the mirror of Free To Keep, asked once a run ---#

EPIC = epic.logger.name
EPIC_FAILED = "Epic Free Games ETL failed"
EPIC_OUTPUT = Path("data") / "epic_free_games" / "output" / "epic_free_games_latest.json"  # the file the Shopping + Scavenging tab reads
PREVIOUS = '[{"title": "Last week\'s game"}]'  # what the run before left in the file


class Answer:
    """What ``requests.get`` answers: a status and a body. ``json`` raises what a decoder does over a body that is not JSON."""

    def __init__(self, status: int, body: bytes = b"", payload: Any = None, decoder_error: Exception | None = None) -> None:
        self.status_code = status
        self.content = body
        self.payload = payload
        self.decoder_error = decoder_error if decoder_error is not None else ValueError("Expecting value: line 1 column 1 (char 0)")

    def json(self) -> Any:
        if self.payload is None:
            raise self.decoder_error
        return self.payload


class Mirror:
    """``requests.get`` as a run asks the mirror: it answers in turn an ``Answer`` or the error it raises; the last one repeats."""

    def __init__(self, *answers: Answer | Exception) -> None:
        self.answers = answers
        self.calls = 0

    def __call__(self, url: str, **options: Any) -> Answer:
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        if isinstance(answer, Exception):
            raise answer
        return answer


# What a mirror that cannot be read answers, and what the error of the module says of it. The decoder of the library raises an error of its
# own over a body that is not JSON: an error of ``requests`` and a ``ValueError`` both, so the module catches it like the other.
MIRRORS = [
    pytest.param(lambda: Mirror(Answer(403, b"<html>no</html>")), "EpicSourceError: HTTP 403", id="refusal"),
    pytest.param(lambda: Mirror(*[no_answer(f"https://{HOST}/offers") for _ in range(epic.ATTEMPTS)]), f"EpicSourceError: no answer (ConnectionError), {epic.ATTEMPTS} attempts", id="dropped-connection"),
    pytest.param(lambda: Mirror(Answer(200, b"<!doctype html><title>Maintenance</title>")), "EpicSourceError: the answer is not JSON", id="not-json"),
    pytest.param(lambda: Mirror(Answer(200, b"<!doctype html>", decoder_error=requests.exceptions.JSONDecodeError("Expecting value", "<!doctype html>", 0))), "EpicSourceError: the answer is not JSON", id="not-json-as-the-library-raises-it"),
    pytest.param(lambda: Mirror(Answer(200, payload={"error": "unknown store"})), "EpicSourceError: the answer holds no list of items", id="no-list-of-items"),
    pytest.param(lambda: Mirror(*[Answer(503, b"later") for _ in range(epic.ATTEMPTS)]), f"EpicSourceError: HTTP 503, {epic.ATTEMPTS} attempts", id="server-error"),
]


@pytest.fixture()
def epic_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``, no retry wait, and the file of the previous run is in place: a failed run must leave it as it is."""
    monkeypatch.setattr(epic, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(epic.time, "sleep", lambda seconds: None)
    previous = tmp_path / EPIC_OUTPUT
    previous.parent.mkdir(parents=True)
    previous.write_text(PREVIOUS, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(("mirror", "text"), MIRRORS)
def test_epic_the_error_of_a_mirror_that_cannot_be_read_says_what_it_did_and_nothing_of_the_address(monkeypatch: pytest.MonkeyPatch, mirror: Callable[[], Mirror], text: str) -> None:
    """The error the module raises was built with the address that was asked for, so every line that quoted it repeated the address. It says now the status or the class of the failure, and nothing of the request stays beneath it: a traceback would print the message of the request."""
    monkeypatch.setattr(epic.requests, "get", mirror())

    with pytest.raises(epic.EpicSourceError) as caught:
        epic.fetch_payload()

    assert error_text(caught.value) == text
    printed = "".join(traceback.format_exception(caught.value))  # what a traceback of the error prints
    assert printed.count("Traceback (most recent call last):") == 1 and printed.endswith(f".{text}\n")  # the error alone: nothing beneath it
    says_nothing_of_it(str(caught.value), printed)
    assert epic.API_URL not in str(caught.value) and epic.API_URL not in printed  # the address the module asks, by the constant that holds it


@pytest.mark.parametrize(("mirror", "text"), MIRRORS)
def test_epic_a_failed_run_says_what_the_mirror_did_and_leaves_no_address_in_any_line(epic_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, mirror: Callable[[], Mirror], text: str) -> None:
    """The line that ends a failed run began with the address that was asked for. It says now the class of the error and what the mirror did; no line of the run, at any level, nor anything the run raises holds the address or the key. The run exits 1 and leaves the previous file, as before."""
    monkeypatch.setattr(epic.requests, "get", mirror())

    with caplog.at_level(logging.DEBUG):  # every logger, at every level: what the run says is all of it
        with pytest.raises(SystemExit) as stopped:
            epic.main()

    assert stopped.value.code == 1
    assert (epic_root / EPIC_OUTPUT).read_text(encoding="utf-8") == PREVIOUS  # the file of the previous run stays as it was
    (failed,) = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert failed.name == EPIC and failed.getMessage() == f"{EPIC_FAILED}: {text}" and failed.exc_info is None
    said = caplog.text + "".join(as_logged(caplog)) + "".join(traceback.format_exception(stopped.value))  # every line, and what leaves the run
    says_nothing_of_it(said)
    assert epic.API_URL not in said and urlsplit(epic.API_URL).hostname not in said  # the address the module asks, by the constant that holds it


@THREE_WAYS
def test_epic_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(epic_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again; its line printed the message, with its class in front. The frames stay with it: a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(epic, "fetch_free_games", fails_with(failing()))

    with caplog.at_level(logging.WARNING, logger=EPIC):
        with pytest.raises(SystemExit) as stopped:
            epic.main()

    assert stopped.value.code == 1
    said = s.loud(caplog, EPIC)
    assert [line.message.split("\n", 1)[0] for line in said] == [f"{EPIC_FAILED}: {text}"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    separator = "\nThe above exception was the direct cause of the following exception:\n"
    assert frames.startswith(f"{EPIC_FAILED}: {text}\nTraceback (most recent call last):\n")
    assert frames.count("\nTraceback (most recent call last):\n") == (2 if text == "KeyError" else 1)
    upper = frames.rsplit(separator, 1)[-1]
    assert functions_in(upper) == ["main", "stage", "over_a_request_error" if text == "KeyError" else "raised"]  # through the entry point, from the stage that raised
    if text == "KeyError":
        below = frames.split(separator, 1)[0]
        assert functions_in(below) == ["over_a_request_error", "raised"]  # the error of the request first
        assert "requests.exceptions.ConnectionError: ConnectionError" in below  # its class, never its message
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


# --- ABTorrents: the feed of a private tracker, whose address carries the passkey of the account ---#

ABTORRENTS = abtorrents.logger.name
ABTORRENTS_FAILED = "ABTorrents ETL failed"
ABTORRENTS_OUTPUT = Path("data") / "goldigging_scavenging" / "output" / "abtorrents_rss_entries.json"
FEED_ADDRESS = f"https://{HOST}/rss.php?cat=14&key={KEY}"  # the feed address the environment holds: the key in its query string
NOT_A_FEED = b"<!DOCTYPE html><html><head><title>Login</title></head><body><h1>Please log in.</h1></body></html>"
FEED_THAT_STOPS = b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'  # its header names a feed, and the body ends before any entry


class Feed:
    """What ``requests.get`` answers to the address of a feed: a status, a body and its type."""

    def __init__(self, status: int, body: bytes = b"", content_type: str | None = "application/rss+xml; charset=UTF-8") -> None:
        self.status_code = status
        self.content = body
        self.headers = {} if content_type is None else {"Content-Type": content_type}


def tracker_that(monkeypatch: pytest.MonkeyPatch, answer: Feed | BaseException) -> None:
    """Make ``requests.get`` answer ``answer`` to the one request a run makes, or raise it."""

    def asking(url: str, **options: object) -> Feed:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(abtorrents.requests, "get", asking)


# What a tracker that cannot be read answers, and what the error of the module says of it. The host of the tracker stays in the
# line: a bare host carries neither the key nor the path, and it tells which tracker failed. The address never is in it.
TRACKER_ANSWERS = [
    pytest.param(lambda: Feed(403, b"<html>denied</html>", "text/html"), "HTTP 403", id="refused"),
    pytest.param(lambda: no_answer(FEED_ADDRESS), "no answer (ConnectionError)", id="no-answer"),
    pytest.param(lambda: Feed(200, NOT_A_FEED, "text/html; charset=utf-8"), "the answer is not a feed", id="login-page"),
    pytest.param(lambda: Feed(200, FEED_THAT_STOPS), "the feed is not well formed and no entry could be read", id="feed-that-stops"),
]


@pytest.fixture()
def abtorrents_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``, with the file of the previous run in place: a failed run must leave it as it is."""
    monkeypatch.setattr(abtorrents, "get_project_root", lambda: str(tmp_path))
    previous = tmp_path / ABTORRENTS_OUTPUT
    previous.parent.mkdir(parents=True)
    previous.write_text(PREVIOUS, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(("answer", "reason"), TRACKER_ANSWERS)
def test_abtorrents_a_feed_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(abtorrents_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer: Callable[[], Feed | BaseException], reason: str) -> None:
    """The line that ends a failed run quoted the message of the error of the module, which names the host of the tracker and what it answered. The line says the class of that error now; the address of the feed, whose query carries the key, is in no line. The run exits 1 and leaves the previous file, as before."""
    monkeypatch.setenv(abtorrents.ENV_KEY, FEED_ADDRESS)
    tracker_that(monkeypatch, answer())

    with caplog.at_level(logging.WARNING, logger=ABTORRENTS):
        with pytest.raises(SystemExit) as stopped:
            abtorrents.main()

    assert stopped.value.code == 1
    assert (abtorrents_root / ABTORRENTS_OUTPUT).read_text(encoding="utf-8") == PREVIOUS  # the file of the previous run stays as it was
    assert [line.message for line in s.loud(caplog, ABTORRENTS)] == [f"{ABTORRENTS_FAILED}: ABTorrentsError: {HOST}: {reason}"]  # the class of the error, the host alone, and what the tracker answered
    for text in (caplog.text, *as_logged(caplog)):
        assert KEY not in text and "://" not in text and "/rss.php" not in text, text  # the address never: its query carries the key


# --- Audible releases: a page of the window that cannot be read ends the reading with its error (T-494) ---#

A_PAGE_OF_RELEASES = '<li class="productListItem"><h3 class="bc-heading"><a href="/p/B00000001">La escuela que quiero</a></h3></li>'  # a page of the window, at its smallest
THE_SECOND_PAGE = f"https://{HOST}/newreleases?page=2&key={KEY}"  # made up, key included: what the error of the request repeats


class _Settings:
    """What the base class asks of the settings: the root its folders hang from, and for how many days it keeps the files of its runs.

    ``cleanup_old_data_days`` is 0 here unless a test gives it: by the rule of the base class itself, 0 purges nothing, so the
    step of the retention runs and takes no file (T-443).
    """

    def __init__(self, project_root: Path, cleanup_old_data_days: int = 0) -> None:
        self.project_root = str(project_root)
        self.etl = SimpleNamespace(cleanup_old_data_days=cleanup_old_data_days)


@pytest.fixture()
def releases_etl(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> audible.AudibleReleasesETL:
    """The ETL of the releases, with its folders under ``tmp_path``, three pages at most and no wait between two pages."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(tmp_path))
    monkeypatch.setattr(audible.time, "sleep", lambda seconds: None)
    return audible.AudibleReleasesETL(max_pages=3)


def site_that(monkeypatch: pytest.MonkeyPatch, second_page: requests.Response | BaseException | None = None) -> list[int]:
    """Make ``requests.get`` answer the first page of the window with one release, and ``second_page`` to the second: a status, an error of a request, or (``None``) an empty page.

    The list returned collects the numbers of the pages asked for.
    """
    asked: list[int] = []

    def answering(url: str, **options: object) -> requests.Response:
        page = int(parse_qs(urlsplit(url).query)["page"][0])
        asked.append(page)
        assert page in (1, 2), f"page {page} was asked for"  # the reading ends at the second page
        answer = requests.Response()
        answer.status_code = 200
        answer.encoding = "utf-8"
        if page == 2:
            if isinstance(second_page, BaseException):
                raise second_page
            return second_page if second_page is not None else answer  # an empty answer when nothing else is given
        answer._content = f"<html><body><ul>{A_PAGE_OF_RELEASES}</ul></body></html>".encode()
        return answer

    monkeypatch.setattr(audible.requests, "get", answering)
    return asked


def a_refusal(address: str = ADDRESS, status: int = 403) -> requests.Response:
    """The answer of a site that refuses by its status: ``raise_for_status`` leaves an error whose message repeats the whole address asked for, the key included."""
    answer = requests.Response()
    answer.status_code = status
    answer.reason = "Forbidden"
    answer.url = address
    return answer


def nobody_answered(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The second page gets no answer: the error of the request names the path asked for, the key included."""
    return site_that(monkeypatch, no_answer(THE_SECOND_PAGE))


def the_site_refused(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The second page is refused by its status."""
    return site_that(monkeypatch, a_refusal(THE_SECOND_PAGE))


def the_parser_failed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The parser raises a local error on the second page alone, an empty one, whose message names no address."""
    reading = audible.parse_releases_page

    def parsing(html: str) -> list[dict[str, Any]]:
        if not html:
            raise a_local_error()
        return reading(html)

    monkeypatch.setattr(audible, "parse_releases_page", parsing)
    return site_that(monkeypatch)


AUDIBLE_READINGS = [  # what makes the second page fail, the class its error comes out with, and what it says: a local error keeps its message, an error of the library its status
    pytest.param(nobody_answered, requests.exceptions.ConnectionError, None, id="no-answer"),
    pytest.param(the_site_refused, requests.exceptions.HTTPError, 403, id="refused"),
    pytest.param(the_parser_failed, ValueError, "the answer holds no price", id="parser"),
]


@pytest.mark.parametrize(("failing", "kind", "said"), AUDIBLE_READINGS)
def test_audible_a_page_that_cannot_be_read_ends_the_reading_with_its_error(monkeypatch: pytest.MonkeyPatch, releases_etl: audible.AudibleReleasesETL, caplog: pytest.LogCaptureFixture, failing: Callable[[pytest.MonkeyPatch], list[int]], kind: type[Exception], said: int | str | None) -> None:
    """The line of a page that failed quoted the error, whose message repeats the whole address that was asked for. Until 2026-12-08 that page ended the window with what the pages before it gave, and the run went on to load that: the line said the class of the error, and a local error kept its message. Now nothing catches what the page raises (T-494): its error comes out of ``extract()`` as it is, the ETL says no line of it, and the run fails there."""
    asked = failing(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=releases_etl.logger.name), pytest.raises(Exception) as caught:  # the logger of the instance, as the base class named it (T-491)
        releases_etl.extract()

    assert type(caught.value) is kind  # the error of the page itself: not wrapped, not swapped for another
    if kind is requests.exceptions.HTTPError:
        assert caught.value.response.status_code == said
    elif said is not None:
        assert str(caught.value) == said
    assert asked == [1, 2]  # the page that failed is the last one asked for: the third is never asked for, as before
    assert s.loud(caplog, releases_etl.logger.name) == []  # nothing caught the error, so no line says it was
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- The double of the settings carries the retention: the purge of the base class runs under it (T-443) ---#
#
# The double gave the root of the project and the size of a batch alone. The purge of the base class reads how many days the
# files of the runs are kept: it failed on the missing attribute inside its own handler ("Retention purge failed: ..."), and
# the step never ran under the doubles of this file. The double carries the setting now; 0, its default, purges nothing.

DAYS_KEPT = 30
WHAT_IS_KEPT = [  # the days of the setting, and whether the file one day past that age stays
    pytest.param(0, True, id="nothing-is-purged"),
    pytest.param(DAYS_KEPT, False, id="kept-for-30-days"),
]


def a_file_of_age(path: Path, seconds: float) -> Path:
    """A file at ``path`` whose modification time is ``seconds`` before now: the age the purge of the base class reads, set instead of waited for."""
    path.write_text("{}", encoding="utf-8")
    moment = time.time() - seconds
    os.utime(path, (moment, moment))
    return path


@pytest.mark.parametrize(("days", "older_stays"), WHAT_IS_KEPT)
def test_the_purge_of_the_base_class_runs_under_the_double_of_the_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, days: int, older_stays: bool) -> None:
    """A run of the releases through ``run()`` reaches the purge under a double that keeps the files of the runs for ``days`` days: no line of the retention is written, the file one day past that age is gone (it stays when nothing is purged), and the file one day short of it stays."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(tmp_path, cleanup_old_data_days=days))
    etl = audible.AudibleReleasesETL(max_pages=3)
    etl.extract = lambda: audible.parse_releases_page(A_PAGE_OF_RELEASES)  # one release, read from no site: the run goes on to its load
    older = a_file_of_age(etl.output_dir / "an_old_run.json", (DAYS_KEPT + 1) * 86400)
    newer = a_file_of_age(etl.output_dir / "a_recent_run.json", (DAYS_KEPT - 1) * 86400)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        etl.run()

    assert [line.message for line in s.loud(caplog, etl.logger.name) if line.message.startswith("Retention")] == []  # the step ran, and nothing in it failed
    assert older.exists() is older_stays
    assert newer.exists()


# --- Pluralsight: a catalog read out of the search layer its own page renders its grid from, page by page ---#


def fails_with_async(mistake: BaseException) -> Callable[..., Any]:
    """A stage its caller awaits, which raises ``mistake``."""

    async def stage(*args: object, **options: object) -> None:
        raise mistake

    return stage


class SearchLayer:
    """The search layer of the catalog as the reading asks it: every ask is answered with a page of hits, empty unless ``page_hits`` says otherwise.

    The asks are recorded, so a test can say how many pages were asked for.
    """

    page_hits: list[Any] | None = None

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    def ask(self, url: str, **options: Any) -> requests.Response:
        self.asked.append({"url": url, **options})
        return self.answer()

    def answer(self) -> requests.Response:
        """The answer of one ask: a page of the layer."""
        answer = requests.Response()
        answer.status_code = 200
        answer._content = json.dumps({"results": [{"hits": self.page_hits or []}]}).encode()
        return answer


@pytest.fixture()
def catalog_in_a_search_layer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pluralsight.PluralsightETL:
    """The ETL of Pluralsight with its folders under ``tmp_path``, two pages at most and no pause between two pages."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(tmp_path))
    monkeypatch.setattr(pluralsight.random, "uniform", lambda low, high: 0)
    monkeypatch.setattr(pluralsight.time, "sleep", lambda seconds: None)
    return pluralsight.PluralsightETL(max_pages=2)


def layer_that_answers(monkeypatch: pytest.MonkeyPatch) -> SearchLayer:
    """Make ``requests.post`` answer a search layer whose every ask answers a page with no course."""
    layer = SearchLayer()
    monkeypatch.setattr(pluralsight.requests, "post", layer.ask)
    return layer


# Where a page of the catalog fails, and what the line says of it: in the ask itself (the message of the client names the
# address that was asked for, the key of the site's public search included), or in its answer.
PLURALSIGHT_PAGES = [
    pytest.param("the-ask", no_answer, "ConnectionError", id="the-ask"),
    pytest.param("the-answer", a_local_error, "ValueError: the answer holds no price", id="local-error"),
    pytest.param("the-answer", an_error_naming_the_address, "ValueError", id="naming-the-address"),
    pytest.param("the-answer", over_a_request_error, "KeyError", id="over-a-request-error"),
]


@pytest.mark.parametrize(("where", "failing", "text"), PLURALSIGHT_PAGES)
def test_pluralsight_a_page_that_cannot_be_read_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, catalog_in_a_search_layer: pluralsight.PluralsightETL, caplog: pytest.LogCaptureFixture, where: str, failing: Callable[[], BaseException], text: str) -> None:
    """The handler of a page says what ``error_text`` keeps of the error, and the message of a client that could not ask names the address that was asked for, the key included. The page gives no course and the next one is asked, as before."""
    mistake = failing()
    layer = layer_that_answers(monkeypatch)

    def asking(url: str, **options: Any) -> requests.Response:
        layer.asked.append({"url": url, **options})
        if where == "the-ask":
            raise mistake
        return layer.answer()

    if where == "the-answer":
        monkeypatch.setattr(layer, "answer", fails_with(mistake))
    monkeypatch.setattr(pluralsight.requests, "post", asking)

    with caplog.at_level(logging.WARNING, logger=catalog_in_a_search_layer.logger.name):  # the logger of the instance, as the base class named it (T-491)
        courses = catalog_in_a_search_layer.extract()

    assert courses == [] and len(layer.asked) == 2  # both pages are asked for: a page that fails costs that page alone, as before
    said = s.loud(caplog, catalog_in_a_search_layer.logger.name)
    assert [line.message for line in said if line.level == "ERROR"] == [f"Error extracting page {page}: {text}" for page in (1, 2)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@THREE_WAYS
def test_pluralsight_a_layer_that_cannot_be_asked_at_all_costs_every_page_and_reads_nothing(monkeypatch: pytest.MonkeyPatch, catalog_in_a_search_layer: pluralsight.PluralsightETL, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """Every ask of the layer fails: the reading says it page by page, extracts nothing, and the run goes on to its load, as before. Until 2026-12-09 the reading failed whole, in the browser, before any page was asked, and one line said so."""
    layer = layer_that_answers(monkeypatch)
    mistake = failing()

    def failing_ask(url: str, **options: Any) -> requests.Response:
        layer.asked.append({"url": url, **options})
        raise mistake

    monkeypatch.setattr(pluralsight.requests, "post", failing_ask)

    with caplog.at_level(logging.WARNING, logger=catalog_in_a_search_layer.logger.name):  # the logger of the instance, as the base class named it (T-491)
        courses = catalog_in_a_search_layer.extract()

    assert courses == [] and len(layer.asked) == 2  # both pages are asked for, as before
    assert [line.message for line in s.loud(caplog, catalog_in_a_search_layer.logger.name)] == [f"Error extracting page {page}: {text}" for page in (1, 2)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@THREE_WAYS
def test_pluralsight_a_page_whose_reading_raises_out_of_its_handler_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, catalog_in_a_search_layer: pluralsight.PluralsightETL, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The handler of the loop over the pages says what a page's reading raised out of its own reading, by the class. The next page is asked, as before."""
    layer = layer_that_answers(monkeypatch)
    monkeypatch.setattr(catalog_in_a_search_layer, "_ask_for_hits", fails_with(failing()))

    with caplog.at_level(logging.WARNING, logger=catalog_in_a_search_layer.logger.name):  # the logger of the instance, as the base class named it (T-491)
        courses = catalog_in_a_search_layer.extract()

    assert courses == [] and layer.asked == []  # no ask is made: the reading of every page raises before it
    assert [line.message for line in s.loud(caplog, catalog_in_a_search_layer.logger.name)] == [f"Error extracting page {page}: {text}" for page in (1, 2)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- Gumroad and Viajeros Piratas: two scrapers that page in a listing read in a browser, and the wrapper of their entry point ---#

SCRAPER_FAILED = "Scraper failed"  # the words the line of the entry point starts with
A_GUMROAD_PAGE = "<html><body><pre>" + json.dumps({"products": [{"permalink": "a-toy", "name": "A toy made for this file"}], "total": 1}) + "</pre></body></html>"  # one product, and no page after it
AN_EMPTY_PAGE = "<html><body></body></html>"


class Listing(NamedTuple):
    """A scraper that pages in a listing: its module, its class, the name the base class knows the ETL by, and the command line of a
    short run. The logger of the ETL is not kept here: each test reads its name off the instance it builds (T-491)."""

    module: ModuleType
    scraper: type
    name: str  # what the error of a failed run names
    argv: list[str]


GUMROAD = Listing(gumroad, gumroad.GumroadScraperETL, "gumroad_scraper", ["gumroad_scraper_etl.py", "--max-items", "48"])
VIAJEROS = Listing(viajeros, viajeros.ViajerosPrivatasETL, "viajeros_piratas", ["viajeros_piratas_etl.py", "--max-pages", "2"])
LISTINGS = [pytest.param(GUMROAD, id="gumroad"), pytest.param(VIAJEROS, id="viajeros")]


class ListingBrowser(Browser):
    """The browser of a scraper that pages in a listing: the first navigation raises ``error``, and every one after it answers ``page``."""

    def __init__(self, error: BaseException, page: str) -> None:
        super().__init__(error)
        self.page = page

    async def goto(self, url: str, **options: Any) -> None:
        self.visited.append(url)
        if len(self.visited) == 1:
            raise self.error

    async def content(self) -> str:
        return self.page

    def set_default_timeout(self, ms: int) -> None:  # a plain call in Playwright too, not one its caller awaits
        return None

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        return None

    async def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        return None

    async def query_selector_all(self, selector: str) -> list[Any]:
        return []  # the page holds no element: no product, no deal


def listing_browser_that(monkeypatch: pytest.MonkeyPatch, module: ModuleType, error: BaseException, page: str) -> ListingBrowser:
    """Make ``async_playwright()`` answer, for ``module``, a browser whose first navigation raises ``error`` and whose later ones answer ``page``.

    The module imports the name at its top, so the browser is installed on the module itself: doubled under the library only, it kept the real one (T-410).
    """
    browser = ListingBrowser(error, page)
    monkeypatch.setattr(module, "async_playwright", lambda: browser)
    return browser


@pytest.fixture()
def scraper_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for an ETL built on the base class: its data folder, its checkpoints, its run summaries and its metrics land there, never under data/ of the checkout. No wait between two attempts, and no real browser: a test that reaches the one of the module forgot its own. And the loop of ``extract()`` through the helper of the suite, in a thread (T-321): both listings reach ``asyncio.run`` from a thread where no loop runs, so a test that calls ``extract()`` or ``run()`` runs no coroutine on the thread of pytest."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(tmp_path))
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)
    for listing in (gumroad, viajeros):  # both import the browser by name at their top
        monkeypatch.setattr(listing, "async_playwright", no_browser)
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # extract() runs its loop through the helper, in a thread
    return tmp_path


def test_gumroad_an_offset_that_cannot_be_loaded_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The handler of an offset quoted the error of the browser, whose call log names the address that was asked for. The offset is asked for again and the run goes on, as before."""
    browser = listing_browser_that(monkeypatch, gumroad, navigation_that_times_out(), A_GUMROAD_PAGE)
    etl = gumroad.GumroadScraperETL(max_items=48)  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        products = etl.extract()

    assert len(products) == 1 and len(browser.visited) == 2 and browser.visited[0] == browser.visited[1]  # the offset that failed is asked for again: nothing was loaded from it, as before
    assert [line.message for line in s.loud(caplog, etl.logger.name)] == ["Error at offset 0: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))
    nothing_is_kept(scraper_root, caplog)  # the offset was asked again and it loaded: nothing was lost, nothing is kept (T-449)


def test_viajeros_a_page_that_cannot_be_loaded_is_logged_by_its_number_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The handler of a page quoted the error of the browser, whose call log names the address that was asked for. The page that failed costs that page alone: the next one is read, as before."""
    browser = listing_browser_that(monkeypatch, viajeros, navigation_that_times_out(), AN_EMPTY_PAGE)
    etl = viajeros.ViajerosPrivatasETL(max_pages=2)  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        deals = etl.extract()

    assert deals == [] and len(browser.visited) == 2  # both pages are asked for: the page that failed costs that page alone, as before
    assert [line.message for line in s.loud(caplog, etl.logger.name) if line.level == "ERROR"] == ["Error on page 1: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@THREE_WAYS
@pytest.mark.parametrize("listing", LISTINGS)
def test_the_wrapper_of_the_entry_point_names_the_type_of_the_error_and_raises_it_again(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, listing: Listing, failing: Callable[[], BaseException], text: str) -> None:
    """The handler that closes the entry point quoted the exception, whatever reaches it, and raises it again, as before. Its line says what error_text gives: a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    mistake = failing()
    monkeypatch.setattr(listing.scraper, "run", fails_with(mistake))
    monkeypatch.setattr(sys, "argv", listing.argv)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(type(mistake)) as raised_again:
            listing.module.main()

    assert raised_again.value is mistake  # the same error goes up: the exit code is the one it always gave
    assert [line.message for line in s.loud(caplog, listing.module.logger.name)] == [f"{SCRAPER_FAILED}: {text}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize("listing", LISTINGS)
def test_a_run_whose_reading_cannot_be_done_names_the_type_of_the_error_at_the_entry_point(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, listing: Listing) -> None:
    """Through the base class: its retries say the class of the error, and so does the error it raises (T-410, in the base class). The line of the entry point said the message of that error without its class; it names it now, and the run fails as before."""
    monkeypatch.setattr(listing.scraper, "extract", fails_with(navigation_that_times_out()))
    monkeypatch.setattr(sys, "argv", listing.argv)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError):
            listing.module.main()

    assert [line.message for line in s.loud(caplog, listing.module.logger.name)] == [f"{SCRAPER_FAILED}: ETLError: ETL process '{listing.name}' failed: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- Gumroad: an offset that gives nothing is asked three times, with a pause, then the reading ends with an error (T-414) ---#
#
# Two turns of the loop over the offsets ended without moving ``items_loaded``: a page with no product while more results are said
# to exist, and any error that is not a time-out. The next turn asked for the same offset again, without a pause and without end.
# Now each offset is asked three times at most, a second of pause goes before every new ask, and the reading ends with an error
# that says the offset, how the last ask ended and how many products were read until then. No address is in it: the error is
# named as ``error_text`` keeps of it.


def offset_of(url: str) -> int:
    """The offset a navigation of the scraper asks for: the ``from`` of its query string, 0 when it carries none."""
    return int(parse_qs(urlsplit(url).query).get("from", ["0"])[0])


def a_page_of(offset: int, products: int, total: int) -> str:
    """A page of the search as the scraper reads it: ``products`` products of ``offset`` (none when it is 0) in a search said to
    hold ``total``. The addresses of the products are made up: no site is asked."""
    listings = [{"permalink": f"{offset}-{number}", "name": f"Product {offset}-{number} of the page", "price_cents": 0, "url": f"https://example.invalid/l/{offset}-{number}"} for number in range(1, products + 1)]
    return "<html><body><pre>" + json.dumps({"products": listings, "total": total}) + "</pre></body></html>"


class PagedBrowser(Browser):
    """The browser of the scraper of Gumroad over a search that answers offset by offset: ``pages`` maps an offset to the page
    its navigation answers, or to the error it raises, every time the offset is asked; an offset missing from it answers an
    empty page. Every navigation and every wait is kept, in order, in ``events``.

    ``cap`` is the net of the test: after that many navigations every one times out. The loop used to ask the same offset
    without end, and a time-out is how the scraper ends a reading, so a regression fails on the assertions instead of hanging.
    """

    def __init__(self, pages: dict[int, str | BaseException], cap: int = 40) -> None:
        super().__init__(None)
        self.pages = pages
        self.cap = cap
        self.page = AN_EMPTY_PAGE
        self.events: list[str] = []

    async def goto(self, url: str, **options: Any) -> None:
        self.visited.append(url)
        self.events.append(f"goto {offset_of(url)}")
        if len(self.visited) > self.cap:
            raise raised(PlaywrightTimeoutError("the net of the test: the offset was asked too many times"))
        answer = self.pages.get(offset_of(url), AN_EMPTY_PAGE)
        if isinstance(answer, BaseException):
            raise answer
        self.page = answer

    def set_default_timeout(self, ms: int) -> None:  # a plain call in Playwright too, not one its caller awaits
        return None

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        return None

    async def wait_for_timeout(self, ms: int) -> None:
        self.events.append(f"wait {ms}")

    async def content(self) -> str:
        return self.page


def paged_browser_that(monkeypatch: pytest.MonkeyPatch, pages: dict[int, str | BaseException], cap: int = 40) -> PagedBrowser:
    """Make ``async_playwright()`` answer, for the module of Gumroad, a browser over ``pages``, with ``cap`` navigations before the net of the test. The module imports the name at
    its top, so the browser is installed on the module itself."""
    browser = PagedBrowser(pages, cap)
    monkeypatch.setattr(gumroad, "async_playwright", lambda: browser)
    return browser


class Dead(NamedTuple):
    """An offset of the search that gives nothing: the pages of the search, the offset that dies, how many products were read
    before it, how its last ask ended, and what the browser saw from the first navigation until the reading ended."""

    pages: Callable[[], dict[int, str | BaseException]]
    offset: int
    read: int
    how: str
    trace: list[str]
    asks: list[tuple[str, str]]  # what each of the three asks said, at WARNING or above

    @property
    def line(self) -> str:
        """What the scraper says when it gives the offset up: its line of ERROR, and the message of its error."""
        return f"Offset {self.offset} asked 3 times in a row, the last time {self.how}: the run ends with {self.read} products read"


# The two ways an offset gives nothing. In both, the two seconds after a navigation and the pause of a second between two pages
# stay where they were; a new ``wait 1000`` goes before the second and the third ask of the dead offset.
DEAD_OFFSETS = [
    pytest.param(
        Dead(
            pages=lambda: {0: a_page_of(0, 0, total=500)},
            offset=0,
            read=0,
            how="the page gave no product",
            trace=["goto 0", "wait 2000", "wait 1000", "goto 0", "wait 2000", "wait 1000", "goto 0", "wait 2000"],
            asks=[("WARNING", "No products found at offset 0")] * 3,
        ),
        id="no-product-while-more-are-said-to-exist",
    ),
    pytest.param(
        Dead(
            pages=lambda: {0: a_page_of(0, 2, total=500), 2: navigation_that_times_out()},
            offset=2,
            read=2,
            how="it failed with Error",
            trace=["goto 0", "wait 2000", "wait 1000", "goto 2", "wait 1000", "goto 2", "wait 1000", "goto 2"],
            asks=[("ERROR", "Error at offset 2: Error")] * 3,
        ),
        id="an-offset-that-cannot-be-loaded",
    ),
]

KEPT = {"product_id": "kept", "name": "Kept from the run before", "price": "Free", "url": "https://example.invalid/l/kept", "fetched_at": "2026-12-05 06:00:00.000000", "parsed_at": "2026-12-05 06:00:00.000000"}  # a product as a run of before wrote it, at a made-up address
PREVIOUS_FILE = json.dumps([KEPT]).encode()  # the file of the run before, byte for byte


def a_scraper_with_a_previous_file() -> gumroad.GumroadScraperETL:
    """The scraper as the cycle runs it (a regular run, 500 products at most, three retries), asking a made-up address, with the
    file of the run before in place: a failed run must leave it as it is."""
    etl = gumroad.GumroadScraperETL()
    etl.base_url = "https://example.invalid/products/search"  # a made-up address: no site is asked
    (etl.output_dir / "gumroad_free_products.json").write_bytes(PREVIOUS_FILE)
    return etl


@pytest.mark.parametrize("dead", DEAD_OFFSETS)
def test_gumroad_an_offset_that_gives_nothing_is_asked_three_times_with_a_pause_before_each_new_ask_and_then_the_reading_ends_with_an_error(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, dead: Dead) -> None:
    """A third ask of the same offset ends the reading with an ``ETLError`` that names the offset and what was read until then, said in a line of ERROR too. Before each new ask the page waits a second."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # the loop through the helper, in case extract() falls to asyncio.run (T-321)
    browser = paged_browser_that(monkeypatch, dead.pages())
    etl = a_scraper_with_a_previous_file()  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        with pytest.raises(ETLError) as caught:
            etl.extract()

    assert browser.events == dead.trace  # asked three times, each pause in its place, and the reading ends there
    assert error_text(caught.value) == f"ETLError: {dead.line}" and caught.value.context == {"etl_name": "gumroad_scraper", "phase": "extract"}
    kept = ("WARNING", f"Offset {dead.offset} could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}")  # then the HTML of the offset is kept as evidence (T-449)
    assert [(line.level, line.message) for line in s.loud(caplog, etl.logger.name)] == [*dead.asks, ("ERROR", dead.line), kept]
    says_nothing_of_it(str(caught.value), caplog.text, *as_logged(caplog))


@pytest.mark.parametrize("dead", DEAD_OFFSETS)
def test_gumroad_through_the_base_class_a_dead_offset_fails_the_run_and_the_previous_file_stays(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, dead: Dead) -> None:
    """The base class asks the whole extraction again three times, and each attempt asks the dead offset three times: bounded now. The run then ends with ``ETLError``, the summary under ``output/`` says ``failed`` and holds what the error says, and nothing that was read is saved: the file of the run before stays byte for byte. A checkpoint stays only when a page gave products before the dead offset."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    browser = paged_browser_that(monkeypatch, dead.pages())
    etl = a_scraper_with_a_previous_file()
    deals = etl.output_dir / "gumroad_free_products.json"
    attempts = etl.max_retries + 1

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        with pytest.raises(ETLError) as caught:
            etl.run()

    assert browser.events == dead.trace * attempts  # three asks of the dead offset per attempt of the base class, and no more
    failed = f"ETLError: ETL process '{GUMROAD.name}' failed: ETLError: {dead.line}"
    assert error_text(caught.value) == failed
    assert etl.metrics.is_successful is False and etl.metrics.records_loaded == 0
    summary = json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"], summary["records_extracted"], summary["records_loaded"], summary["error_count"]) == ("failed", False, 0, 0, 1)
    assert [(entry["type"], entry["message"]) for entry in summary["errors_detail"]] == [("ETLError", f"ETLError: {dead.line}")]  # the error that came out of extract(), not the one the base class raises over it
    checkpoint = etl.checkpoint_dir / "latest.json"
    if dead.read:  # a checkpoint goes after each page that gives products: the run dies on the offset after it, and the checkpoint stays
        saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        assert (saved["metadata"], saved["processed_count"]) == ({"from_offset": 0}, dead.read)  # the offset the reading started from, and its count: how many products it had loaded goes under no key (T-441)
    else:
        assert not checkpoint.exists()  # nothing was read: no checkpoint was written
    assert deals.read_bytes() == PREVIOUS_FILE
    says_nothing_of_it(json.dumps(summary), caplog.text, *as_logged(caplog))


def test_gumroad_a_run_where_every_page_gives_products_reads_as_before_and_saves_what_it_read(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Two pages give two products each and the second says the search holds no more: each offset is asked once, with the pause between two pages where it always was, the run ends well and saves what it read next to the products of the run before."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    browser = paged_browser_that(monkeypatch, {0: a_page_of(0, 2, total=4), 2: a_page_of(2, 2, total=4)})
    etl = a_scraper_with_a_previous_file()

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        etl.run()

    assert browser.events == ["goto 0", "wait 2000", "wait 1000", "goto 2", "wait 2000"]  # each offset once, no pause before a first ask
    assert etl.metrics.is_successful and etl.metrics.records_loaded == 4  # what the run read; the product kept is added when the file is written
    saved = json.loads((etl.output_dir / "gumroad_free_products.json").read_text(encoding="utf-8"))
    assert [product["product_id"] for product in saved] == ["0-1", "0-2", "2-1", "2-2", "kept"]  # what it read first, then the run before
    assert not (etl.checkpoint_dir / "latest.json").exists()  # a run that ends well leaves no checkpoint
    assert [line.message for line in s.loud(caplog, etl.logger.name) if line.level == "ERROR" or line.message.startswith("Offset ")] == []  # nothing is said of a dead offset


def a_navigation_that_times_out() -> PlaywrightTimeoutError:
    """What the browser raises when a page does not load in time, as Playwright writes it: a ``TimeoutError``, whose call log
    names the address asked for, the key included."""
    return raised(PlaywrightTimeoutError(f'Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "{ADDRESS}", waiting until "load"'))


class Ending(NamedTuple):
    """A way the reading ends without an error, as it always did: the pages of the search, what the browser saw until the end,
    and what was said at WARNING or above."""

    pages: Callable[[], dict[int, str | BaseException]]
    trace: list[str]
    said: list[tuple[str, str]]


# What stays of the loop (T-414): a time-out ends the reading, and so does a page with no product when the search says there is
# nothing more. Neither offset is asked again, and nothing of them is counted. A time-out is a page that could not be read, so
# its HTML is kept as evidence (T-449); the search that is over keeps nothing.
ENDINGS = [
    pytest.param(
        Ending(
            pages=lambda: {0: a_page_of(0, 2, total=500), 2: a_navigation_that_times_out()},
            trace=["goto 0", "wait 2000", "wait 1000", "goto 2"],
            said=[("ERROR", "Timeout at offset 2"), ("WARNING", "Offset 2 could not be read: its HTML is kept as evidence in data/gumroad_scraper/output/debug_page_content.html")],
        ),
        id="a-time-out",
    ),
    pytest.param(
        Ending(
            pages=lambda: {0: a_page_of(0, 2, total=500), 2: a_page_of(2, 0, total=2)},
            trace=["goto 0", "wait 2000", "wait 1000", "goto 2", "wait 2000"],
            said=[("WARNING", "No products found at offset 2")],
        ),
        id="a-page-with-no-product-and-nothing-more",
    ),
]


@pytest.mark.parametrize("ending", ENDINGS)
def test_gumroad_a_time_out_or_a_page_with_nothing_more_ends_the_reading_as_before_with_what_was_read_and_no_error(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, ending: Ending) -> None:
    """A navigation that times out, and a page with no product when the search says there is nothing more, end the reading as they always did: the offset is asked once, what was read before it comes out, and no error does."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    browser = paged_browser_that(monkeypatch, ending.pages())
    etl = a_scraper_with_a_previous_file()  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        products = etl.extract()

    assert [product.product_id for product in products] == ["0-1", "0-2"]  # what the first page gave, and the reading ended at the second
    assert browser.events == ending.trace  # each offset once: neither is asked again
    assert [(line.level, line.message) for line in s.loud(caplog, etl.logger.name)] == ending.said
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- The debug page of Gumroad: kept for a page that could not be read, and for nothing else (T-449) ----------------#
#
# The HTML of the first offset was written to ``output/debug_page_content.html`` on every run, with a line at INFO, and nothing
# read the file: in production it was rewritten at every cycle. Nothing is written while the pages load now. A page that could not
# be read leaves its HTML there, as evidence: one file, overwritten by the next page that fails, and one line at WARNING names it
# by its path from the root of the project.
#
# What fails, for this scraper, is a page at which the reading ends because of it: a navigation that runs out of time (the reading
# ends with what was read before), an offset asked three times without giving a product or without loading (the reading ends with
# an error), and a page that is not the JSON of the search, which since T-480 is an offset whose end could not be read: it is asked
# three times too, and the reading ends with an error. The search that is over is not a failure: a page with no product whose JSON
# says there is nothing more keeps nothing. Nor is an ask that fails and is followed by a good one: the page is asked again, and
# nothing of it is lost.

KEPT_PAGE = Path("data") / "gumroad_scraper" / "output" / "debug_page_content.html"  # the file of the evidence, as its line names it
THE_FIRST_PAGE = a_page_of(0, 2, total=500)  # two products, in a search said to hold more
NOT_THE_SEARCH = "<html><body><h1>Un momento</h1><p>The page the site answers while it is not the search: made up for this file.</p></body></html>"  # a page that is not JSON


def the_evidence(caplog: pytest.LogCaptureFixture, etl: gumroad.GumroadScraperETL) -> list[tuple[str, str]]:
    """``(level, message)`` of each line of the run of ``etl`` that speaks of the evidence."""
    return [(line.level, line.message) for line in s.loud(caplog, etl.logger.name) if "evidence" in line.message]


def nothing_is_kept(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """No file of evidence is under the root of the project, and no message of the run speaks of one."""
    assert not (root / KEPT_PAGE).exists()
    said = "\n".join(record.getMessage() for record in caplog.records).lower()
    assert "evidence" not in said and "debug" not in said, said


def what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line of the reading quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


class LostPage(NamedTuple):
    """A page of the search that could not be read: the pages of the search, the offset that is lost, the HTML the browser holds
    when the reading ends (what the evidence keeps), the products read before it, ``None`` when the reading ends with them or the
    error it ends with, and what is said at WARNING or above besides the line of the evidence."""

    pages: Callable[[], dict[int, str | BaseException]]
    offset: int
    held: str
    read: list[str]
    ends: type[BaseException] | None
    said: list[tuple[str, str]]


def a_lost_offset(dead: Dead) -> LostPage:
    """One of the two offsets that give nothing (T-414), as a page that could not be read: the browser still holds the page before it."""
    return LostPage(pages=dead.pages, offset=dead.offset, held=dead.pages()[0], read=["0-1", "0-2"] if dead.read else [], ends=ETLError, said=[*dead.asks, ("ERROR", dead.line)])


LOST_PAGES = [
    *[pytest.param(a_lost_offset(case.values[0]), id=case.id) for case in DEAD_OFFSETS],  # an offset that gives nothing is a page that could not be read
    pytest.param(LostPage(pages=lambda: {0: THE_FIRST_PAGE, 2: a_navigation_that_times_out()}, offset=2, held=THE_FIRST_PAGE, read=["0-1", "0-2"], ends=None, said=[("ERROR", "Timeout at offset 2")]), id="a-navigation-that-runs-out-of-time"),
    # A page that is not the JSON of the search is an offset whose end could not be read (T-480): asked three times, like an offset that cannot be loaded
    pytest.param(
        LostPage(
            pages=lambda: {0: THE_FIRST_PAGE, 2: NOT_THE_SEARCH},
            offset=2,
            held=NOT_THE_SEARCH,
            read=["0-1", "0-2"],
            ends=ETLError,
            said=[("ERROR", f"Failed to parse JSON response at offset 2: JSONDecodeError: {what_the_decoder_says(NOT_THE_SEARCH)}"), ("ERROR", f"Error at offset 2: JSONDecodeError: {what_the_decoder_says(NOT_THE_SEARCH)}")] * 3 + [("ERROR", f"Offset 2 asked 3 times in a row, the last time it failed with JSONDecodeError: {what_the_decoder_says(NOT_THE_SEARCH)}: the run ends with 2 products read")],
        ),
        id="a-page-that-is-not-the-search",
    ),
]


def test_gumroad_pages_that_load_leave_no_page_and_no_line(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. The HTML of the first offset used to be saved on every run, with a line at INFO. Two offsets give their products and the run ends well: no file is written and no line speaks of one, at any level."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    paged_browser_that(monkeypatch, {0: a_page_of(0, 2, total=4), 2: a_page_of(2, 2, total=4)})
    etl = a_scraper_with_a_previous_file()

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        etl.run()

    assert etl.metrics.is_successful and etl.metrics.records_loaded == 4
    nothing_is_kept(scraper_root, caplog)


def test_gumroad_the_end_of_the_search_keeps_nothing(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """T-449. A page with no product whose JSON says there is nothing more is not a page that failed: it is the search that is over. No file is written and no line speaks of one."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    paged_browser_that(monkeypatch, {0: a_page_of(0, 2, total=2), 2: a_page_of(2, 0, total=2)})
    etl = a_scraper_with_a_previous_file()  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        products = etl.extract()

    assert [product.product_id for product in products] == ["0-1", "0-2"]
    nothing_is_kept(scraper_root, caplog)


@pytest.mark.parametrize("lost", LOST_PAGES)
def test_gumroad_a_page_that_could_not_be_read_leaves_its_html_as_evidence_and_one_line_names_the_file(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, lost: LostPage) -> None:
    """T-449. The page is lost to the file: the HTML the browser holds is written under ``output/``, and one line at WARNING names the offset and the file by its path from the root of the project. The reading ends with what was read or with its error, as the row says (since T-480 an offset whose end could not be read is asked three times and ends with its error), and every other line is the one it always wrote. No address is in any line."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    paged_browser_that(monkeypatch, lost.pages())
    etl = a_scraper_with_a_previous_file()  # built before caplog is attuned, to read the name of its logger off it (T-491)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        if lost.ends is None:
            products = etl.extract()
            assert [product.product_id for product in products] == lost.read
        else:
            with pytest.raises(lost.ends):
                etl.extract()

    said = [(line.level, line.message) for line in s.loud(caplog, etl.logger.name)]
    evidence = ("WARNING", f"Offset {lost.offset} could not be read: its HTML is kept as evidence in {KEPT_PAGE.as_posix()}")
    assert [line for line in said if "evidence" in line[1]] == [evidence]  # one line for the evidence
    assert [line for line in said if line != evidence] == lost.said  # and the reading said what it always said
    assert (scraper_root / KEPT_PAGE).read_text(encoding="utf-8") == lost.held  # the HTML the browser held for the page that was lost
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# What can fail when the evidence is kept: the browser raises for the HTML of the page (a page that runs out of time, whose HTML the
# reading never asks for), or the file cannot be written. The last row is an offset asked three times (T-414, T-480): its reading
# ends with the error it always raises now, evidence or none.
WITHOUT_THE_EVIDENCE = [
    pytest.param(lambda: {0: THE_FIRST_PAGE, 2: a_navigation_that_times_out()}, 2, "the HTML", None, id="the-browser-raises-for-the-html"),
    pytest.param(lambda: {0: THE_FIRST_PAGE, 2: a_navigation_that_times_out()}, 2, "the file", None, id="the-file-cannot-be-written"),
    pytest.param(lambda: {0: THE_FIRST_PAGE, 2: NOT_THE_SEARCH}, 2, "the file", ETLError, id="not-the-search-and-the-file-cannot-be-written"),
]


@pytest.mark.parametrize(("pages", "offset", "what", "ends"), WITHOUT_THE_EVIDENCE)
def test_gumroad_when_the_evidence_cannot_be_kept_one_line_says_so_and_the_reading_ends_as_it_would(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, pages: Callable[[], dict[int, str | BaseException]], offset: int, what: str, ends: type[BaseException] | None) -> None:
    """T-449. The HTML of the page that was lost cannot be had, or its file cannot be written: one line at WARNING says it, with the class of the error and none of its address, no file is there, and the reading still ends the way it ends without the evidence: with what it read, or with the error of an offset asked three times."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    browser = paged_browser_that(monkeypatch, pages())
    etl = a_scraper_with_a_previous_file()
    mistake = an_error_naming_the_address()
    if what == "the HTML":

        async def content() -> str:
            if len(browser.visited) > 1:  # the second offset was asked for: from here only the evidence asks for the HTML
                raise mistake
            return browser.page

        monkeypatch.setattr(browser, "content", content)
    else:
        etl.enable_checkpointing = False  # no checkpoint is written on the way: the one write that can fail is the one of the evidence
        monkeypatch.setattr(Path, "write_text", fails_with(mistake))

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        if ends is None:
            products = etl.extract()
        else:
            with pytest.raises(ends):
                etl.extract()

    if ends is None:
        assert [product.product_id for product in products] == ["0-1", "0-2"]  # the reading ends as it ends without the evidence
    assert the_evidence(caplog, etl) == [("WARNING", f"The HTML of offset {offset} could not be kept as evidence: ValueError")]
    assert not (scraper_root / KEPT_PAGE).exists()
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- What a run of Gumroad says at INFO: once per run, and once per offset at DEBUG (T-449) ------------------------#
#
# In production one run asks 56 offsets, and wrote five lines at INFO for each: “Scraping from offset”, “Found N products”,
# “Extracted N products”, “More results available”, and the checkpoint of the base class (that line is not this module's). The
# lines that fire once per offset go out at DEBUG now, with the same wording. The ones that fire once per run stay at INFO, and
# the total of the reading says from how many offsets it read. The line of each address asked for stays at INFO (T-446).

MODULE = "gumroad_scraper_etl.py"  # the file of the lines of the module, as a record names it: the base class writes under the same logger
ONCE_PER_OFFSET = ("Scraping from offset", "Found 2 products at offset", "products from offset", "More results available")  # what each one says, for a page of two products


def said_by_the_module(caplog: pytest.LogCaptureFixture, level: str) -> list[str]:
    """The messages of the lines at ``level`` that the module of Gumroad writes."""
    return [record.getMessage() for record in caplog.records if record.levelname == level and record.filename == MODULE]


def info_once_per_run(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines at INFO of the module besides the one of each address asked for: that one fires once per offset and stays at INFO (T-446)."""
    return [message for message in said_by_the_module(caplog, "INFO") if not message.startswith("Generated URL: ")]


@pytest.mark.parametrize("offsets", [1, 3, 12, 40])
def test_gumroad_the_lines_that_fire_once_per_offset_are_read_at_debug_and_a_run_says_fewer_than_ten_lines_at_info(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, offsets: int) -> None:
    """T-449. A search of ``offsets`` offsets, each giving two products, is read to the last product the run may load. Each line that fires once per offset is read at DEBUG, once per offset; the lines at INFO of the module, besides those of the addresses, are fewer than ten whatever the number of offsets; and the total of the run says from how many offsets it read."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    paged_browser_that(monkeypatch, {offset: a_page_of(offset, 2, total=10**6) for offset in range(0, 2 * offsets, 2)}, cap=2 * offsets)  # two products an offset, in a search that holds more
    etl = a_scraper_with_a_previous_file()
    etl.max_items = 2 * offsets

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        etl.run()

    assert etl.metrics.is_successful and etl.metrics.records_loaded == 2 * offsets
    info = info_once_per_run(caplog)
    assert len(info) < 10, info  # whatever the number of offsets
    for wording in ONCE_PER_OFFSET:
        lines = [(record.levelname, record.getMessage()) for record in caplog.records if record.filename == MODULE and wording in record.getMessage()]
        assert len(lines) == offsets and {level for level, _ in lines} == {"DEBUG"}, wording  # once per offset, at DEBUG alone
    assert f"Extracted {2 * offsets} total products from {offsets} offset{'' if offsets == 1 else 's'}, {2 * offsets} items max" in info  # the total of the run says from how many offsets it read
    assert len(said_by_the_module(caplog, "INFO")) - len(info) == offsets  # and the line of each address asked for, once per offset (T-446)


THE_END_OF_THE_SEARCH = [
    pytest.param({0: a_page_of(0, 2, total=2)}, "Reached end of available results at offset 0", id="after-the-products-of-the-last-page"),
    pytest.param({0: a_page_of(0, 2, total=4), 2: a_page_of(2, 0, total=2)}, "No more results available at offset 2", id="at-a-page-with-no-product"),
]


@pytest.mark.parametrize(("pages", "line"), THE_END_OF_THE_SEARCH)
def test_gumroad_the_end_of_the_search_is_said_once_at_info_and_its_offset_at_debug(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, pages: dict[int, str], line: str) -> None:
    """T-449. The search that is over is said by “All results processed”, once per run, at INFO; the offset at which the reading ended is said at DEBUG; and the total says from how many offsets it read."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    paged_browser_that(monkeypatch, pages)
    etl = a_scraper_with_a_previous_file()
    caplog.clear()  # the line of the initialization of the ETL is not one of its reading

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        products = etl.extract()

    assert [product.product_id for product in products] == ["0-1", "0-2"]
    said = [(record.levelname, record.getMessage()) for record in caplog.records if record.filename == MODULE and record.getMessage() in (line, "All results processed: 2/2")]
    assert said == [("INFO", "All results processed: 2/2"), ("DEBUG", line)]
    assert info_once_per_run(caplog) == ["All results processed: 2/2", "Extracted 2 total products from 1 offset, 500 items max"]  # the reading says two lines at INFO: the search is over, and its total


# --- Gumroad: the reading gets a loop, and is made once (T-441) ---#
#
# ``extract()`` wrapped the whole reading in a handler of ``RuntimeError``, for the thread where asyncio has no loop to give, and
# answered with it any such error raised inside the reading, by the browser or by asyncio: a second run of the whole reading.
# Which way the reading gets a loop is decided before any of it runs now, on whether a loop runs in the thread that calls: one
# reading per call, and an error raised inside it comes out.


class ReadPagedBrowser(PagedBrowser):
    """The browser of the scraper of Gumroad over a search, which counts its readings: the browser is entered once per reading."""

    def __init__(self, pages: dict[int, str | BaseException]) -> None:
        super().__init__(pages)
        self.readings = 0

    async def __aenter__(self) -> "ReadPagedBrowser":
        self.readings += 1
        return self


def read_paged_browser_that(monkeypatch: pytest.MonkeyPatch, pages: dict[int, str | BaseException]) -> ReadPagedBrowser:
    """Make ``async_playwright()`` answer, for the module of Gumroad, a browser over ``pages`` that counts its readings."""
    browser = ReadPagedBrowser(pages)
    monkeypatch.setattr(gumroad, "async_playwright", lambda: browser)
    return browser


def calling_from_inside_a_loop(etl: gumroad.GumroadScraperETL) -> list[gumroad.GumroadRawData]:
    """``extract()`` as a caller that has a loop of its own makes it: from a coroutine that a loop runs, through the helper (T-321)."""

    async def calling() -> list[gumroad.GumroadRawData]:
        return etl.extract()

    return run_coroutine(calling())


# The two threads ``extract()`` can be called from.
CALLERS = [pytest.param(lambda etl: etl.extract(), id="from-a-thread-where-no-loop-runs"), pytest.param(calling_from_inside_a_loop, id="from-inside-a-running-loop")]


@pytest.mark.parametrize("call", CALLERS)
def test_gumroad_the_reading_is_made_once_whatever_thread_asks_for_it(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, call: Callable[[gumroad.GumroadScraperETL], list[gumroad.GumroadRawData]]) -> None:
    """A thread where no loop runs gets the reading on a loop of its own, and a thread where one runs gets it on another loop, in a thread of its own: the same products come out, and the browser is entered once."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # the loop through the helper, in a thread (T-321)
    browser = read_paged_browser_that(monkeypatch, {0: a_page_of(0, 2, total=2)})

    products = call(gumroad.GumroadScraperETL(max_items=48))

    assert [product.product_id for product in products] == ["0-1", "0-2"] and browser.readings == 1


# An error raised inside the reading, before its first navigation. ``RuntimeError`` is the class the old handler caught.
RAISED_INSIDE_THE_READING = [pytest.param(lambda: raised(RuntimeError("Event loop is closed")), id="a-RuntimeError"), pytest.param(a_local_error, id="another-error")]


@pytest.mark.parametrize("call", CALLERS)
@pytest.mark.parametrize("failing", RAISED_INSIDE_THE_READING)
def test_gumroad_an_error_raised_inside_the_reading_comes_out_and_the_reading_is_not_made_again(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, call: Callable[[gumroad.GumroadScraperETL], list[gumroad.GumroadRawData]], failing: Callable[[], BaseException]) -> None:
    """The browser gives no context: the error is raised before any navigation, outside the handlers of the loop. ``extract()`` caught every ``RuntimeError`` there and answered it with a second run of the whole reading. The error comes out now, the same object, after one reading."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    browser = read_paged_browser_that(monkeypatch, {0: a_page_of(0, 2, total=2)})
    mistake = failing()
    monkeypatch.setattr(browser, "new_context", fails_with_async(mistake))

    with pytest.raises(type(mistake)) as caught:
        call(gumroad.GumroadScraperETL(max_items=48))

    assert caught.value is mistake and browser.readings == 1
    assert browser.visited == []  # no page is asked for: the reading died before its first navigation


# --- Gumroad: what the checkpoint holds, and what the reading that finds it does (T-441) ---#
#
# The checkpoint held ``items_loaded`` too, how many products the reading had loaded, and nothing read it back: a reading that
# finds a checkpoint takes its ``from_offset`` and starts its own count at zero. That stays as it is. What the reading before had
# read went with it, and a reading that skipped those products would hand ``load`` the tail of the search alone: for a first run,
# which merges nothing, that is a file without its head. The key is no longer written.


def a_checkpoint_left_behind(etl: gumroad.GumroadScraperETL, from_offset: int, items_loaded: int) -> Path:
    """A checkpoint under ``checkpoints/latest.json``, as one stays when a reading dies after it saved it (T-414): ``from_offset`` is
    the offset the reading started from, and ``items_loaded`` is there as the code wrote it until T-441."""
    left = etl_base.ETLCheckpoint(etl_name=etl.name, checkpoint_id=f"{etl.name}_left-behind", timestamp=gumroad.utc_now(), processed_count=items_loaded, metadata={"from_offset": from_offset, "items_loaded": items_loaded})
    path = etl.checkpoint_dir / "latest.json"
    path.write_text(left.model_dump_json(indent=2), encoding="utf-8")
    return path


# What the checkpoint left behind names, how many products the reading may load, the pages of the search, and what the browser
# sees. Both checkpoints say 96 products were loaded: the reading starts at the offset the checkpoint names, not 96 products on.
LEFT_BEHIND = [
    pytest.param(0, 96, {0: a_page_of(0, 48, total=96), 48: a_page_of(48, 48, total=96)}, ["goto 0", "wait 2000", "wait 1000", "goto 48", "wait 2000"], id="offset-0-two-pages-again"),
    pytest.param(48, 48, {48: a_page_of(48, 48, total=96)}, ["goto 48", "wait 2000"], id="offset-48-one-page"),
]


@pytest.mark.parametrize(("from_offset", "max_items", "pages", "trace"), LEFT_BEHIND)
def test_gumroad_a_reading_that_finds_a_checkpoint_starts_again_at_the_offset_it_names_with_its_count_at_zero(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, from_offset: int, max_items: int, pages: dict[int, str | BaseException], trace: list[str]) -> None:
    """The reading takes the ``from_offset`` of the checkpoint, as it always did, and counts its products from zero: it loads as many again as it may. What the checkpoint says of the products loaded before is not read: the run ends well, and the checkpoint goes."""
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    etl = a_scraper_with_a_previous_file()
    etl.max_items = max_items
    a_checkpoint_left_behind(etl, from_offset, items_loaded=96)
    browser = paged_browser_that(monkeypatch, pages)

    with caplog.at_level(logging.INFO, logger=etl.logger.name):
        etl.run()

    assert browser.events == trace  # the first offset asked is the one the checkpoint names, and the reading goes on from there
    assert f"Resuming from offset {from_offset}" in caplog.text
    assert etl.metrics.is_successful and etl.metrics.records_loaded == max_items
    assert not (etl.checkpoint_dir / "latest.json").exists()  # a run that ends well leaves no checkpoint


# --- The logger of a scraper is named with the path of its module (T-441, T-447) ---#
#
# The cycle runs each script by its path, where ``__name__`` is ``__main__``, so a script names its logger with its own dotted path
# (AGENTS.md): its lines carry the module in the common log. The module of Gumroad named it ``GumroadETL`` and that of Viajeros
# ``ViajerosPrivatasETL``, by hand (the second with a misspelling).

NAMED_BY_PATH = [pytest.param(GUMROAD, id="gumroad"), pytest.param(VIAJEROS, id="viajeros")]


@pytest.mark.parametrize("listing", NAMED_BY_PATH)
def test_the_logger_of_the_module_is_named_with_the_path_of_its_module(monkeypatch: pytest.MonkeyPatch, scraper_root: Path, caplog: pytest.LogCaptureFixture, listing: Listing) -> None:
    """The logger of the module carries the path of the module, and the line of the entry point comes out under that name."""
    assert listing.module.logger.name == listing.module.__name__
    monkeypatch.setattr(listing.scraper, "run", fails_with(a_local_error()))
    monkeypatch.setattr(sys, "argv", listing.argv)

    with caplog.at_level(logging.WARNING), pytest.raises(ValueError):
        listing.module.main()

    assert [(record.name, record.getMessage()) for record in caplog.records if record.getMessage().startswith(SCRAPER_FAILED)] == [(listing.module.__name__, f"{SCRAPER_FAILED}: ValueError: the answer holds no price")]


# --- The lines that quoted the error as it was: what each says now (the class of T-447) ----------------------------#
#
# Handlers of the package printed the exception as it was, ``{e}``. None of them stands around a request alone, so the guard of T-410
# left each alone and no table held them; but a handler that catches everything catches the browser too, whose error carries the call
# log with the address that was asked for, the key included, and a local error raised over a request error, or built with an address,
# carries it as well. Each line says now what ``error_text`` keeps of the error (T-410): the class, and the message of a local error
# alone. The level, the logger and the rest of the wording stay, and each handler still catches what it caught.
#
# A row is one line: what makes its stage raise and runs it, the level of the line, and what the line says before the error. The stage
# is given an error of a class its handler catches, in the three ways of ``THREE_WAYS``. A handler that catches the error of the
# decoder alone never sees an address (the decoder writes its message itself), and its line had no class: it read like a sentence of
# the site. A row of the decoder is given a document the real decoder refuses, and says the class, then the message.
#
# The log is read at DEBUG for every row, the one line of Pluralsight that is at DEBUG among them. The addresses are looked for at
# WARNING and above, as everywhere in this file: a line at INFO may name one (T-446), and so may one at DEBUG.


class _Json:
    """The ``json`` of a module with one of its names doubled: every other name is the library's."""

    def __init__(self, **doubled: Any) -> None:
        self.__dict__["_doubled"] = doubled

    def __getattr__(self, name: str) -> Any:
        try:
            return self._doubled[name]
        except KeyError:
            return getattr(json, name)


class Quoted(NamedTuple):
    """One line that quoted the error.

    ``stage`` makes its stage raise ``mistake`` and runs it; a row of the decoder is given the document there, which its stage hands to
    the real decoder. ``kind`` is the class of the error the stage is given: one its handler catches. ``said`` gives what the lines
    say, given what ``error_text`` keeps of the error and the root of the project, for a row whose lines are not one line that says
    ``<line>: <what error_text keeps>``.
    """

    id: str
    stage: Callable[[pytest.MonkeyPatch, Path, BaseException | str], object]
    level: str
    line: str
    kind: type[Exception] = ValueError
    said: Callable[[str, Path], list[str]] | None = None

    def lines(self, text: str, where: Path) -> list[str]:
        """What the lines of the row say once ``error_text`` has spoken."""
        return [f"{self.line}: {text}"] if self.said is None else self.said(text, where)


def over_a_request_error_of(kind: type[Exception]) -> BaseException:
    """An error of ``kind`` raised while the error of a request was being handled: the chain holds the two."""
    try:
        raise no_answer()
    except requests.exceptions.ConnectionError as request_error:
        with pytest.raises(kind) as caught:
            raise kind("the answer holds no price") from request_error
        return caught.value


def ways_of(kind: type[Exception]) -> list[tuple[Callable[[], BaseException], str, str]]:
    """The three ways of ``THREE_WAYS`` for an error of ``kind``: what makes it, what ``error_text`` keeps of it, and the name of the way."""
    return [
        (lambda: raised(kind("the answer holds no price")), f"{kind.__name__}: {kind('the answer holds no price')}", "local-error"),
        (lambda: raised(kind(f"the answer of {ADDRESS} is not a list")), kind.__name__, "naming-the-address"),
        (lambda: over_a_request_error_of(kind), kind.__name__, "over-a-request-error"),
    ]


def the_cases(rows: list[Quoted]) -> list[Any]:
    """Each row of ``rows`` with each of the three ways of its kind of error."""
    return [pytest.param(row, failing, text, id=f"{row.id}-{way}") for row in rows for failing, text, way in ways_of(row.kind)]


def what_loud_lines_say(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every line at WARNING or above, twice: its message, and as the rotating file of the project writes it."""
    loud = [record for record in caplog.records if record.levelno >= logging.WARNING]
    return [*[record.getMessage() for record in loud], *[StructuredFormatter().format(record) for record in loud]]


# Gumroad: ten lines. Eight are reached by a stage that is made to raise; two catch the error of the decoder alone. The line of the
# check of the end of the search went with its handlers (T-480): the offset whose end cannot be read is one that could not be read.


def a_scraper_under(monkeypatch: pytest.MonkeyPatch, where: Path) -> gumroad.GumroadScraperETL:
    """The scraper of Gumroad with its folders under ``where``, asking a made-up address, and its loop through the helper of the suite (T-321)."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(where))
    monkeypatch.setattr(asyncio, "run", run_coroutine)
    etl = gumroad.GumroadScraperETL(max_items=48)
    etl.base_url = "https://example.invalid/products/search"
    return etl


def a_raw_product(raw_content: str = '{"name": "A toy made for this file", "url": "https://example.invalid/l/a-toy"}') -> gumroad.GumroadRawData:
    """One product as the reading of an offset hands it to the transform."""
    return gumroad.GumroadRawData(product_id="0-1", raw_content=raw_content, fetched_at=gumroad.utc_now(), page_number=1, position=1)


def a_product(etl: gumroad.GumroadScraperETL) -> gumroad.GumroadProduct:
    """One product as the transform hands it to the load."""
    return etl._parse_product_html(a_raw_product())


def a_page_of_one_product() -> ListingBrowser:
    """The page of offset 0 as its extractor reads it after the navigation: one product, in a search that holds no more."""
    return ListingBrowser(None, a_page_of(0, 1, total=1))


def a_scraper_after_a_run(monkeypatch: pytest.MonkeyPatch, where: Path) -> gumroad.GumroadScraperETL:
    """The scraper with the file of the run before in place, holding one product."""
    etl = a_scraper_under(monkeypatch, where)
    (etl.output_dir / "gumroad_free_products.json").write_bytes(PREVIOUS_FILE)
    return etl


def _gumroad_a_product_that_cannot_be_recorded(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """Offset 0 is read, and the record of its one product cannot be built: the product is lost, and the offset gives the others."""
    etl = a_scraper_under(monkeypatch, where)
    monkeypatch.setattr(gumroad, "GumroadRawData", fails_with(mistake))
    return run_coroutine(etl._extract_product_data(a_page_of_one_product(), 0))


def _gumroad_a_page_whose_content_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """Offset 0 loaded, and its content cannot be read: the offset gives no product."""
    etl = a_scraper_under(monkeypatch, where)
    page = a_page_of_one_product()
    monkeypatch.setattr(page, "content", fails_with_async(mistake))
    return run_coroutine(etl._extract_product_data(page, 0))


REFUSED_RECORD = "Record 1 of the file of the run before is not a product the model takes"
UNREAD_FILE = "The file of the run before could not be read whole"


def _gumroad_a_product_of_the_run_before_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The file of the run before holds one product whose record cannot be rebuilt: the reading ends with ``ETLError`` before anything is written (T-493). Until 2026-12-08 the record was skipped, with a line of warning."""
    etl = a_scraper_after_a_run(monkeypatch, where)
    monkeypatch.setattr(gumroad, "GumroadProduct", fails_with(mistake))
    with pytest.raises(ETLError) as caught:
        etl._load_existing_data()
    assert caught.value.__cause__ is mistake  # the error of the record is under the one the reading ends with


def _gumroad_a_file_of_the_run_before_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The file of the run before cannot be read as a whole: the reading ends with ``ETLError`` before anything is written (T-493). Until 2026-12-08 the run started from nothing, with a line of error. The file is read through the helper every such ETL shares since 2026-12-09 (T-496), so its decoder is the one doubled."""
    etl = a_scraper_after_a_run(monkeypatch, where)
    monkeypatch.setattr(previous_file, "json", _Json(loads=fails_with(mistake)))
    with pytest.raises(ETLError) as caught:
        etl._load_existing_data()
    assert caught.value.__cause__ is mistake


def _gumroad_a_product_that_cannot_be_transformed(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """One product is handed to the transform, and its parsing raises out of itself: the product is skipped."""
    etl = a_scraper_under(monkeypatch, where)
    monkeypatch.setattr(etl, "_parse_product_html", fails_with(mistake))
    return etl.transform([a_raw_product()])


def _gumroad_a_product_whose_data_cannot_be_parsed(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The JSON of one product is read, and its record cannot be built: the product gives none."""
    etl = a_scraper_under(monkeypatch, where)
    monkeypatch.setattr(gumroad, "GumroadProduct", fails_with(mistake))
    return etl._parse_product_html(a_raw_product())


def _gumroad_a_json_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The load cannot write its JSON file: its CSV is written all the same, as before."""
    etl = a_scraper_under(monkeypatch, where)
    monkeypatch.setattr(gumroad, "write_json_whole", fails_with(mistake))
    etl.load([a_product(etl)])


def _gumroad_a_csv_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The load wrote its JSON file and cannot write its CSV."""
    etl = a_scraper_under(monkeypatch, where)
    monkeypatch.setattr("pandas.DataFrame.to_csv", fails_with(mistake))
    etl.load([a_product(etl)])


def _gumroad_a_page_that_is_not_the_search(monkeypatch: pytest.MonkeyPatch, where: Path, _: None) -> list:
    """Offset 0 answers a page that is not the JSON of the search: the extractor reads no product from it and says so. (The reading
    that follows asks the offset three times and ends with an error: T-480, in ``test_gumroad_scraper_etl.py``.)"""
    etl = a_scraper_under(monkeypatch, where)
    return run_coroutine(etl._extract_product_data(ListingBrowser(None, NOT_THE_SEARCH), 0))


def _gumroad_a_product_whose_json_cannot_be_decoded(monkeypatch: pytest.MonkeyPatch, where: Path, _: None) -> None:
    """One product is handed to the transform with a content that is not JSON."""
    return a_scraper_under(monkeypatch, where)._parse_product_html(a_raw_product("Not JSON: the content of a product, made for this file"))


GUMROAD_QUOTED = [
    Quoted(id="gumroad-a-product-that-cannot-be-recorded", stage=_gumroad_a_product_that_cannot_be_recorded, level="WARNING", line="Error extracting product 1 at offset 0"),
    Quoted(id="gumroad-a-page-whose-content-cannot-be-read", stage=_gumroad_a_page_whose_content_cannot_be_read, level="ERROR", line="Error extracting products at offset 0"),
    Quoted(id="gumroad-a-product-of-the-run-before-that-cannot-be-read", stage=_gumroad_a_product_of_the_run_before_that_cannot_be_read, level="ERROR", line=REFUSED_RECORD, said=lambda text, where: [f"{REFUSED_RECORD} ({text}): the run ends here and leaves the file as it is"]),  # the class of the error in parentheses (T-493), not after a colon
    Quoted(id="gumroad-a-file-of-the-run-before-that-cannot-be-read", stage=_gumroad_a_file_of_the_run_before_that_cannot_be_read, level="ERROR", line=UNREAD_FILE, said=lambda text, where: [f"{UNREAD_FILE} ({text}): the run ends here and leaves the file as it is"]),
    Quoted(id="gumroad-a-product-that-cannot-be-transformed", stage=_gumroad_a_product_that_cannot_be_transformed, level="ERROR", line="Error transforming product 0-1"),
    Quoted(id="gumroad-a-product-whose-data-cannot-be-parsed", stage=_gumroad_a_product_whose_data_cannot_be_parsed, level="ERROR", line="Error parsing product data for 0-1"),
    Quoted(id="gumroad-a-json-file-that-cannot-be-written", stage=_gumroad_a_json_file_that_cannot_be_written, level="ERROR", line="Error saving JSON file"),
    Quoted(id="gumroad-a-csv-file-that-cannot-be-written", stage=_gumroad_a_csv_file_that_cannot_be_written, level="ERROR", line="Error saving CSV file"),
]

GUMROAD_DECODER = [
    pytest.param(Quoted(id="gumroad-a-page-that-is-not-the-search", stage=_gumroad_a_page_that_is_not_the_search, level="ERROR", line="Failed to parse JSON response at offset 0"), NOT_THE_SEARCH, id="gumroad-a-page-that-is-not-the-search"),
    pytest.param(Quoted(id="gumroad-a-product-whose-json-cannot-be-decoded", stage=_gumroad_a_product_whose_json_cannot_be_decoded, level="ERROR", line="Error parsing JSON for product 0-1"), "Not JSON: the content of a product, made for this file", id="gumroad-a-product-whose-json-cannot-be-decoded"),
]

# Audible: two lines, both in the load.


def a_release() -> dict[str, Any]:
    """One release as the transform hands it to the load, read from the page of this file."""
    return audible.to_record(audible.parse_releases_page(f"<html><body><ul>{A_PAGE_OF_RELEASES}</ul></body></html>")[0])


def _audible_a_json_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The load cannot write its JSON file: its CSV is written all the same, as before."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(where))
    monkeypatch.setattr(audible, "write_json_whole", fails_with(mistake))
    audible.AudibleReleasesETL(max_pages=3).load([a_release()])


def _audible_a_csv_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The load wrote its JSON file and cannot write its CSV."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(where))
    monkeypatch.setattr("pandas.DataFrame.to_csv", fails_with(mistake))
    audible.AudibleReleasesETL(max_pages=3).load([a_release()])


AUDIBLE_QUOTED = [
    Quoted(id="audible-a-json-file-that-cannot-be-written", stage=_audible_a_json_file_that_cannot_be_written, level="ERROR", line="Failed creating JSON"),
    Quoted(id="audible-a-csv-file-that-cannot-be-written", stage=_audible_a_csv_file_that_cannot_be_written, level="ERROR", line="Failed creating CSV"),
]

# DeepLearningAI: four lines. Three are reached by a stage that is made to raise, one of them with a ``KeyError``, the local class its
# handler catches besides the error of the decoder; that one has a row of the decoder too.


class _AnElementWithProps:
    """An element of a course as the extractor reads it: it has tracking properties, and nothing else of what the extractor looks for.

    Its properties are an error, raised when they are read, or their text.
    """

    def __init__(self, props: BaseException | str) -> None:
        self._props = props

    def find(self, *args: Any, **options: Any) -> Any:
        return self if "attrs" in options else None

    def __getitem__(self, name: str) -> str:
        if isinstance(self._props, BaseException):
            raise self._props
        return self._props


A_COURSE = {"title": "A course made for this file", "url": ADDRESS, "provider": "Coursera"}  # at a made-up address, the key included


def a_scraper_of_a_catalog(monkeypatch: pytest.MonkeyPatch, where: Path) -> deeplearningai.ClassCentralScraper:
    """The scraper of DeepLearningAI with its folder under ``where``: the root of the project is doubled, and no folder of the checkout is made.

    ``ensure_directories`` makes the folders it is asked for under ``where``, as the real one does under the root of the project: since T-477 the
    scraper no longer creates its debug folder when it is built, which is what made the folder of the catalog exist here.
    """
    monkeypatch.setattr(deeplearningai, "get_project_root", lambda: str(where))
    monkeypatch.setattr(deeplearningai, "ensure_directories", lambda directories: [Path(where, directory).mkdir(parents=True, exist_ok=True) for directory in directories])
    return deeplearningai.ClassCentralScraper(max_pages=1)


def _deeplearningai_props_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> dict:
    """The tracking properties of a course are read, and reading them raises: the course is kept, without them."""
    return a_scraper_of_a_catalog(monkeypatch, where).extract_course_info(_AnElementWithProps(mistake), None)


def _deeplearningai_a_course_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The first look into an element of a course raises: the course gives none."""
    return a_scraper_of_a_catalog(monkeypatch, where).extract_course_info(SimpleNamespace(find=fails_with(mistake)), None)


def _deeplearningai_a_csv_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The catalog was written as JSON, and its CSV cannot be: the save ends well, as before."""
    monkeypatch.setattr("pandas.DataFrame.to_csv", fails_with(mistake))
    a_scraper_of_a_catalog(monkeypatch, where).save_courses([A_COURSE])


def _deeplearningai_the_file_of_the_last_run_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The catalog was written as JSON, and the file of the last run cannot be: the error comes out, as before, and the script exits 1."""
    monkeypatch.setattr(deeplearningai, "write_json_whole", fails_with(mistake))
    with pytest.raises(type(mistake)):
        a_scraper_of_a_catalog(monkeypatch, where).save_courses([A_COURSE])


def _deeplearningai_props_that_are_not_json(monkeypatch: pytest.MonkeyPatch, where: Path, document: str) -> dict:
    """The tracking properties of a course hold a text that is not JSON: the course is kept, without them, as before."""
    return a_scraper_of_a_catalog(monkeypatch, where).extract_course_info(_AnElementWithProps(document), None)


DEEPLEARNINGAI_QUOTED = [
    Quoted(id="deeplearningai-props-that-cannot-be-read", stage=_deeplearningai_props_that_cannot_be_read, level="WARNING", line="Error extracting track props", kind=KeyError),
    Quoted(id="deeplearningai-a-course-that-cannot-be-read", stage=_deeplearningai_a_course_that_cannot_be_read, level="ERROR", line="Error extracting course info"),
    Quoted(id="deeplearningai-a-csv-file-that-cannot-be-written", stage=_deeplearningai_a_csv_file_that_cannot_be_written, level="WARNING", line="Could not save courses to CSV"),
    Quoted(id="deeplearningai-the-file-of-the-last-run-that-cannot-be-written", stage=_deeplearningai_the_file_of_the_last_run_that_cannot_be_written, level="ERROR", line="Error saving courses"),
]

DEEPLEARNINGAI_DECODER = [
    pytest.param(Quoted(id="deeplearningai-props-that-are-not-json", stage=_deeplearningai_props_that_are_not_json, level="WARNING", line="Error extracting track props"), "Not JSON: the properties of a course, made for this file", id="deeplearningai-props-that-are-not-json"),
]

# Scavenging: three lines, and each names a file by its path. Two are reached by a stage that is made to raise; one catches the error of
# the decoder alone.


AN_ENTRY = {"title": "One entry made for this file", "link": "https://example.invalid/t/1", "published": "2026-12-01"}  # at a made-up address
THE_ENTRIES_JSON = "courses_rss_entries.json"
THE_ENTRIES_CSV = "courses_rss_entries.csv"


def _scavenging_a_json_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The entries cannot be written as JSON: their CSV is written all the same, as before."""
    monkeypatch.setattr(scavenging, "write_json_whole", fails_with(mistake))
    scavenging._write_output([AN_ENTRY], where / THE_ENTRIES_JSON, where / THE_ENTRIES_CSV)


def _scavenging_a_csv_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The entries were written as JSON, and cannot be as CSV."""
    monkeypatch.setattr("pandas.DataFrame.to_csv", fails_with(mistake))
    scavenging._write_output([AN_ENTRY], where / THE_ENTRIES_JSON, where / THE_ENTRIES_CSV)


def _scavenging_a_configuration_that_is_not_json(monkeypatch: pytest.MonkeyPatch, where: Path, document: str) -> dict:
    """The file of the configuration holds a text that is not JSON: the ETL goes on with no source, as before."""
    (where / "scavenging.json").write_text(document, encoding="utf-8")
    monkeypatch.setattr(scavenging, "CONFIG_FILE", where / "scavenging.json")
    return scavenging.load_config()


SCAVENGING_QUOTED = [
    Quoted(id="scavenging-a-json-file-that-cannot-be-written", stage=_scavenging_a_json_file_that_cannot_be_written, level="ERROR", line="Error writing JSON to ", said=lambda text, where: [f"Error writing JSON to {where / THE_ENTRIES_JSON}: {text}"]),
    Quoted(id="scavenging-a-csv-file-that-cannot-be-written", stage=_scavenging_a_csv_file_that_cannot_be_written, level="ERROR", line="Error writing CSV to ", said=lambda text, where: [f"Error writing CSV to {where / THE_ENTRIES_CSV}: {text}"]),
]

SCAVENGING_DECODER = [
    pytest.param(Quoted(id="scavenging-a-configuration-that-is-not-json", stage=_scavenging_a_configuration_that_is_not_json, level="ERROR", line="Invalid JSON in ", said=lambda text, where: [f"Invalid JSON in {where / 'scavenging.json'}: {text}"]), "{ not json: made for this file", id="scavenging-a-configuration-that-is-not-json"),
]

# Pluralsight: seven lines. One is at DEBUG, in the reading of a page over the hits the search layer answers (a line at DEBUG may name an
# address elsewhere, so the addresses of a row are looked for at WARNING and above, as everywhere in this file). One says the course of a
# hit whose fields cannot be read, one the ask of a page that failed, one the transform, one the file of the run before (by class, the
# error of the decoder among them: it has a row of the decoder too), and two end the save, the last with the error raised again.

A_RAW_COURSE = {"title": "A course made for this file", "url": ADDRESS, "provider": "Pluralsight"}  # at a made-up address, the key included


def a_pluralsight_etl_under(monkeypatch: pytest.MonkeyPatch, where: Path) -> pluralsight.PluralsightETL:
    """The ETL of Pluralsight with its folders under ``where``, one page at most, its layer doubled and no pause between two pages."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _Settings(where))
    monkeypatch.setattr(pluralsight.random, "uniform", lambda low, high: 0)
    monkeypatch.setattr(pluralsight.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(pluralsight.requests, "post", SearchLayer().ask)
    return pluralsight.PluralsightETL(max_pages=1)


def a_course() -> pluralsight.PluralsightCourseModel:
    """One course as the transform hands it to the load."""
    return pluralsight.PluralsightCourseModel(title=A_RAW_COURSE["title"], url=ADDRESS)


class _AHitWhoseFieldsCannotBeRead(dict):
    """A hit the search layer answered, of the kind the reader reads by its fields: each of them raises when it is read."""

    def __init__(self, mistake: BaseException) -> None:
        super().__init__(type="a hit made for this file")
        self.mistake = mistake

    def get(self, key: str, default: Any = None) -> Any:
        raise self.mistake


def _pluralsight_a_hit_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """The course of the second hit of a page raises out of its reading: the hit costs itself alone, said at DEBUG, and the other hits of the page are read."""
    etl = a_pluralsight_etl_under(monkeypatch, where)
    layer = SearchLayer()
    layer.page_hits = [{"title": "Alpha", "path": "/courses/alpha"}, {"title": "Beta", "path": "/courses/beta"}, {"title": "Gamma", "path": "/courses/gamma"}]
    monkeypatch.setattr(pluralsight.requests, "post", layer.ask)
    real = etl._course_from_hit
    reads = {"n": 0}

    def reading(hit: dict) -> dict | None:
        reads["n"] += 1
        if reads["n"] == 2:
            raise mistake
        return real(hit)

    monkeypatch.setattr(etl, "_course_from_hit", reading)
    return etl.extract()


def _pluralsight_a_hit_whose_course_cannot_be_built(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """A hit the layer answered has fields that raise when they are read: it gives no course, as before."""
    return a_pluralsight_etl_under(monkeypatch, where)._course_from_hit(_AHitWhoseFieldsCannotBeRead(mistake))


def _pluralsight_a_page_that_cannot_be_asked(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """The ask of the page fails: the page costs that page alone, said at ERROR by the class, and the run goes on, as before."""
    etl = a_pluralsight_etl_under(monkeypatch, where)
    monkeypatch.setattr(etl, "_ask_for_hits", fails_with(mistake))
    return etl.extract()


def _pluralsight_a_course_that_cannot_be_transformed(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """The model of one course cannot be built: the course is skipped and counted as failed, as before."""
    etl = a_pluralsight_etl_under(monkeypatch, where)
    monkeypatch.setattr(pluralsight, "PluralsightCourseModel", fails_with(mistake))
    transformed = etl.transform([A_RAW_COURSE])
    assert transformed == [] and etl.metrics.records_failed == 1
    return transformed


def _pluralsight_a_file_of_the_run_before_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The file of the run before cannot be read as a whole: the reading ends with ``ETLError`` before anything is written (T-496). Until 2026-12-09 the run saved its own courses alone, with a line of warning. The file is read through the helper of Gumroad, so its decoder is the one doubled."""
    etl = a_pluralsight_etl_under(monkeypatch, where)
    (etl.output_dir / "pluralsight_courses.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(previous_file, "json", _Json(loads=fails_with(mistake)))
    with pytest.raises(ETLError) as caught:
        etl.load([a_course()])
    assert caught.value.__cause__ is mistake  # the error of the decoder is under the one the reading ends with


def _pluralsight_a_file_of_the_run_before_that_is_not_json(monkeypatch: pytest.MonkeyPatch, where: Path, document: str) -> None:
    """The file of the run before holds a text that is not JSON: the reading ends with ``ETLError`` before anything is written (T-496). Until 2026-12-09 the run saved its own courses alone, with a line of warning."""
    etl = a_pluralsight_etl_under(monkeypatch, where)
    (etl.output_dir / "pluralsight_courses.json").write_text(document, encoding="utf-8")
    with pytest.raises(ETLError):
        etl.load([a_course()])
    assert (etl.output_dir / "pluralsight_courses.json").read_text(encoding="utf-8") == document  # the file stays as it was


def _pluralsight_a_csv_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The courses were saved as JSON, and their CSV cannot be: the run ends well, as before."""
    monkeypatch.setattr("pandas.DataFrame.to_csv", fails_with(mistake))
    a_pluralsight_etl_under(monkeypatch, where).load([a_course()])


def _pluralsight_a_json_file_that_cannot_be_written(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> None:
    """The courses cannot be saved as JSON: the error comes out, as before, and the run fails."""
    monkeypatch.setattr(pluralsight, "write_json_whole", fails_with(mistake))
    with pytest.raises(type(mistake)):
        a_pluralsight_etl_under(monkeypatch, where).load([a_course()])


PLURALSIGHT_QUOTED = [
    Quoted(id="pluralsight-a-hit-that-cannot-be-read", stage=_pluralsight_a_hit_that_cannot_be_read, level="DEBUG", line="Error reading hit ", kind=RuntimeError, said=lambda text, where: [f"Error reading hit 2 of page 1: {text}"]),  # the hit that cannot be read is the second of the page
    Quoted(id="pluralsight-a-hit-whose-course-cannot-be-built", stage=_pluralsight_a_hit_whose_course_cannot_be_built, level="WARNING", line="Error extracting course from hit"),
    Quoted(id="pluralsight-a-page-that-cannot-be-asked", stage=_pluralsight_a_page_that_cannot_be_asked, level="ERROR", line="Error extracting page ", said=lambda text, where: [f"Error extracting page 1: {text}"]),  # one page: the ask of the page, said by its number
    Quoted(id="pluralsight-a-course-that-cannot-be-transformed", stage=_pluralsight_a_course_that_cannot_be_transformed, level="WARNING", line="Error transforming course data"),
    Quoted(id="pluralsight-a-file-of-the-run-before-that-cannot-be-read", stage=_pluralsight_a_file_of_the_run_before_that_cannot_be_read, level="ERROR", line=UNREAD_FILE, said=lambda text, where: [f"{UNREAD_FILE} ({text}): the run ends here and leaves the file as it is"]),  # as the line of Gumroad (T-493): the reading is the helper's
    Quoted(id="pluralsight-a-csv-file-that-cannot-be-written", stage=_pluralsight_a_csv_file_that_cannot_be_written, level="WARNING", line="Could not save to CSV"),
    Quoted(id="pluralsight-a-json-file-that-cannot-be-written", stage=_pluralsight_a_json_file_that_cannot_be_written, level="ERROR", line="Error saving courses"),
]

PLURALSIGHT_DECODER = [
    pytest.param(Quoted(id="pluralsight-a-file-of-the-run-before-that-is-not-json", stage=_pluralsight_a_file_of_the_run_before_that_is_not_json, level="ERROR", line=UNREAD_FILE, said=lambda text, where: [f"{UNREAD_FILE} ({text}): the run ends here and leaves the file as it is"]), "[not json: the file of a run before, made for this file", id="pluralsight-a-file-of-the-run-before-that-is-not-json"),
]

# Humble books: one line, in the transform. Its comment kept the message on the ground that the error is a local one, of the
# parser; the handler catches everything, and is given an error of any class here.


def _books_a_bundle_page_that_cannot_be_parsed(monkeypatch: pytest.MonkeyPatch, where: Path, mistake: BaseException) -> list:
    """The page of one bundle cannot be parsed: it gives no book, and the bundle costs that bundle alone, as before."""
    first, _ = _two_bundles("")
    monkeypatch.setattr(books_etl, "parse_bundle_page", fails_with(mistake))
    return _etl(monkeypatch, where).transform([books_etl.HumbleBundlePage(bundle=first, html="<html></html>")])


BOOKS_QUOTED = [
    Quoted(id="humble-books-a-bundle-page-that-cannot-be-parsed", stage=_books_a_bundle_page_that_cannot_be_parsed, level="ERROR", line="Failed to read bundle Tech Bundle A"),
]

QUOTED = [*GUMROAD_QUOTED, *AUDIBLE_QUOTED, *DEEPLEARNINGAI_QUOTED, *SCAVENGING_QUOTED, *PLURALSIGHT_QUOTED, *BOOKS_QUOTED]
DECODER_ROWS = [*GUMROAD_DECODER, *DEEPLEARNINGAI_DECODER, *SCAVENGING_DECODER, *PLURALSIGHT_DECODER]


@pytest.mark.parametrize(("quoted", "failing", "text"), the_cases(QUOTED))
def test_a_line_that_quoted_the_error_says_what_error_text_keeps_of_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, quoted: Quoted, failing: Callable[[], BaseException], text: str) -> None:
    """The line printed the exception as it was, and the message of an error of the browser, or of one raised over a request error, repeats the address that was asked for, the key included. It says what ``error_text`` keeps of the error now: the class, and the message of a local error alone. The level and the rest of the wording stay, the handler still catches, and no line at WARNING or above holds the address or the key."""
    with caplog.at_level(logging.DEBUG):
        quoted.stage(monkeypatch, tmp_path, failing())

    assert [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith(quoted.line)] == [(quoted.level, message) for message in quoted.lines(text, tmp_path)]
    says_nothing_of_it(*what_loud_lines_say(caplog))


@pytest.mark.parametrize(("quoted", "document"), DECODER_ROWS)
def test_a_line_of_the_decoder_says_the_class_of_its_error_and_its_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, quoted: Quoted, document: str) -> None:
    """A handler that catches the error of the decoder alone printed its message without its class. The line says the class, then the message: a local one, which names no address."""
    with caplog.at_level(logging.DEBUG):
        quoted.stage(monkeypatch, tmp_path, document)

    assert [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith(quoted.line)] == [(quoted.level, message) for message in quoted.lines(f"JSONDecodeError: {what_the_decoder_says(document)}", tmp_path)]
    says_nothing_of_it(*what_loud_lines_say(caplog))
