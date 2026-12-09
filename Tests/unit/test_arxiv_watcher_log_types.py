"""What the arXiv watcher says of an error (T-479): the class of a request error, its status when it carries one, and the
message of a local error; and what the ETL that runs the watcher says next.

``_get`` asks the arXiv API and wrote each network error as it was (a request error repeats the address of the page, key
included). When the fetch of a whole check fails, ``check()`` keeps its state and writes the error into ``last_check_skipped``,
which its own ERROR line quotes and ``ArxivETL.extract`` quotes again in its own. The watcher builds that text with
``error_text`` now: the line of the ETL changes nowhere, it reads the text the watcher builds. The three lines of the check of
the papers, of the papers and of the record of one paper quote local errors of files and of a state, in handlers that hold no
request: they stay, and a test pins each.

Every watcher is built under ``tmp_path`` and its session is a double that answers as a test says: no request, nothing under the
checkout's ``data/``. The address and the key below are made up.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.etl.arxiv.arxiv_etl import ArxivETL
from src.utils.logging import get_logger
from src.watchers import arxiv_watcher, base_watcher
from src.watchers.arxiv_watcher import ArxivWatcher

HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/api/query?search_query=cat:cs.AI&key={KEY}"  # the page of the watcher, as a client writes it in the message of an error
NAME = "made_up"
LOGGER = f"{ArxivWatcher.__module__}.{NAME}"  # read off the class, as the base reads it: the path of its module and the name (T-497)
ETL_LOGGER = "ETL.arxiv"  # the name the ETL gives its own logger
ATTEMPTS = ArxivWatcher.REQUEST_ATTEMPTS


class Page:
    """A page the API serves: a feed and a status that raises nothing."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, feed: str) -> None:
        self.text = feed

    def raise_for_status(self) -> None:
        """A page that was served raises nothing."""


def refused(status: int) -> requests.Response:
    """A refusal of the API: the real response, which names the made-up address of the page when it is asked to raise and
    carries its status on the error."""
    response = requests.Response()
    response.status_code = status
    response.reason = {429: "Too Many Requests", 503: "Service Unavailable"}.get(status, "Unknown Error")
    response.url = KEYED
    return response


def unreachable(kind: str) -> requests.RequestException:
    """A network error whose message repeats the address of the page, the way a client writes it (made up)."""
    if kind == "ReadTimeout":
        return requests.ReadTimeout(f"HTTPSConnectionPool(host='{HOST}', port=443): Read timed out. (read timeout={ArxivWatcher.REQUEST_TIMEOUT_SECONDS})")
    return requests.ConnectionError(f"Name or service not known for url: {KEYED}")


def feed(*numbers: int) -> str:
    """An Atom feed with one entry per arXiv number; none gives an empty feed."""
    entries = "".join(
        f"""<entry>
    <id>http://arxiv.org/abs/2401.{number:05d}v1</id>
    <title>Paper {number}</title>
    <summary>Its abstract.</summary>
    <author><name>An Author</name></author>
    <link rel="alternate" type="text/html" href="http://arxiv.org/abs/2401.{number:05d}v1"/>
    <category term="cs.AI"/>
    <published>2024-01-01T00:00:00Z</published>
    <updated>2024-01-01T00:00:00Z</updated>
  </entry>"""
        for number in numbers
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>\n'


# An entry with everything but its id: the parser raises a local error on it.
NO_ID = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <title>Made up</title>
    <summary>Its abstract.</summary>
    <author><name>An Author</name></author>
    <link rel="alternate" type="text/html" href="http://arxiv.org/abs/2401.00001v1"/>
    <category term="cs.AI"/>
    <published>2024-01-01T00:00:00Z</published>
    <updated>2024-01-01T00:00:00Z</updated>
  </entry></feed>
"""


class Session:
    """The session of a run, as a double: it answers each request with the next item of ``answers``, an error being raised and
    not returned; with none left it serves an empty feed."""

    def __init__(self, *answers: Any) -> None:
        self.answers: list[Any] = list(answers)
        self.asked = 0
        self.headers: dict[str, str] = {}

    def mount(self, prefix: str, adapter: Any) -> None:
        """The watcher replaces the retrying adapter of the shared session."""

    def get(self, url: str, timeout: float | None = None) -> Page:
        self.asked += 1
        answer = self.answers.pop(0) if self.answers else Page(feed())
        if isinstance(answer, Exception):
            raise answer
        return answer


class Proxies:
    """The proxy manager of the watcher, as a double: it hands out the session of the test."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_session(self) -> Session:
        return self.session


def loud(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """What the logger of the watcher said at WARNING or above: level and message."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == LOGGER and record.levelno >= logging.WARNING]


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the logger of the watcher said at ERROR."""
    return [text for level, text in loud(caplog) if level == logging.ERROR]


def said_loudly(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """What any logger said at WARNING or above: its name and the message."""
    return [(record.name, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING]


def nothing_of_the_page(caplog: pytest.LogCaptureFixture) -> None:
    """No line at WARNING or above holds the address of the page or its key."""
    for name, text in said_loudly(caplog):
        assert HOST not in text and KEY not in text, (name, text)


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """Builds an arXiv watcher under ``tmp_path``, with a session that answers as the test says and no wait between two
    requests; its state file may be given. It gives the watcher and its session."""

    def folders(asked: list[str]) -> None:
        for relative in asked:
            (tmp_path / relative).mkdir(parents=True, exist_ok=True)

    def build(*answers: Any, state: str | None = None) -> tuple[ArxivWatcher, Session]:
        for name in (LOGGER, ETL_LOGGER):
            caplog.set_level(logging.INFO, logger=name)
        monkeypatch.setattr(base_watcher, "get_project_root", lambda: tmp_path)
        monkeypatch.setattr(base_watcher, "ensure_directories", folders)
        monkeypatch.setattr(arxiv_watcher, "time", SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic))
        if state is not None:
            folder = tmp_path / "data" / "watchers" / NAME
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state.json").write_text(state, encoding="utf-8")
        watcher = ArxivWatcher(name=NAME)
        session = Session(*answers)
        watcher.proxy_manager = Proxies(session)  # type: ignore[assignment]
        return watcher, session

    return build


@pytest.mark.parametrize("kind", ["ConnectionError", "ReadTimeout"])
def test_a_network_error_is_said_by_its_class_on_every_try(make, caplog: pytest.LogCaptureFixture, kind: str) -> None:
    """The connection fails three times and its error repeats the address: each try says the class, and the error still
    leaves ``_get``."""
    watcher, session = make(*([unreachable(kind)] * ATTEMPTS))

    with pytest.raises(requests.RequestException):
        watcher._get(KEYED)

    assert session.asked == ATTEMPTS
    nothing_of_the_page(caplog)
    assert loud(caplog) == [(logging.WARNING, f"Attempt {attempt}/{ATTEMPTS} failed for the arXiv API: {kind}") for attempt in (1, 2, ATTEMPTS)]


@pytest.mark.parametrize("kind", ["ConnectionError", "ReadTimeout"])
def test_a_check_whose_page_cannot_be_reached_says_the_class_alone(make, caplog: pytest.LogCaptureFixture, kind: str, tmp_path: Path) -> None:
    """The check keeps its state and says why: the class of the error, in the attribute the ETL reads and in the line."""
    watcher, session = make(*([unreachable(kind)] * ATTEMPTS))

    watcher.check()

    assert session.asked == ATTEMPTS
    nothing_of_the_page(caplog)
    assert watcher.last_check_skipped == f"the fetch failed: {kind}"
    assert errors(caplog) == [f"Check skipped, the previous state stays (the fetch failed: {kind})"]
    assert watcher.previous_state["last_value"] is None
    assert not (tmp_path / "data" / "watchers" / NAME / "latest_papers.json").exists()


@pytest.mark.parametrize("status", [429, 503])
def test_a_check_the_api_refuses_says_the_class_and_its_status(make, caplog: pytest.LogCaptureFixture, status: int) -> None:
    """Three refusals: each try says the status alone, as before, and the check says the class of the error with it."""
    watcher, session = make(*([refused(status)] * ATTEMPTS))

    watcher.check()

    assert session.asked == ATTEMPTS
    nothing_of_the_page(caplog)
    assert watcher.last_check_skipped == f"the fetch failed: HTTPError {status}"
    assert loud(caplog) == [(logging.WARNING, f"Attempt {attempt}/{ATTEMPTS} got HTTP {status} from the arXiv API") for attempt in (1, 2, ATTEMPTS)] + [
        (logging.ERROR, f"Check skipped, the previous state stays (the fetch failed: HTTPError {status})")
    ]


def test_the_etl_that_runs_the_watcher_says_the_same_text_and_no_address(make, caplog: pytest.LogCaptureFixture) -> None:
    """``ArxivETL.extract`` runs the watcher once and quotes ``last_check_skipped`` in its own ERROR line: the watcher builds
    that text, and the run still ends with no papers."""
    watcher, _ = make(*([refused(429)] * ATTEMPTS))
    etl = ArxivETL.__new__(ArxivETL)  # no constructor: no classifier and no project of its own
    etl.logger = get_logger(ETL_LOGGER)
    etl.watcher = watcher

    assert etl.extract() == []

    assert watcher.last_check_skipped == "the fetch failed: HTTPError 429"
    nothing_of_the_page(caplog)
    assert [text for name, text in said_loudly(caplog) if name == ETL_LOGGER] == ["The watcher skipped its check (the fetch failed: HTTPError 429); no papers from it"]


def test_a_local_error_of_the_check_keeps_its_message(make, caplog: pytest.LogCaptureFixture) -> None:
    """The API serves a feed whose entry has no id: the parser raises a local error, and the check keeps its message, with the class."""
    watcher, _ = make(Page(NO_ID))

    watcher.check()

    said = "the fetch failed: AttributeError: object has no attribute 'id'"
    assert watcher.last_check_skipped == said
    assert errors(caplog) == [f"Check skipped, the previous state stays ({said})"]


def test_the_lines_of_the_papers_and_of_the_check_quote_a_local_error_alone(make, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three lines that stay: the handler that closes the check of the papers, the saving of the papers and the record of one
    paper quote a local error of a state and of the writing of a file, in handlers that hold no request. Green before the change
    and still: it pins what stays."""
    state = json.dumps({"last_check": "2026-12-01T00:00:00Z", "last_value": [{"title": "a paper of a state without id"}], "first_seen": "2026-12-01T00:00:00Z"})
    watcher, _ = make(Page(feed(1)), state=state)

    watcher.check()

    def refuses(*args: Any, **keywords: Any) -> None:
        raise TypeError("no such section")

    monkeypatch.setattr(json, "dump", refuses)
    papers_file = watcher.data_dir / "latest_papers.json"
    watcher._save_papers([], "latest_papers")
    detail_file = watcher.data_dir / "papers" / "2401.00001v1.json"
    watcher._save_paper_detail({"id": "2401.00001v1"}, "2401.00001v1")

    assert errors(caplog) == [
        "Error checking watcher made_up: 'id'",
        f"Error saving papers to {papers_file}: no such section",
        f"Error saving paper detail to {detail_file}: no such section",
    ]
