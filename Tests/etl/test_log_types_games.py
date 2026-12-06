"""What the modules of ``src/etl/games`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the request is
doubled: ``requests.get``, the browser or the loop runner raises an error whose message holds a made-up address with a
made-up key. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line
names the class of the error; and the run ends as it ended before (the same exception, the same exit code). The line of a
wrapper that exits without raising the error again carries the frames of the error, where its traceback used to be printed.

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
and every file a module writes goes to tmp_path, never data/.
"""

import asyncio
import logging
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, TypeVar
from urllib.parse import urlsplit

import pytest
import requests
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as s
from src.etl.games import games_get_eshop_jp as eshop
from src.etl.games import games_get_humblebundles as humble
from src.etl.games import games_tracker_common as common
from src.exceptions.base import error_text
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


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the most recent call first."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


# --- Humble Bundle: the browser ---#

HUMBLE = "HumbleBundleETL"  # the name the module gives its logger


def navigation_that_times_out() -> PlaywrightError:
    """What the browser raises when a page does not load, as Playwright writes it: its call log names the address, the key included."""
    return raised(PlaywrightError(f'Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "{ADDRESS}", waiting until "load"'))


class _PageThatCannotOpen:
    """A page of the browser whose every navigation fails with one error."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def goto(self, url: str, timeout: int | None = None) -> None:
        raise self.error


class _BrowserThatCannotStart:
    """``async_playwright()`` when the browser cannot be launched: every launch fails with one error."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.chromium = self

    async def __aenter__(self) -> "_BrowserThatCannotStart":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: Any) -> None:
        raise self.error


@pytest.fixture()
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for the modules of the package: no file and no folder lands under data/ of the checkout."""
    monkeypatch.setattr(humble, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(humble, "ensure_directories", lambda directories: None)
    return tmp_path


def test_a_listing_that_cannot_be_opened_is_logged_by_its_type_and_never_by_its_address(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a listing that could not be scraped named the listing by its address and quoted the error of the browser."""
    error = navigation_that_times_out()

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        run_coroutine(humble.HumbleBundleScraper()._process_single_bundle_url(_PageThatCannotOpen(error), ADDRESS, "games", []))

    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error scraping games bundles: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_run_whose_browser_cannot_start_keeps_the_frames_of_the_error_and_fails(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of the main try-block printed a traceback, with the message of the error in it. It carries the frames now; nothing was read, so the run fails as before."""
    error = navigation_that_times_out()
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _BrowserThatCannotStart(error))

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(RuntimeError, match="read nothing"):
            run_coroutine(humble.get_humblebundle_data_async())

    said = s.loud(caplog, HUMBLE)
    assert [line.message.split("\n", 1)[0] for line in said] == ["Error in scrape_bundles main try-block: Error", "All scraping methods failed"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    assert frames.startswith("Error in scrape_bundles main try-block: Error\nTraceback (most recent call last):\n")
    assert functions_in(frames) == ["scrape_bundles", "_setup_playwright", "launch", "raised"]  # where the error was raised, and through what it came
    assert frames.rstrip("\n").endswith("playwright._impl._errors.Error: Error")  # the class, then what error_text says
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


def test_the_sync_entry_logs_the_type_and_raises_the_same_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``get_humblebundle_data`` re-raises: the run fails as before, and its line says the class of the error."""
    error = navigation_that_times_out()

    async def failing() -> list[dict[str, Any]]:
        raise error

    monkeypatch.setattr(humble, "get_humblebundle_data_async", failing)
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(PlaywrightError) as failed:
            humble.get_humblebundle_data()

    assert failed.value is error
    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error in get_humblebundle_data: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_failed_run_of_the_async_entry_is_logged_by_its_type_and_exits_one(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``main_async`` ends with ``sys.exit(1)``: as before, and its line says the class of the error."""
    error = navigation_that_times_out()

    async def failing() -> list[dict[str, Any]]:
        raise error

    monkeypatch.setattr(humble, "get_humblebundle_data_async", failing)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(SystemExit) as stopped:
            run_coroutine(humble.main_async())

    assert stopped.value.code == 1
    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error during Humble Bundle ETL process: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_the_wrapper_of_the_script_keeps_the_frames_and_exits_one(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``main`` ends with ``sys.exit(1)`` without raising the error again, and its line printed the message: when the message goes, the frames must stay."""
    error = navigation_that_times_out()

    def refusing(coroutine: Any) -> None:
        """What escapes the loop reaches the handler of ``main``: the loop runner stands in for it here and raises the error."""
        coroutine.close()  # nothing runs: no coroutine is left awaiting
        raise error

    monkeypatch.setattr(asyncio, "run", refusing)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(SystemExit) as stopped:
            humble.main()

    assert stopped.value.code == 1
    said = s.loud(caplog, HUMBLE)
    assert [line.message.split("\n", 1)[0] for line in said] == ["Unhandled exception: Error"]
    assert said[0].traceback is False
    frames = said[0].message
    assert frames.startswith("Unhandled exception: Error\nTraceback (most recent call last):\n")
    assert functions_in(frames) == ["main", "refusing", "raised"]  # through main, from the loop runner, where the error was raised
    assert frames.rstrip("\n").endswith("playwright._impl._errors.Error: Error")
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


# --- The trackers of games_tracker_common: a source that cannot be read ends the run ---#

TRACKERS = common.logger.name  # the trackers of the package log under the name of their shared helpers


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(ADDRESS).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def site_that(monkeypatch: pytest.MonkeyPatch, client: ModuleType, answer: BaseException | int) -> list[str]:
    """Make ``client.get`` (the module ``requests`` a tracker asks through) raise ``answer``, or answer with it as the status; returns what was asked."""
    asked: list[str] = []

    def asking(url: str, **options: object) -> requests.Response:
        asked.append(url)
        if isinstance(answer, BaseException):
            raise answer
        response = requests.Response()
        response.status_code = answer
        return response

    monkeypatch.setattr(client, "get", asking)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)  # the pause before a request is not waited for here
    return asked


def fails_with(mistake: BaseException) -> Callable[..., list[dict[str, Any]]]:
    """A ``collect`` for a tracker that raises ``mistake``: what reaches the last handler of a run when a stage fails in another way than a source."""

    def collect(previous: object, now_iso: str, *rest: object, **options: object) -> list[dict[str, Any]]:
        raise mistake

    return collect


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


@pytest.fixture()
def tracker_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for the shared helpers of the trackers: the previous file is looked for there, and nothing lands under data/ of the checkout."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(common, "ensure_directories", lambda directories: None)
    return tmp_path


def wrapped(etl: ModuleType, words: str, text: str, caplog: pytest.LogCaptureFixture) -> tuple[int, str]:
    """Run ``etl`` whose stage raises, and give the exit code and the one line the run ends with: ``words``, then ``text``, then the frames of the error."""
    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            etl.main()

    assert stopped.value.code == 1
    said = s.loud(caplog, TRACKERS)
    assert [line.message.split("\n", 1)[0] for line in said] == [f"{words}: {text}"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    assert frames.startswith(f"{words}: {text}\nTraceback (most recent call last):\n")
    assert functions_in(frames)[-3:-1] == ["main", "collect"]  # the error that ends the run came through the entry point, from the stage that raised
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))
    return stopped.value.code, frames


# --- eShop JP sales ---#

ESHOP = "eShop JP sales ETL failed"


def test_a_source_that_does_not_answer_raises_its_error_without_the_request_error_beneath_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The error of the request used to be chained under the error of the source. Chained, it made ``error_text`` give the class alone, and a traceback printed its message, which names the address."""
    site_that(monkeypatch, common.requests, no_answer())

    with pytest.raises(common.SourceError, match=r"no answer \(ConnectionError\)") as failed:
        common.fetch_page(ADDRESS)

    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert error_text(failed.value) == "SourceError: no answer (ConnectionError)"  # the address cut, the class of the request error kept


@pytest.mark.parametrize(("answer", "said"), [(no_answer, "SourceError: no answer (ConnectionError)"), (lambda: 403, "SourceRefused: HTTP 403")], ids=["no-answer", "refused"])
def test_eshop_a_store_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The last line of the run named the store by its address, the key included. The run exits 1, as before, and the line says the class of the source error and what it says once its address is cut."""
    monkeypatch.setattr(eshop, "LISTING_URL", ADDRESS)
    asked = site_that(monkeypatch, common.requests, answer())

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            eshop.main()

    assert stopped.value.code == 1
    assert asked == [f"{ADDRESS}?{eshop.LISTING_PARAMS}&page=1"]  # it stops at the first page: no retry, no price call, no rate either
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{ESHOP}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])
def test_eshop_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(eshop, "collect", fails_with(failing()))

    _, frames = wrapped(eshop, ESHOP, text, caplog)

    if text == "KeyError":
        assert functions_in(frames) == ["over_a_request_error", "raised", "main", "collect", "over_a_request_error"]  # the error of the request first, then the error raised over it
        assert frames.count("\nTraceback (most recent call last):\n") == 2 and "requests.exceptions.ConnectionError: ConnectionError" in frames  # the class of the request error, never its message
    else:
        assert functions_in(frames) == ["main", "collect", "raised"]
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says
