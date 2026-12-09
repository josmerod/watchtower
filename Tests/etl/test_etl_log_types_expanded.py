"""What five ETLs of the expanded sources say of an error (T-410, points 3 and 5).

``github_analytics_etl``, ``hashnode_etl``, ``openalex_etl`` and ``package_registry_etl`` catch the error of every
platform, tag, concept or registry and go on: the run ends with what the other sources gave, and a line said of the
error what ``str`` says. The message of a request error repeats the whole address that was asked for, a key in its
query included. ``kaggle_etl`` lets a failed request fail its run. The five close ``main()`` with ``exc_info=True``,
and a traceback prints the message of every error of the chain.

Each line says now what ``error_text`` says: the class of the error with its HTTP status, and its message when the
error is a local one. The line that closes a failed run carries the frames of the error (``error_frames``) instead
of a traceback, and the run fails as before.

In the three ETLs that still go on, only a local error reaches the line of ``main()`` today: the request error of that
test is raised by a run of their own, to pin what the line says should one ever get there. ``openalex_etl`` went on
too until T-501 (2026-12-09): a concept that fails ends its reading now, the base class fails the run before anything
is written, and what is said of it is read in ``Tests/etl/test_openalex_etl.py`` with the fakes of that file. The line
of ``kaggle_etl`` is read in ``Tests/etl/test_kaggle_etl.py``, at the end of its real flow.

Every address here is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request
leaves this file: the session of an ETL is replaced, or its class is, and the folders of an ETL go to the isolated
root that ``Tests/etl/conftest.py`` gives every test.
"""

import importlib
import json
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.etl.expanded.github_analytics_etl import GithubAnalyticsETL
from src.etl.expanded.hashnode_etl import HashnodeETL
from src.etl.expanded.package_registry_etl import PackageRegistryETL
from Tests.etl import etl_log_types_support as s

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"
KEYED = f"https://{HOST}/asked?key={KEY}"  # the message of a request error repeats the whole address, this one included


def _a_503() -> requests.exceptions.HTTPError:
    return s.http_error(KEYED, status=503)


def _no_answer() -> requests.exceptions.ConnectionError:
    return s.http_error(KEYED, kind=requests.exceptions.ConnectionError)


def _a_page_that_is_not_json() -> requests.exceptions.JSONDecodeError:
    """What ``requests`` raises when an answer of 200 holds no JSON."""
    return requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)


def _a_local_error() -> TypeError:
    return TypeError("changed input")


# How a request ends, the error it ends in, what ``error_text`` says of it, and whether the session raises it or
# answers a page that raises it when it is read.
ENDS = [
    ("a 503", _a_503, "HTTPError 503", True),
    ("no answer", _no_answer, "ConnectionError", True),
    ("a page that is not JSON", _a_page_that_is_not_json, "JSONDecodeError", False),
    ("a page that cannot be read", _a_local_error, "TypeError: changed input", False),
]
HOW = [entry[0] for entry in ENDS]


class _PageThatCannotBeRead:
    """An answer of 200 whose body raises the error of the case when it is read."""

    status_code = 200

    def __init__(self, make_error: Callable[[], BaseException]) -> None:
        self._make_error = make_error

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        raise self._make_error()


class _Session:
    """The session of an ETL: every request, ``get`` or ``post``, ends in the error of the case. ``asked`` keeps what was asked for."""

    def __init__(self, make_error: Callable[[], BaseException], raised: bool) -> None:
        self._make_error, self._raised = make_error, raised
        self.asked: list[str] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.asked.append(url)
        if self._raised:
            raise self._make_error()
        return _PageThatCannotBeRead(self._make_error)

    post = get


def _asking_through(etl: Any, make_error: Callable[[], BaseException], raised: bool) -> Any:
    """``etl`` asks through a session that ends every request the way its case says, and through no other."""
    etl._http_session = _Session(make_error, raised)
    etl.proxy_manager = SimpleNamespace(proxies=[])
    return etl


def _says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the host nor the key: nothing of the address that was asked for."""
    for text in texts:
        assert HOST not in text and KEY not in text, text


def _records(etl: Any) -> list[tuple[Any, Any, Any]]:
    """What the ETL wrote of its errors: the message, the type and the context of each record."""
    return [(entry["message"], entry["type"], entry["context"]) for entry in etl.metrics.errors_detail]


@pytest.mark.parametrize("make_error, said, raised", [entry[1:] for entry in ENDS], ids=HOW)
def test_github_analytics_says_of_a_platform_that_could_not_be_read_the_class_of_its_error_never_the_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, make_error: Callable[[], BaseException], said: str, raised: bool
) -> None:
    """The line of ``extract``: the platform is lost and the run goes on, as before."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)  # no token is read, so none can be printed
    etl = _asking_through(GithubAnalyticsETL(platforms=["github_search"], languages=["python"]), make_error, raised)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.extract() == []

    assert len(etl._http_session.asked) == 1
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"Failed to fetch from 'github_search': {said}", False)]
    assert _records(etl) == [("Platform failed: github_search", type(make_error()).__name__, {"platform": "github_search"})]
    _says_nothing_of_it(caplog.text, json.dumps(etl.metrics.errors_detail, default=str))


@pytest.mark.parametrize("make_error, said, raised", [entry[1:] for entry in ENDS], ids=HOW)
def test_hashnode_says_of_a_page_whose_request_failed_the_class_of_its_error_never_the_address(caplog: pytest.LogCaptureFixture, make_error: Callable[[], BaseException], said: str, raised: bool) -> None:
    """The line of ``_fetch_posts_by_tag``: it ends the tag, the run goes on as before, and no record is written."""
    etl = _asking_through(HashnodeETL(tags=["python"]), make_error, raised)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.extract() == []

    assert len(etl._http_session.asked) == 1
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"GraphQL request failed for tag 'python': {said}", False)]
    assert etl.metrics.errors_detail == []
    _says_nothing_of_it(caplog.text)


def test_hashnode_says_of_a_tag_that_ended_in_a_local_error_its_class_and_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract``. A failed request never reaches it: the handler of the page ends the tag first. A limit that is not a number does."""
    etl = HashnodeETL(tags=["python"], max_posts_per_tag=None)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.extract() == []

    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", "Failed to fetch tag 'python': TypeError: '<' not supported between instances of 'int' and 'NoneType'", False)]
    assert _records(etl) == [("Tag failed: python", "TypeError", {"tag": "python"})]


@pytest.mark.parametrize("make_error, said, raised", [entry[1:] for entry in ENDS], ids=HOW)
def test_package_registry_says_of_a_registry_that_could_not_be_read_the_class_of_its_error_never_the_address(
    caplog: pytest.LogCaptureFixture, make_error: Callable[[], BaseException], said: str, raised: bool
) -> None:
    """The line of ``extract``: the registry is lost and the run goes on, as before."""
    etl = _asking_through(PackageRegistryETL(registries=["npm"], keywords=["react"]), make_error, raised)

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        assert etl.extract() == []

    assert len(etl._http_session.asked) == 1
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"Failed to fetch from 'npm': {said}", False)]
    assert _records(etl) == [("Registry failed: npm", type(make_error()).__name__, {"registry": "npm"})]
    _says_nothing_of_it(caplog.text, json.dumps(etl.metrics.errors_detail, default=str))


# Each ETL of the five: the name of its class in its module, and the name ``main`` gives its logger. ``None``: ``main``
# names it with the path of its module (T-472), and the test reads that name off the module, as no test types it.
RUNS = {
    "github_analytics_etl": ("GithubAnalyticsETL", None),
    "hashnode_etl": ("HashnodeETL", None),
    "kaggle_etl": ("KaggleETL", "src.etl.expanded.kaggle_etl"),
    "openalex_etl": ("OpenAlexETL", None),
    "package_registry_etl": ("PackageRegistryETL", None),  # its path since T-469: main names it with the path of its module, as openalex_etl
}
CLOSES = [
    ("a 503", _a_503, "ETL failed: HTTPError 503", "requests.exceptions.HTTPError: HTTPError 503"),
    ("a local error", _a_local_error, "ETL failed: TypeError: changed input", "builtins.TypeError: TypeError: changed input"),
]


@pytest.mark.parametrize("make_error, first, last", [entry[1:] for entry in CLOSES], ids=[entry[0] for entry in CLOSES])
@pytest.mark.parametrize("name", list(RUNS))
def test_the_line_that_closes_a_failed_run_says_the_class_of_the_error_and_its_frames(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str, make_error: Callable[[], BaseException], first: str, last: str
) -> None:
    """The line of ``main``: the class of the error, then the frames of where it happened, on a record without a traceback; and the error is raised again."""
    module = importlib.import_module(f"src.etl.expanded.{name}")
    etl_class, logger_name = RUNS[name]
    logger_name = logger_name or module.__name__  # ``None``: ``main`` names its logger with the path of the module, which no test types

    class RunThatRaises:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._make_error = make_error

        def run(self) -> None:
            raise self._make_error()

    monkeypatch.setattr(module, etl_class, RunThatRaises)
    with caplog.at_level(logging.WARNING), pytest.raises(type(make_error())):
        module.main()

    loud = s.loud(caplog, logger_name)
    assert len(loud) == 1 and not loud[0].traceback, loud
    lines = loud[0].message.splitlines()
    assert lines[0] == first and lines[1] == "Traceback (most recent call last):", loud[0].message
    frames = [entry for entry in lines if entry.startswith('  File "')]
    assert frames and any(entry.rstrip().endswith("in run") for entry in frames), loud[0].message
    assert lines[-1] == last and loud[0].message.endswith("\n")
    _says_nothing_of_it(caplog.text, *(str(record.__dict__) for record in caplog.records))
