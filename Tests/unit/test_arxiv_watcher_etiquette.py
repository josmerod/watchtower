"""The arXiv watcher keeps the terms of its API (T-336).

https://info.arxiv.org/help/api/tou: "make no more than one request every three seconds, and limit requests to a
single connection at a time". No network here: the watcher is handed a real ``requests.Session`` whose ``get``
is replaced by one that answers from a list and notes the moment of every request, and it reads a clock of the
test's own that only moves when it sleeps. Nothing touches the checkout's ``data/``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import unquote

import pytest
import requests
from requests import Response

from src.constants.etl import ARXIV_API_USER_AGENT, SCRAPER_DEFAULT_USER_AGENT
from src.watchers import arxiv_watcher, base_watcher
from src.watchers.arxiv_watcher import ArxivWatcher


def _feed(*numbers: int, term: str = "cs.AI") -> str:
    """An Atom feed with one entry per arXiv number, all filed under ``term``; none gives an empty feed."""
    entries = "".join(
        f"""
  <entry>
    <id>http://arxiv.org/abs/2401.{number:05d}v1</id>
    <title>Paper {number}</title>
    <summary>Its abstract.</summary>
    <author><name>An Author</name></author>
    <link rel="alternate" type="text/html" href="http://arxiv.org/abs/2401.{number:05d}v1"/>
    <category term="{term}"/>
    <published>2024-01-01T00:00:00Z</published>
    <updated>2024-01-01T00:00:00Z</updated>
  </entry>"""
        for number in numbers
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">{entries}\n</feed>\n'


class _Clock:
    """The clock the watcher reads and the sleep it calls: it moves only when it sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _Answer:
    """What the API answers: a status with a body and headers, or an exception."""

    def __init__(self, status: int = 200, body: str = "", headers: dict[str, str] | None = None, error: Exception | None = None) -> None:
        self.status, self.body, self.headers, self.error = status, body, headers or {}, error


def _full_page() -> _Answer:
    """As many papers as the request asked for: one request is then enough for its group."""
    return _Answer(200, "as asked")


class _Api:
    """Stands in for the API behind a real session: hands out one session per ``get_session`` call."""

    def __init__(self, clock: _Clock, *answers: _Answer) -> None:
        self.clock, self.answers = clock, list(answers)
        self.sessions = 0
        self.sent_at: list[float] = []
        self.urls: list[str] = []
        self.pages = 0

    def get_session(self) -> requests.Session:
        self.sessions += 1
        session = requests.Session()
        session.get = self._get  # type: ignore[method-assign]
        return session

    def _get(self, url: str, timeout: float | None = None) -> Response:
        self.sent_at.append(self.clock.now)
        self.urls.append(url)
        answer = self.answers.pop(0) if self.answers else _full_page()
        if answer.error is not None:
            raise answer.error
        body = answer.body
        if body == "as asked":
            asked = int(re.search(r"max_results=(\d+)", url).group(1))
            body = _feed(*range(1000 * (self.pages + 1), 1000 * (self.pages + 1) + asked))  # papers of this page alone: no group repeats another
            self.pages += 1
        response = Response()
        response.status_code = answer.status
        response._content = body.encode("utf-8")
        response.headers.update(answer.headers)
        response.url = url
        return response

    def gaps(self) -> list[float]:
        return [later - earlier for earlier, later in zip(self.sent_at, self.sent_at[1:], strict=False)]


class _ByCategory(_Api):
    """Answers by the query and not in order: an empty feed to every request but the one that asks for a category, which gets the page it asked for, all of that category."""

    def __init__(self, clock: _Clock, category: str) -> None:
        super().__init__(clock)
        self.category = category

    def _get(self, url: str, timeout: float | None = None) -> Response:
        self.sent_at.append(self.clock.now)
        self.urls.append(url)
        start = int(re.search(r"start=(\d+)", url).group(1))
        size = int(re.search(r"max_results=(\d+)", url).group(1))
        asked = f"cat:({self.category})" in unquote(url)
        response = Response()
        response.status_code = 200
        response._content = (_feed(*range(start, start + size), term=self.category) if asked else _feed()).encode("utf-8")
        response.url = url
        return response


@pytest.fixture
def watcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Builds an ArxivWatcher rooted at the temporary directory, over a clock and an API of the test's own."""
    root = tmp_path / "data" / "watchers" / "arxiv_test"
    root.mkdir(parents=True)
    clock = _Clock()
    monkeypatch.setattr(arxiv_watcher, "time", clock)
    built: list[tuple[ArxivWatcher, _Api]] = []

    def build(*answers: _Answer) -> tuple[ArxivWatcher, _Api]:
        with patch.object(base_watcher, "get_project_root", return_value=tmp_path), patch.object(base_watcher, "ensure_directories"):
            built_watcher = ArxivWatcher(name="arxiv_test", max_results=50)
        api = _Api(clock, *answers)
        built_watcher.proxy_manager = api  # type: ignore[assignment]
        built.append((built_watcher, api))
        return built_watcher, api

    return build


def test_the_client_says_who_it_is(watcher) -> None:
    """Its own name and the address to write to, not a browser's string (T-336)."""
    built, _api = watcher()

    built.fetch_page()

    session = built.session
    assert session is not None and session.headers["User-Agent"] == ARXIV_API_USER_AGENT
    assert session.headers["User-Agent"] != SCRAPER_DEFAULT_USER_AGENT
    assert ARXIV_API_USER_AGENT.startswith("Watchtower/") and "https://github.com/josmerod/watchtower" in ARXIV_API_USER_AGENT


def test_one_session_one_connection_for_the_whole_run(watcher) -> None:
    """Seven requests (the main query and six groups), all over the one session the run opened."""
    built, api = watcher()

    papers = built.fetch_and_extract_all()

    assert api.sessions == 1 and len(api.sent_at) == 7
    assert built.session is not None and built.session.headers["User-Agent"] == ARXIV_API_USER_AGENT
    assert len(papers) == 50 + 6 * 100  # every group answered a full page: one request each


def test_no_two_requests_closer_than_three_seconds_and_no_wait_after_the_last(watcher) -> None:
    built, api = watcher()

    built.fetch_and_extract_all()

    assert len(api.sent_at) == 7
    assert all(gap == pytest.approx(3.0) for gap in api.gaps())  # the clock moves only by the sleeps: exactly the interval
    assert len(api.gaps()) == 6  # the first request goes at once, the last one waits for nothing
    assert all(sleep == pytest.approx(3.0) for sleep in arxiv_watcher.time.sleeps)


def test_a_429_is_retried_after_the_interval_never_at_once(watcher) -> None:
    """The shared session retried a 429 before any wait: on this API that is a burst against its limit."""
    built, api = watcher(_Answer(429), _Answer(500))

    papers = built.fetch_and_extract_all()

    assert len(papers) == 50 + 6 * 100  # both refusals were followed by a good page
    assert api.sent_at[:3] == [1000.0, 1003.0, 1006.0]


def test_neural_networks_are_asked_on_their_own(watcher) -> None:
    """``cs.NE`` has its own group since 2026-12-06.

    Fed from the main query alone, where ``cs.LG`` takes most of the hundred papers asked for, one paper of the 571 of
    a run carried the category: its file held that one paper, and the freshness watcher saw the category go stale a
    week after it, on its way to critical. Every request of the run is answered an empty feed but the group's, which
    is answered the hundred papers it asked for.
    """
    built, _api = watcher()
    api = _ByCategory(_api.clock, "cs.NE")
    built.proxy_manager = api  # type: ignore[assignment]

    papers = built.fetch_and_extract_all()

    assert len(papers) == 100 and {paper["categories"][0] for paper in papers} == {"cs.NE"}  # none came from the main query
    assert [(paper["title"], paper["categories"]) for paper in papers[:2]] == [("Paper 0", ["cs.NE"]), ("Paper 1", ["cs.NE"])]
    asked = [unquote(url).split("search_query=")[1].split("&")[0] for url in api.urls]
    assert asked[-1] == "cat:(cs.NE)" and asked.count("cat:(cs.NE)") == 1  # asked once, on its own: the main query, which also lists it, is not that request


def test_a_retry_after_longer_than_the_interval_is_honoured(watcher) -> None:
    built, api = watcher(_Answer(429, headers={"Retry-After": "30"}))

    built.fetch_and_extract_all()

    assert api.gaps()[0] == pytest.approx(30.0) and api.gaps()[1] == pytest.approx(3.0)


def test_three_refusals_end_the_run_after_three_requests_three_seconds_apart(watcher) -> None:
    built, api = watcher(_Answer(429), _Answer(503), _Answer(429))

    with pytest.raises(requests.HTTPError):
        built.fetch_and_extract_all()
    assert api.sent_at == [1000.0, 1003.0, 1006.0]


def test_a_403_is_a_refusal_and_is_never_retried(watcher) -> None:
    built, api = watcher(_Answer(403))

    with pytest.raises(requests.HTTPError):
        built.fetch_and_extract_all()
    assert api.sent_at == [1000.0]


def test_a_network_error_gets_the_same_two_tries(watcher) -> None:
    built, api = watcher(_Answer(error=requests.ConnectionError("name not resolved")), _Answer(error=requests.Timeout("slow")))

    assert len(built.fetch_and_extract_all()) == 50 + 6 * 100
    assert api.sent_at[:3] == [1000.0, 1003.0, 1006.0]


def test_the_session_of_the_run_has_no_retry_of_its_own(watcher) -> None:
    built, _api = watcher()
    built.fetch_page()
    session = built.session

    assert session is not None
    assert session.get_adapter("https://export.arxiv.org/api/query").max_retries.total == 0
    assert session.get_adapter("http://arxiv.org/").max_retries.total == 0


def test_a_check_that_runs_records_no_skip(watcher, tmp_path: Path) -> None:
    """End to end through ``check``: the state is written from the papers of the seven requests."""
    built, api = watcher()

    built.check()

    assert built.last_check_skipped is None
    assert len(built.previous_state["last_value"]) == 650
    assert len(api.sent_at) == 7 and api.sessions == 1
