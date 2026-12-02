"""The NVD CVE ETL asks for the newest page of a short window (T-258).

Before T-258 the window was the last 90 days starting at midnight and the run kept the first page: NVD answers a
window oldest first, so those were the 50 oldest CVEs of the window and the 90-day guard of ``extract`` discarded
every one of them. No network: the session is replaced by one that answers from a list.
"""

from datetime import datetime, timezone
from typing import Any

import pytest

from src.etl.intelligence import nvd_cve_etl
from src.etl.intelligence.nvd_cve_etl import NVDEtl, cves_endpoint


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    """Answers the requests in order, and remembers their URLs."""

    def __init__(self, answers: list[dict[str, Any]]) -> None:
        self.answers = answers
        self.urls: list[str] = []

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: float = 0) -> _Response:
        self.urls.append(url)
        assert len(self.urls) <= len(self.answers), f"request {len(self.urls)} has no answer"
        return _Response(self.answers[len(self.urls) - 1])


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
