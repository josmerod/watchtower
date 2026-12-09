"""The OpenAlex ETL sends the API key the documented way and keeps today's behaviour without one (T-259), and a concept that fails ends the reading (T-501).

Without a key every request counts against a budget shared by everyone behind the same IP, and the ETL ends the
cycle with no records (0 on 2026-12-01, four concepts answered 429). With a key the request carries
``Authorization: Bearer <key>``; nothing else changes. Until 2026-12-09 ``extract`` said the error of a concept and
went on with the next one: on 2026-12-08 the run of the 11:07 CET brought the works of one concept of eight and wrote
them over the file of the eight. The error comes out of ``extract()`` now: the base class fails the run and ``load`` is
never reached.

No network here: the session is replaced. Every address is made up (``https://example.invalid``) and so is every key.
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
from src.exceptions.etl import ETLError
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


def test_a_refused_key_ends_the_reading_and_is_named_in_the_log_never_printed(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, no_key: None) -> None:
    """A key that is not activated yet answers 403 (``key_not_activated``): the log says so, and never the key. Its failure ends the reading."""
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    session = _Session(_Response(403), _Response(429))

    with caplog.at_level(logging.WARNING, logger="openalex-key-test"), pytest.raises(requests.HTTPError):
        _etl(session, concepts=["a", "b"]).extract()

    assert "refused the API key (HTTP 403)" in caplog.text
    assert KEY not in caplog.text
    assert len(session.calls) == 1  # "b" is never asked


@pytest.mark.parametrize("key", [None, KEY], ids=["without a key", "with a key"])
def test_seven_concepts_in_429_beside_one_that_answers_end_the_reading_and_the_previous_file_stays(
    monkeypatch: pytest.MonkeyPatch, no_key: None, tmp_path: Path, caplog: pytest.LogCaptureFixture, key: str | None
) -> None:
    """The row of T-501: on 2026-12-08 the run of the 11:07 CET brought the works of one concept of eight, the others in 429, and wrote them over the file of the eight.

    The reading ends at the first concept that fails, and nothing is written: the file of the run before stays as it was.
    """
    if key:
        monkeypatch.setenv("OPENALEX_API_KEY", key)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    previous = output_dir / "openalex_latest.json"
    previous.write_text(json.dumps([{"title": "from the last good run"}]), encoding="utf-8")
    etl = _etl(_Session(_Response(200, {"results": [_work("A")]}), _Response(429)), concepts=list("abcdefgh"))
    etl.output_dir = output_dir

    with caplog.at_level(logging.WARNING, logger="openalex-key-test"), pytest.raises(requests.HTTPError):
        etl.extract()

    assert [call["params"]["filter"] for call in etl._http_session.calls] == ["default.search:a", "default.search:b"]  # "a" answers, and the 429 of "b" ends the reading
    assert previous.read_text(encoding="utf-8") == json.dumps([{"title": "from the last good run"}]) and [path.name for path in output_dir.iterdir()] == ["openalex_latest.json"]
    assert "Rate limited by OpenAlex API" in caplog.text
    assert (etl.api_metrics.failed_requests, etl.api_metrics.successful_requests) == (1, 1)


def test_a_failed_request_is_counted_and_ends_the_reading(no_key: None) -> None:
    session = _Session(_Response(500))
    etl = _etl(session, concepts=["a", "b"])

    with pytest.raises(requests.HTTPError):
        etl.extract()

    assert etl.api_metrics.failed_requests == 1 and len(session.calls) == 1
    assert etl.metrics.errors == []  # the ETL notes no error of a concept now: the base class notes the failure of the run (T-501)


# Through ``run()``, on an ETL built whole under the isolated root: ``load`` is never reached after a concept that failed, and what the base class says of it is
# the class of the error. The address here is made up (https://example.invalid), and so is every key.
MADE_UP_API = "https://example.invalid"  # stands in for the API: the ETL builds the address it asks for from it


def _whole(session: Any, concepts: list[str]) -> openalex_etl.OpenAlexETL:
    """An ETL built whole, asking through ``session`` and through nothing else."""
    etl = openalex_etl.OpenAlexETL(concepts=concepts)
    etl.proxy_manager = SimpleNamespace(proxies=[], get_session=lambda retries: session)
    etl.max_retries = 0  # the stage is not asked again: the first failure is read as it is
    etl.base_url = MADE_UP_API
    return etl


def test_the_run_fails_before_writing_and_the_file_of_the_run_before_stays(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    session = _Session(_Response(200, {"results": [_work("A")]}), _Response(429))
    etl = _whole(session, list("abcdefgh"))
    previous = etl.output_dir / "openalex_latest.json"
    previous.write_text(json.dumps([{"title": "from the last good run"}]), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError, match="HTTPError 429"):
        etl.run()

    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]
    assert sorted(path.name for path in etl.output_dir.glob("openalex_2*.json")) == []  # no dated copy of a failed run
    assert [call["params"]["filter"] for call in session.calls] == ["default.search:a", "default.search:b"]
    assert s.loud(caplog, etl.logger.name) == [
        s.Said("WARNING", "Rate limited by OpenAlex API", False),  # why the concept failed, as before (T-259)
        s.Said("ERROR", "extract failed after 1 attempt: HTTPError 429", False),  # the base class says the class of the error
    ]


@pytest.mark.parametrize(
    ("end", "said"),
    [
        ("a 503", "HTTPError 503"),
        ("no answer", "ConnectionError"),  # the reason of a connection error can name the address: the class alone
        ("a page that is not JSON", "ValueError: No body"),  # a local error keeps its class and its message
    ],
)
def test_what_the_run_says_of_a_failed_concept_is_the_class_of_its_error_never_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, end: str, said: str) -> None:
    monkeypatch.setenv("OPENALEX_API_KEY", KEY)
    asked: list[str] = []
    if end == "no answer":

        def not_answering(url: str, **kwargs: Any) -> Any:
            asked.append(url)
            raise s.http_error(url, kind=requests.exceptions.ConnectionError)

        session: Any = SimpleNamespace(get=not_answering)
    else:
        session = _Session(_Response(503) if end == "a 503" else _Response(200))
        asked = session.calls
    etl = _whole(session, ["a", "b"])

    with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError, match=said):
        etl.run()

    assert len(asked) == 1  # the failure of "a" ends the reading: "b" is never asked
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"extract failed after 1 attempt: {said}", False)]
    assert "example.invalid" not in caplog.text and KEY not in caplog.text
