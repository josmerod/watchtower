"""The NVD CVE ETL asks for the newest page of a short window (T-258), and a failed request fails its run.

Before T-258 the window was the last 90 days starting at midnight and the run kept the first page: NVD answers a
window oldest first, so those were the 50 oldest CVEs of the window and the 90-day guard of ``extract`` discarded
every one of them. No network: the session is replaced by one that answers from a list.

A request that failed (a connection error, an error status, a 404) was caught in ``extract()``, logged and turned into
an empty list, so the base class counted the run as empty (T-214) and only the third cycle in a row failed. The error
reaches the class now, which tries ``extract`` four times, records the failure in the circuit breaker and raises
``ETLError`` in that same cycle. A window that holds no CVE is an empty run as before: that is the rule of T-214 and it
is right. None reads or writes the real ``data/``: the project root is the ``tmp_path`` that ``Tests/etl/conftest.py``
gives every ETL test.
"""

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Union
from unittest.mock import MagicMock

import pytest
import requests

from src.etl.base import ETLError
from src.etl.intelligence import nvd_cve_etl
from src.etl.intelligence.nvd_cve_etl import NVDEtl, cves_endpoint
from Tests.etl import etl_log_types_support as s

LATEST = "nvd_cve_latest.json"
PREVIOUS = b'[{"id": "CVE-2026-0000", "title": "[UNKNOWN] CVE-2026-0000: CVSS 0.0"}]'


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} Error", response=self)  # the response carries the status, as the one of requests does

    def json(self) -> dict[str, Any]:
        return self.payload


Answer = Union[dict[str, Any], _Response, Exception]  # what a request answers: a payload, a response with its status, or the exception it raises


class _Session:
    """Answers the requests in order, and remembers their URLs."""

    def __init__(self, answers: list[Answer]) -> None:
        self.answers = answers
        self.urls: list[str] = []

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: float = 0) -> _Response:
        self.urls.append(url)
        assert len(self.urls) <= len(self.answers), f"request {len(self.urls)} has no answer"
        answer = self.answers[len(self.urls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, _Response) else _Response(answer)


def _cve(number: int, published: str) -> dict[str, Any]:
    return {"cve": {"id": f"CVE-2026-{number:04d}", "published": published}}


class _Clock(datetime):
    """Stopped on 2026-12-01 08:17:42 UTC, the moment of the endpoint test: the answers' CVEs were published inside its window."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 1, 8, 17, 42, tzinfo=timezone.utc)


def _etl_with(monkeypatch: pytest.MonkeyPatch, answers: list[dict[str, Any]]) -> tuple[NVDEtl, _Session]:
    monkeypatch.setattr(nvd_cve_etl, "datetime", _Clock)  # the window and the 90-day guard read this clock, never the calendar (T-320)
    etl = NVDEtl()  # it names itself, as its entry point does
    session = _Session(answers)
    monkeypatch.setattr(etl.proxy_manager, "get_session", lambda **_: session)
    return etl, session


def _run_with(monkeypatch: pytest.MonkeyPatch, answers: list[Answer]) -> tuple[NVDEtl, _Session]:
    """The same, for a run through the base class: no pause between its attempts."""
    etl, session = _etl_with(monkeypatch, answers)
    etl.retry_delay = 0  # the class waits 5, 10 and 20 s between its attempts in production; nothing here
    return etl, session


def _summary(etl: NVDEtl) -> dict[str, Any]:
    """The summary of the last run, where the base class writes it."""
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def test_endpoint_is_the_last_three_days_with_marks_to_the_second():
    now = datetime(2026, 12, 1, 8, 17, 42, 123456, tzinfo=timezone.utc)
    assert cves_endpoint(now) == "https://services.nvd.nist.gov/rest/json/cves/2.0?resultsPerPage=50&pubStartDate=2026-11-28T08:17:42.000&pubEndDate=2026-12-01T08:17:42.000"


def test_extract_takes_the_last_page_when_the_window_holds_more_than_one(monkeypatch: pytest.MonkeyPatch):
    etl, session = _etl_with(
        monkeypatch,
        [
            {"totalResults": 120, "vulnerabilities": [_cve(1, "2026-11-28T09:00:00.000"), _cve(2, "2026-11-28T09:05:00.000")]},
            {"totalResults": 120, "vulnerabilities": [_cve(119, "2026-12-01T07:40:00.000"), _cve(120, "2026-12-01T07:50:00.000")]},
        ],
    )

    data = etl.extract()

    assert len(session.urls) == 2
    assert session.urls[1].endswith("&startIndex=70"), session.urls[1]
    assert [record["id"] for record in data] == ["CVE-2026-0120", "CVE-2026-0119"]
    assert all(record["data_type"] == "cve" for record in data)
    assert etl.metrics.records_extracted == 2


def test_extract_keeps_the_first_page_when_it_is_the_only_one(monkeypatch: pytest.MonkeyPatch):
    etl, session = _etl_with(monkeypatch, [{"totalResults": 2, "vulnerabilities": [_cve(7, "2026-12-01T02:00:00.000"), _cve(8, "2026-12-01T03:00:00.000")]}])

    data = etl.extract()

    assert len(session.urls) == 1
    assert [record["id"] for record in data] == ["CVE-2026-0008", "CVE-2026-0007"]


def test_extract_brings_nothing_when_the_window_is_empty(monkeypatch: pytest.MonkeyPatch):
    etl, session = _etl_with(monkeypatch, [{"totalResults": 0, "vulnerabilities": []}])

    assert etl.extract() == []
    assert len(session.urls) == 1
    assert etl.metrics.records_extracted == 0


def test_transform_drops_the_cves_that_nvd_rejected():
    """A rejected CVE is not in force: it never reaches the file «Últimos CVE» reads (T-269)."""
    etl = NVDEtl()
    analyzed = {"id": "CVE-2026-0001", "vulnStatus": "Analyzed", "descriptions": [{"lang": "en", "value": "A flaw."}], "metrics": {}}
    rejected = {"id": "CVE-2026-0002", "vulnStatus": "Rejected", "descriptions": [{"lang": "en", "value": "** REJECT ** DO NOT USE THIS CVE ID."}]}
    awaiting = {"id": "CVE-2026-0003", "vulnStatus": "Awaiting Analysis"}

    records = etl.transform([analyzed, rejected, awaiting])

    assert [record["id"] for record in records] == ["CVE-2026-0001", "CVE-2026-0003"]
    assert etl.metrics.records_transformed == 2
    assert etl.metrics.records_failed == 0


@pytest.mark.parametrize(
    ("failed", "line"),
    [
        (lambda: requests.exceptions.ConnectionError("Name or service not known"), "Extraction failed: ConnectionError"),  # the class of the error, never its message (T-410)
        (lambda: _Response({}, status_code=500), "Extraction failed: HTTPError 500"),
        (lambda: _Response({}, status_code=404), "NVD API returned 404 — service may be temporarily unavailable."),  # the module's own line for a 404
    ],
    ids=["connection error", "HTTP 500", "HTTP 404"],
)
def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failed, line: str):
    """The request fails, by a connection error or by an error status (a 404 is one): the run fails in this cycle."""
    etl, session = _run_with(monkeypatch, [failed() for _ in range(4)])
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(ETLError, match="ETL process 'nvd_cve' failed"):
        etl.run()

    assert len(session.urls) == 4  # 4 attempts of extract (1 + max_retries of the class), one request each, and the first one fails; the adapter's own retries live in the session the fake replaces
    assert caplog.text.count("Extraction failed:") == 4 and caplog.text.count(line) == 4  # every failed attempt stays in the log
    summary = _summary(etl)
    assert (summary["status"], summary["success"], summary["error_count"]) == ("failed", False, 1)
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.glob("nvd_cve_2*.json")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1


def test_a_window_without_cves_is_an_empty_run_not_a_failure(monkeypatch: pytest.MonkeyPatch):
    etl, session = _run_with(monkeypatch, [{"totalResults": 0, "vulnerabilities": []}])

    metrics = etl.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert len(session.urls) == 1  # the request was answered: nothing to retry
    assert metrics.is_successful is False
    summary = _summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert etl.circuit_breaker.state.failure_count == 0


def test_the_cves_of_the_window_are_saved_as_before(monkeypatch: pytest.MonkeyPatch):
    etl, session = _run_with(monkeypatch, [{"totalResults": 2, "vulnerabilities": [_cve(7, "2026-12-01T02:00:00.000"), _cve(8, "2026-12-01T03:00:00.000")]}])

    metrics = etl.run()

    assert metrics.is_successful is True
    summary = _summary(etl)
    assert (summary["status"], summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == ("ok", 2, 2, 2)
    saved = json.loads((etl.output_dir / LATEST).read_text(encoding="utf-8"))
    assert [record["id"] for record in saved] == ["CVE-2026-0008", "CVE-2026-0007"]  # newest first, as extract sorts them
    dated = list(etl.output_dir.glob("nvd_cve_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == saved  # the dated copy of the run


# --- a 429 is asked again by the ETL, as the transport did by itself until T-434 ---
#
# ``get_session(retries=5, backoff_factor=2.0)`` made the transport ask six times through a 429, 0, 4, 8, 16 and 32 s apart, and never read
# ``Retry-After``. The session no longer retries a 429 (T-434), and this ETL, the one that leaned on it, asks again in its own code: the same
# six attempts and the same waits, read here from a doubled ``time.sleep``. The error of the sixth 429 is the request's own, an ``HTTPError``
# that says the status; before it was the ``RetryError`` of the transport, which said none.

THE_WAITS = [0, 4, 8, 16, 32]  # what the transport waited between its six attempts: nothing before the second, then its backoff


def _a_429() -> _Response:
    return _Response({}, status_code=429)


def test_a_429_is_asked_again_five_times_through_the_waits_and_the_sixth_answer_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = MagicMock()
    monkeypatch.setattr(time, "sleep", sleep)
    page = {"totalResults": 2, "vulnerabilities": [_cve(7, "2026-12-01T02:00:00.000"), _cve(8, "2026-12-01T03:00:00.000")]}
    etl, session = _run_with(monkeypatch, [_a_429() for _ in range(5)] + [page])

    metrics = etl.run()

    assert len(session.urls) == 6  # six attempts, as the transport made
    assert [slept.args[0] for slept in sleep.call_args_list] == THE_WAITS[1:]  # nothing before the second attempt, then the backoff of the transport
    assert (metrics.records_extracted, metrics.records_loaded, metrics.error_count) == (2, 2, 0)


def test_a_429_six_times_fails_the_request_with_the_status_and_nothing_is_saved(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The sixth answer is the last: the request fails with an ``HTTPError`` that says 429, the run fails, and the previous file stays."""
    sleep = MagicMock()
    monkeypatch.setattr(time, "sleep", sleep)
    etl, session = _etl_with(monkeypatch, [_a_429() for _ in range(6)])
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(requests.exceptions.HTTPError) as failed:
        etl.extract()

    assert len(session.urls) == 6
    assert [slept.args[0] for slept in sleep.call_args_list] == THE_WAITS[1:]
    assert failed.value.response.status_code == 429
    assert [line.message for line in s.loud(caplog, etl.logger.name)] == [f"NVD answered 429 (attempt {attempt}/6): asking again in {wait} s" for attempt, wait in enumerate(THE_WAITS, start=1)] + ["Extraction failed: HTTPError 429"]

    etl, session = _run_with(monkeypatch, [_a_429() for _ in range(24)])  # the class asks the stage four times: six requests each
    previous = etl.output_dir / LATEST
    previous.write_bytes(PREVIOUS)

    with pytest.raises(ETLError, match="ETL process 'nvd_cve' failed: HTTPError 429"):
        etl.run()

    assert len(session.urls) == 24  # as when the transport made them
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in etl.output_dir.glob("nvd_cve_2*.json")] == []  # no dated copy of a failure
    assert etl.circuit_breaker.state.failure_count == 1


# --- T-410 (points 3 and 5): what the line says of a request that failed ----------------------------------
# The message of a request error repeats the whole address that was asked for, and an address can carry a key in its
# query. The line says of the error what ``error_text`` says: its class and its status, never its message; a local
# error keeps its class and its message. The address here is made up (https://example.invalid/...) and so is its key.
KEYED_CVES = "https://example.invalid/cves/2.0?resultsPerPage=50&key=NOT-A-REAL-KEY"

# How every request ends, and what the line says of the error it ends in.
_ENDS = {
    "a 503": (lambda: s.http_error(KEYED_CVES, status=503), "HTTPError 503"),
    "no answer": (lambda: s.http_error(KEYED_CVES, kind=requests.exceptions.ConnectionError), "ConnectionError"),
    "a page that cannot be read": (lambda: TypeError("changed input"), "TypeError: changed input"),
}


class _PageThatCannotBeRead(_Response):
    """An answer of 200 whose body raises ``error`` when it is read."""

    def __init__(self, error: BaseException) -> None:
        super().__init__({})
        self._error = error

    def json(self) -> dict[str, Any]:
        raise self._error


class _SessionEndingInError:
    """A session whose every request ends in the error it was made with: a request error is raised, and a page that cannot be read is answered."""

    def __init__(self, make_error) -> None:
        self._make_error = make_error
        self.urls: list[str] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.urls.append(url)
        error = self._make_error()
        if isinstance(error, requests.RequestException):
            raise error
        return _PageThatCannotBeRead(error)


@pytest.mark.parametrize("kind", list(_ENDS))
def test_the_line_of_a_failed_request_names_the_class_of_the_error_and_its_status_never_its_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str) -> None:
    """The line of ``extract``: the class of the error and its status, neither the address nor its key; and the error is raised, as before."""
    make_error, said = _ENDS[kind]
    etl, _ = _etl_with(monkeypatch, [])
    monkeypatch.delenv("NVD_API_KEY", raising=False)  # no key is read, so none can be printed
    monkeypatch.setattr(etl, "endpoints", {"cves": KEYED_CVES})
    session = _SessionEndingInError(make_error)
    monkeypatch.setattr(etl.proxy_manager, "get_session", lambda **_: session)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    with pytest.raises(type(make_error())):
        etl.extract()

    assert session.urls == [KEYED_CVES]
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"Extraction failed: {said}", False)]
    assert etl.metrics.records_failed == 1
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
