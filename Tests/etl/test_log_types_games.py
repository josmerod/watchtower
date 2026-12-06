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
from typing import Any, TypeVar

import pytest
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as s
from src.etl.games import games_get_humblebundles as humble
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
