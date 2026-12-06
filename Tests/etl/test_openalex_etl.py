"""The OpenAlex ETL sends the API key the documented way and keeps today's behaviour without one (T-259).

Without a key every request counts against a budget shared by everyone behind the same IP, and the ETL ends the
cycle with no records (0 on 2026-12-01, four concepts answered 429). With a key the request carries
``Authorization: Bearer <key>``; nothing else changes. No network here: the session is replaced.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.etl.expanded import openalex_etl
from src.models.openalex import OpenAlexMetricsModel
from src.utils import openalex_auth
from Tests.etl import etl_log_types_support as s

KEY = "oa-key-not-a-real-one"
CONCEPTS = ["Machine learning", "Deep learning"]


class _Response:
    """What requests hands back: a status and JSON; ``raise_for_status`` raises with the request's URL, as requests does."""

    def __init__(self, status_code: int, payload: Any = None, url: str = "https://api.openalex.org/works"):
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._payload = payload
        self.url = url

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("No body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error for url: {self.url}", response=self)  # type: ignore[arg-type]


class _Session:
    """A session that records every call and answers from ``replies`` (one per call; the last one repeats)."""

    def __init__(self, *replies: _Response):
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"url": url, **kwargs})
        response = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        response.url = requests.Request("GET", url, params=kwargs.get("params")).prepare().url or url  # the URL an error message would carry
        return response


def _work(title: str) -> dict[str, Any]:
    return {"id": "https://openalex.org/W1", "title": title, "type": "preprint", "publication_year": 2026, "cited_by_count": 3, "authorships": []}


def _etl(session: _Session, concepts: list[str] | None = None) -> openalex_etl.OpenAlexETL:
    """An instance without its constructor, which creates ``data/openalex/`` in the real tree."""
    etl = openalex_etl.OpenAlexETL.__new__(openalex_etl.OpenAlexETL)
    etl.logger = logging.getLogger("openalex-key-test")
    errors: list[dict[str, Any]] = []
    etl.metrics = SimpleNamespace(records_failed=0, errors=errors, add_error_detail=lambda **details: errors.append(details))
    etl.concepts = concepts if concepts is not None else CONCEPTS
    etl.base_url = "https://api.openalex.org"
    etl.api_metrics = OpenAlexMetricsModel()
    etl.output_dir = Path("unused")
    etl.max_works = 1000
    etl.max_retries = 1  # what http_session passes along
    etl._http_session = None  # what the constructor sets: no session kept yet (T-353)
    etl.proxy_manager = SimpleNamespace(proxies=[], get_session=lambda retries: session)
    return etl


@pytest.fixture()
def no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)


def test_the_key_reaches_every_request_as_a_bearer_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    session = _Session(_Response(200, {"results": [_work("A")]}))

    works = _etl(session).extract()

    assert len(works) == len(CONCEPTS)
    assert len(session.calls) == len(CONCEPTS)  # one request per concept, with or without a key
    for call in session.calls:
        assert call["headers"] == {"Authorization": f"Bearer {KEY}"}
        assert "api_key" not in call["params"] and KEY not in str(call["url"])  # one way to send it, and it is not the URL


def test_without_the_key_no_request_carries_it(no_key: None) -> None:
    session = _Session(_Response(200, {"results": [_work("A")]}))

    _etl(session).extract()

    assert len(session.calls) == len(CONCEPTS)
    for call in session.calls:
        assert call["headers"] == {}
        assert "api_key" not in call["params"] and "Authorization" not in call["headers"]


def test_a_blank_key_counts_as_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENALEX_API_KEY", "   ")

    assert openalex_auth.openalex_api_key() is None
    assert openalex_auth.openalex_auth_headers() == {}


def test_the_work_query_is_unchanged(no_key: None) -> None:
    session = _Session(_Response(200, {"results": [_work("A")]}))

    works = _etl(session, concepts=["Deep learning"]).extract()

    (call,) = session.calls
    assert call["url"] == "https://api.openalex.org/works"
    assert call["params"] == {"filter": "default.search:Deep learning", "per-page": 200, "sort": "publication_date:desc"}
    assert call["timeout"] == 30
    assert [work["concepts"] for work in works] == [["Deep learning"]]  # the concept is still attached to each work


def test_a_refused_key_is_named_in_the_log_and_never_printed(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, no_key: None) -> None:
    """A key that is not activated yet answers 403 (``key_not_activated``): the log says so, and never the key."""
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    session = _Session(_Response(403), _Response(429))

    with caplog.at_level(logging.DEBUG, logger="openalex-key-test"):
        assert _etl(session, concepts=["a", "b"]).extract() == []

    assert "refused the API key (HTTP 403)" in caplog.text
    assert KEY not in caplog.text


def test_a_429_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, no_key: None, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The row of T-259: every concept answers 429, the run saves nothing and the last good file stays. The same with a key."""
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    previous = output_dir / "openalex_latest.json"
    previous.write_text(json.dumps([{"title": "from the last good run"}]), encoding="utf-8")
    etl = _etl(_Session(_Response(429)))
    etl.output_dir = output_dir

    with caplog.at_level(logging.WARNING, logger="openalex-key-test"):
        assert etl.extract() == []
        etl.load(etl.transform([]))

    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]
    assert [path.name for path in output_dir.iterdir()] == ["openalex_latest.json"]
    assert "Rate limited by OpenAlex API" in caplog.text
    assert "skipping write to avoid clobbering" in caplog.text
    assert etl.api_metrics.failed_requests == len(CONCEPTS) and etl.api_metrics.successful_requests == 0


def test_a_failed_request_is_counted_and_named_per_concept(no_key: None) -> None:
    session = _Session(_Response(500))
    etl = _etl(session, concepts=["a"])

    assert etl.extract() == []
    assert etl.api_metrics.failed_requests == 1
    assert [error["error_message"] for error in etl.metrics.errors] == ["Concept failed: a"]
    assert etl.metrics.errors[0]["error_type"] == "HTTPError"


# What is said of a request that failed (T-410, points 3 and 5). The address here is made up (https://example.invalid), and so is every key.
MADE_UP_API = "https://example.invalid"  # stands in for the API: the ETL builds the address it asks for from it


def test_a_failed_request_is_said_by_its_concept_and_the_class_of_its_error_never_by_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract``, concept by concept. The lines that name a status and no address come first, as before."""
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    etl = _etl(_Session(_Response(403), _Response(503), _Response(200)), concepts=["a", "b", "c"])
    etl.base_url = MADE_UP_API

    with caplog.at_level(logging.WARNING, logger="openalex-key-test"):
        assert etl.extract() == []

    assert s.loud(caplog, "openalex-key-test") == [
        s.Said("WARNING", "OpenAlex refused the API key (HTTP 403): check that it is activated", False),
        s.Said("ERROR", "Failed to fetch concept 'a': HTTPError 403", False),
        s.Said("ERROR", "Failed to fetch concept 'b': HTTPError 503", False),
        s.Said("ERROR", "Failed to fetch concept 'c': ValueError: No body", False),  # a local error keeps its class and its message
    ]
    assert [(error["error_message"], error["error_type"]) for error in etl.metrics.errors] == [("Concept failed: a", "HTTPError"), ("Concept failed: b", "HTTPError"), ("Concept failed: c", "ValueError")]
    assert "example.invalid" not in caplog.text and KEY not in caplog.text


def test_a_source_that_does_not_answer_is_said_by_the_class_of_its_error_alone(caplog: pytest.LogCaptureFixture, no_key: None) -> None:
    """The same line when nothing answers: the reason of a connection error can name the address, so the class alone."""

    def not_answering(url: str, **kwargs: Any) -> Any:
        raise s.http_error(url, kind=requests.exceptions.ConnectionError)

    etl = _etl(SimpleNamespace(get=not_answering), concepts=["a"])
    etl.base_url = MADE_UP_API

    with caplog.at_level(logging.WARNING, logger="openalex-key-test"):
        assert etl.extract() == []

    assert s.loud(caplog, "openalex-key-test") == [s.Said("ERROR", "Failed to fetch concept 'a': ConnectionError", False)]
    assert "example.invalid" not in caplog.text
