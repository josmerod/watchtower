"""What the GitHub helpers say of an error and of a repository (T-479): the class of a request error with its status, the message
of a local error, and a repository named by its key, never by an address that may carry one.

``get_github_repo_info`` asks the GitHub API and wrote each error as it was: a request error repeats the address of the request,
key included. It also wrote the address a caller gives when that is no repository, and the batch wrote the address of a
repository whose worker raised. All say now what ``error_text`` keeps, and a repository is named by its key (``owner/repo``), as
the lines beside them do; an address that is no repository is said by its host and its path, without what follows the question
mark. The line of the limiter, at DEBUG, quotes the error of the module alone and stays.

``requests.get`` is a double: no request leaves. The address and the key below are made up.
"""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.utils import github_utils
from src.utils.github_utils import _GitHubRateLimiter, get_github_repo_info, get_github_repo_info_batch

LOGGER = github_utils.logger.name  # read off the module, never typed (T-491)
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/x?key={KEY}"  # an address that is no GitHub repository, with a key in its query
ASKED = f"https://{HOST}/repos/owner/repo?key={KEY}"  # the address of a request, as a client writes it in the message of an error
REPO = "https://github.com/owner/repo"
NAMED = "owner/repo"


class Page:
    """A page the API serves: what ``json()`` gives, or the error it raises."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        """A page that was served raises nothing."""

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def refused(url: str, status: int, reason: str = "Forbidden") -> requests.Response:
    """A refusal of the API: the real response, which names ``url`` when it is asked to raise and carries its status on the error."""
    response = requests.Response()
    response.status_code = status
    response.reason = reason
    response.url = url
    return response


def lost(kind: type[requests.RequestException], path: str = "/repos/owner/repo") -> requests.RequestException:
    """A network error whose message repeats the address of the request, the way a client writes it (made up)."""
    return kind(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {path}?key={KEY} (Caused by NameResolutionError)")


def loud(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """What the logger of the module said at WARNING or above: level and message."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


def debug(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the logger of the module said at DEBUG."""
    return [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.DEBUG]


def nothing_of_the_key(caplog: pytest.LogCaptureFixture) -> None:
    """No line at WARNING or above holds the made-up host or the key."""
    for _, text in loud(caplog):
        assert HOST not in text and KEY not in text, text


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> SimpleNamespace:
    """The API as a double: ``requests.get`` answers every request with ``answer``, raising it when it is an error, and keeps every
    address it is asked in ``asked``."""

    def get(url: str, headers: dict[str, str] | None = None, timeout: float | None = None) -> Any:
        holder.asked.append(url)
        if isinstance(holder.answer, Exception):
            raise holder.answer
        return holder.answer

    holder = SimpleNamespace(answer=None, asked=[])
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    monkeypatch.setattr(github_utils.requests, "get", get)
    return holder


@pytest.mark.parametrize("status", [403, 500])
def test_an_http_error_is_said_by_its_class_and_its_status(api: SimpleNamespace, caplog: pytest.LogCaptureFixture, status: int) -> None:
    """The API refuses the request and the error repeats the address of the request, key included: the line says the class with its
    status and the repository by its key, and the lookup gives None."""
    api.answer = refused(ASKED, status)

    assert get_github_repo_info(REPO) is None

    nothing_of_the_key(caplog)
    assert loud(caplog) == [(logging.ERROR, f"HTTP error fetching GitHub repo {NAMED}: HTTPError {status}")]


def test_a_connection_error_is_said_by_its_class(api: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """The connection fails and its error repeats the address: the line says the class alone."""
    api.answer = lost(requests.ConnectionError)

    assert get_github_repo_info(REPO) is None

    nothing_of_the_key(caplog)
    assert loud(caplog) == [(logging.ERROR, f"Request error fetching GitHub repo {NAMED}: ConnectionError")]


def test_an_unexpected_error_whose_message_quotes_an_address_is_said_by_its_class(api: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """The page is served and the decoding of it raises an error whose message quotes an address: the class alone."""
    api.answer = Page(ValueError(f"no JSON in the page of {KEYED}"))

    assert get_github_repo_info(REPO) is None

    nothing_of_the_key(caplog)
    assert loud(caplog) == [(logging.ERROR, f"Unexpected error fetching GitHub repo {NAMED}: ValueError")]


def test_an_unexpected_local_error_keeps_its_message(api: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """The API answers a list where a record was expected: the line keeps the message of the local error, with its class."""
    api.answer = Page([])

    assert get_github_repo_info(REPO) is None

    assert loud(caplog) == [(logging.ERROR, f"Unexpected error fetching GitHub repo {NAMED}: AttributeError: 'list' object has no attribute 'get'")]


@pytest.mark.parametrize(
    "address, said",
    [
        (KEYED, f"https://{HOST}/x"),
        (f"https://made-up:{KEY}@{HOST}/x", f"https://{HOST}/x"),  # the user before the host goes too
        (f"https://github.com/only?key={KEY}", "https://github.com/only"),  # GitHub, but no repository in the path
    ],
)
def test_an_address_that_is_no_repository_is_said_by_its_host_and_its_path(api: SimpleNamespace, caplog: pytest.LogCaptureFixture, address: str, said: str) -> None:
    """The caller gives an address that is no GitHub repository: no request is made, and the line says the address by its host and
    its path, never what follows the question mark nor the user before the host."""
    assert get_github_repo_info(address) is None

    assert api.asked == []
    assert loud(caplog) == [(logging.WARNING, f"Invalid GitHub URL format: {said}")]
    assert all(KEY not in text for _, text in loud(caplog))


def test_a_worker_that_raises_is_said_by_its_repository_and_the_class_of_its_error(api: SimpleNamespace, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The batch: a worker raises before the lookup catches anything, with a message that repeats the address: the line names the
    repository by its key and the error by its class, and the batch maps the address to None as before."""

    def refuses(url: str, *args: Any, **keywords: Any) -> None:
        raise lost(requests.ConnectionError, "/x")

    monkeypatch.setattr(github_utils, "get_github_repo_info", refuses)

    assert get_github_repo_info_batch([REPO]) == {REPO: None}

    nothing_of_the_key(caplog)
    assert loud(caplog) == [(logging.ERROR, f"Worker error fetching {NAMED}: ConnectionError")]


def test_an_address_that_does_not_parse_is_said_so_with_the_class_of_the_error(api: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """The batch: the address does not parse, which is what the worker raises; nothing of it is written, and the batch maps it to None."""
    address = f"https://[::1?key={KEY}"  # made up: a bracket the address never closes

    assert get_github_repo_info_batch([address]) == {address: None}

    nothing_of_the_key(caplog)
    assert loud(caplog) == [(logging.ERROR, "Worker error fetching an address that does not parse: ValueError: Invalid IPv6 URL")]


def test_the_line_of_the_limiter_stays_at_debug_with_the_message_of_its_error(api: SimpleNamespace, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line that stays: the handler catches the error of the limiter of the module alone, built from two numbers. Green before the
    change and still: it pins what stays."""
    monkeypatch.setattr(github_utils.time, "time", lambda: 1_000_000.0)
    limiter = _GitHubRateLimiter(safety_threshold=10, max_pause=120)
    limiter._remaining = 3
    limiter._reset_epoch = 1_000_000.0 + 1799

    assert get_github_repo_info(REPO, rate_limiter=limiter) is None

    assert api.asked == []
    assert debug(caplog) == [f"Skipped GitHub repo {NAMED}: GitHub rate limit exhausted (3 remaining); it resets in 1800s"]
    # The limiter announces the window once, as before: numbers alone, no address.
    assert loud(caplog) == [(logging.WARNING, "GitHub rate limit nearly exhausted (3 remaining) and it resets in 1800s: the lookups that still need it are skipped this run")]
